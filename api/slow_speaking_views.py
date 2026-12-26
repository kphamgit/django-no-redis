"""Slow Speaking: the teacher's Speaking → Slow Speaking tab sends a short sentence ("He is happy")
with target sounds (/s/, /z/, /ʃ/ at the ends of words); each student says it word by word, a
pause after every word, and VoiceAnalyzer checks the word endings and the breaks (its
slow_speaking.py: the Phonics question scorer and link_analyzer).

Like a Live Phonics send (phonics_views), with its own keys and S3 folder, so Live Phonics' lists and
regressions never see these takes. The teacher's live results come as "phonics_result" messages
(the ws-server already sends those to the teacher only) with content.kind = "slow_speaking".

Endpoints:
  GET  /api/slow_speaking/sounds/     Teacher only: the sentence's words and the target sounds offered
  POST /api/slow_speaking/send/       Teacher only: send a sentence to the students
  POST /api/slow_speaking/attempt/    A student scores a take of the sent exercise
  POST /api/slow_speaking/submit/     A student hands in their take (recording + score)
  GET  /api/slow_speaking/results/    Teacher only: the latest exercise and each student's latest take
  GET  /api/slow_speaking/recording/  Teacher only: a student's handed-in recording
  POST /api/slow_speaking/assess_question/  A student's take of a Slow Speaking quiz question (17)
  GET  /api/slow_speaking/question_takes/   Teacher only: the kept takes of those questions
  POST /api/slow_speaking/judge_question_take/    Teacher only: the teacher's verdict on one
  POST /api/slow_speaking/delete_question_takes/  Teacher only: delete kept takes
  GET  /api/slow_speaking/live_takes/             Teacher only: the handed-in live takes
  POST /api/slow_speaking/judge_live_take/        Teacher only: the teacher's verdict on one
  POST /api/slow_speaking/delete_live_takes/      Teacher only: delete live takes
"""

import json
import re
import unicodedata
import uuid

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from rest_framework.decorators import api_view

from .phonics_views import _MAX_RECORDING_BYTES, _analyser, _s3

KIND = "slow_speaking"
EXERCISE_TTL_SECONDS = 24 * 60 * 60
LATEST_KEY = "slow_speaking:latest"
# phuyenenglish/<root>audios/student_slow_speaking_recordings/<exercise_id>/<user>_attempt<n>.wav
STUDENT_RECORDINGS_PREFIX = f"{settings.SHADOWING_S3_ROOT}audios/student_slow_speaking_recordings/"


def _exercise_key(exercise_id):
    return f"slow_speaking:exercise:{exercise_id}"


def _results_key(exercise_id):
    return f"slow_speaking:results:{exercise_id}"  # hash: user name -> their latest take (JSON)


def _attempts_key(exercise_id):
    return f"slow_speaking:attempts:{exercise_id}"  # hash: user name -> takes handed in


def _load_exercise(exercise_id):
    raw = settings.R_CONN.get(_exercise_key(exercise_id)) if exercise_id else None
    return json.loads(raw) if raw else None


def _flag(value):
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _sounds(sentence):
    """(VoiceAnalyzer's /sounds reply, None) or (None, an error response)."""
    if not str(sentence or "").strip():
        return None, JsonResponse({"error": "Enter a short sentence, e.g. He is happy."}, status=400)
    return _analyser("GET", "/api/v1/slow-speaking/sounds", params={"sentence": sentence})


def _target_error(sounds_reply, target_sound):
    """Why these target sounds can't be used with the sentence (a 400 response), or None."""
    chosen = [t.strip() for t in str(target_sound or "").split(",") if t.strip()]
    if not chosen:
        return JsonResponse({"error": "Choose a target sound."}, status=400)
    offered = {s.get("ipa") for s in sounds_reply.get("sounds") or [] if isinstance(s, dict)}
    missing = next((t for t in chosen if t not in offered), None)
    if missing:
        return JsonResponse({"error": f"None of the words ends with the sound /{missing}/."}, status=400)
    return None


def _target_breaks(value, words):
    """(the target breaks, None) or (None, a 400 response). The breaks the students must pause at,
    each the 0-based index of the word it follows ([0, 1] for "He | is | happy"), as a list or
    "0,1". Missing: every break. At least one, all breaks of the sentence."""
    if value is None:
        return list(range(len(words) - 1)), None
    parts = value if isinstance(value, list) else str(value).split(",")
    breaks = []
    for part in parts:
        text = str(part).strip()
        if not text:
            continue
        if not text.isdigit() or int(text) >= len(words) - 1:
            return None, JsonResponse({"error": f"“{text}” isn't a break of this sentence."}, status=400)
        breaks.append(int(text))
    if not breaks:
        return None, JsonResponse({"error": "Choose at least one pair of words to say apart."}, status=400)
    return sorted(set(breaks)), None


@api_view(["GET"])
def slow_speaking_sounds(request):
    """Teacher only. ?sentence=...: {sentence, words: [{word, phonemes}], sounds: [{ipa, hint,
    words}], max_words}: the target sounds offered are /s/, /z/, /ʃ/ where they end a word."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    body, error = _sounds(request.GET.get("sentence"))
    return error or JsonResponse(body)


@api_view(["POST"])
def slow_speaking_send(request):
    """Teacher only. Fields: sentence, target_sound ("z", or two: "s,z"), target_breaks (the pairs
    the students must say apart, see _target_breaks; missing: every pair), normalize and
    listen_first ("true"/"false"). Publishes a "slow_speaking_prompt" message and returns it:
    {exercise_id, sentence, words, target_sound, target_breaks, normalize, listen_first}."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    body, error = _sounds(request.data.get("sentence"))
    if error:
        return error
    target_sound = ",".join(t.strip() for t in str(request.data.get("target_sound") or "").split(",") if t.strip())
    error = _target_error(body, target_sound)
    if error:
        return error
    words = [w["word"] for w in body["words"]]
    target_breaks, error = _target_breaks(request.data.get("target_breaks"), words)
    if error:
        return error
    content = {
        "exercise_id": uuid.uuid4().hex[:12],
        "sentence": body["sentence"],
        "words": words,
        "target_sound": target_sound,
        "target_breaks": target_breaks,
        "normalize": _flag(request.data.get("normalize")),
        "listen_first": _flag(request.data.get("listen_first")),
    }
    exercise = {**content, "sent_at": timezone.now().isoformat()}
    settings.R_CONN.set(_exercise_key(content["exercise_id"]), json.dumps(exercise), ex=EXERCISE_TTL_SECONDS)
    settings.R_CONN.set(LATEST_KEY, content["exercise_id"], ex=EXERCISE_TTL_SECONDS)
    settings.R_CONN.publish("notifications", json.dumps({
        "message_type": "slow_speaking_prompt",
        "user_name": request.user.username,
        "content": content,
    }))
    return JsonResponse(content)


@api_view(["POST"])
def slow_speaking_attempt(request):
    """Scores a take of a sent exercise. Multipart: audio, exercise_id. Returns VoiceAnalyzer's
    verdict (see its slow_speaking.py)."""
    audio = request.FILES.get("audio")
    if audio is None or audio.size == 0:
        return JsonResponse({"error": "The recording is required."}, status=400)
    if audio.size > _MAX_RECORDING_BYTES:
        return JsonResponse({"error": "The recording is too long."}, status=400)
    exercise_id = request.data.get("exercise_id")
    if not exercise_id:
        return JsonResponse({"error": "exercise_id is required."}, status=400)
    exercise = _load_exercise(exercise_id)
    if exercise is None:
        return JsonResponse({"error": "That exercise has ended (or was never sent)."}, status=404)
    sentence, target_sound = exercise["sentence"], exercise["target_sound"]
    data = {"sentence": sentence or "", "target_sound": target_sound or ""}
    if exercise.get("target_breaks") is not None:  # exercises sent before: every break counts
        data["target_breaks"] = ",".join(str(i) for i in exercise["target_breaks"])
    result, error = _analyser(
        "POST", "/api/v1/slow-speaking/score",
        data=data,
        files={"audio": ("recording.wav", audio.read(), "audio/wav")},
    )
    return error or JsonResponse(result)


def score_summary(raw):
    """What the teacher sees of a take's verdict (the student's /attempt/ reply): passed, each word
    (practice, or its target sound's verdict) and each break. None without a verdict."""
    try:
        result = json.loads(raw) if raw else None
    except ValueError:
        return None
    if not isinstance(result, dict) or not isinstance(result.get("passed"), bool):
        return None
    items = [it for it in result.get("items") or [] if isinstance(it, dict)]
    breaks = [b for b in result.get("breaks") or [] if isinstance(b, dict)]
    return {
        "passed": result["passed"],
        "words_passed": bool(result.get("words_passed")),
        "breaks_passed": result.get("breaks_passed") if isinstance(result.get("breaks_passed"), bool) else None,
        "feedback": [str(f)[:300] for f in (result.get("feedback") or [])[:12] if isinstance(f, str)],
        "words": [
            {
                "target": str(it.get("target") or "")[:30],
                "counts": bool(it.get("counts")),
                "passed": bool(it.get("passed")),
                "missing": bool(it.get("missing")),
                **({"target_heard": str(it["target_heard"])[:8]} if isinstance(it.get("target_heard"), str) else {}),
                **({"target_sound": str(it["target_sound"])[:8]} if isinstance(it.get("target_sound"), str) and it["target_sound"] else {}),
            }
            for it in items[:12]
        ],
        "breaks": [
            {
                "pair": str(b.get("pair") or "")[:60],
                "verdict": b.get("verdict") if b.get("verdict") in ("separated", "joined") else None,
                "break_ms": _number_ms(b.get("break_ms")),
                # false: not a target break (practice); scored before target breaks: every one counts
                "counts": b.get("counts") is not False,
            }
            for b in breaks[:12]
        ],
    }


def _number_ms(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return round(n, 1) if 0 <= n <= 60_000 else None


@api_view(["POST"])
def slow_speaking_submit(request):
    """A student hands in their take. Multipart: exercise_id, recorded_file (the WAV), result
    (optional: their /attempt/ reply, as JSON). Saves the recording and the take (with what was
    sent) to S3, keeps it as the student's latest take and sends it to the teacher."""
    exercise = _load_exercise(request.data.get("exercise_id"))
    if exercise is None:
        return JsonResponse({"error": "That exercise has ended (or was never sent)."}, status=404)
    recorded = request.FILES.get("recorded_file")
    if recorded is None or recorded.size == 0:
        return JsonResponse({"error": "The recording is required."}, status=400)
    if recorded.size > _MAX_RECORDING_BYTES:
        return JsonResponse({"error": "The recording is too long."}, status=400)

    user_name = request.user.username
    exercise_id = exercise["exercise_id"]
    attempt = settings.R_CONN.hincrby(_attempts_key(exercise_id), user_name, 1)
    settings.R_CONN.expire(_attempts_key(exercise_id), EXERCISE_TTL_SECONDS)
    safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", user_name) or "student"
    s3_key = f"{STUDENT_RECORDINGS_PREFIX}{exercise_id}/{safe_name}_attempt{attempt}.wav"
    try:
        _s3().put_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=s3_key, Body=recorded.read(),
                         ContentType="audio/wav")
    except Exception as e:
        print("slow_speaking: uploading the recording failed for", user_name, e)
        return JsonResponse({"error": "Saving your recording failed. Please try again."}, status=502)

    take = {
        "kind": KIND,
        "user_name": user_name,
        "exercise_id": exercise_id,
        "attempt": attempt,
        "submitted_at": timezone.now().isoformat(),
        "recording_s3_key": s3_key,
        "score": score_summary(request.data.get("result")),
    }
    # The take with what was sent, next to the recording, for the teacher to judge later. A failed
    # upload is only logged: the student's take still counts.
    try:
        record = {**take, "exercise": {k: exercise.get(k) for k in ("sentence", "words", "target_sound", "target_breaks", "normalize", "listen_first")}}
        _s3().put_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=s3_key[:-len(".wav")] + ".json",
                         Body=json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8"),
                         ContentType="application/json")
    except Exception as e:
        print("slow_speaking: keeping the take's result failed for", user_name, e)
    settings.R_CONN.hset(_results_key(exercise_id), user_name, json.dumps(take))
    settings.R_CONN.expire(_results_key(exercise_id), EXERCISE_TTL_SECONDS)
    settings.R_CONN.publish("notifications", json.dumps({
        "message_type": "phonics_result",  # teacher only (ws-server); content.kind tells them apart
        "user_name": user_name,
        "content": take,
    }))
    return JsonResponse(take)


@api_view(["GET"])
def slow_speaking_results(request):
    """Teacher only. The latest sent exercise (or ?exercise_id=...) and each student's latest take:
    {exercise: {...} | null, results: [...]}."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    exercise = _load_exercise(request.GET.get("exercise_id") or settings.R_CONN.get(LATEST_KEY))
    if exercise is None:
        return JsonResponse({"exercise": None, "results": []})
    raw = settings.R_CONN.hgetall(_results_key(exercise["exercise_id"]))
    results = sorted((json.loads(v) for v in raw.values()), key=lambda r: r["user_name"])
    return JsonResponse({"exercise": exercise, "results": results})


@api_view(["GET"])
def slow_speaking_recording(request):
    """Teacher only: a student's latest handed-in WAV (?exercise_id=...&user_name=...)."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    exercise_id = request.GET.get("exercise_id") or ""
    raw = settings.R_CONN.hget(_results_key(exercise_id), request.GET.get("user_name") or "") if exercise_id else None
    take = json.loads(raw) if raw else None
    if not take or not take.get("recording_s3_key"):
        return JsonResponse({"error": "That recording isn't available."}, status=404)
    try:
        body = _s3().get_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=take["recording_s3_key"])["Body"].read()
    except Exception as e:
        print("slow_speaking_recording: can't read", take["recording_s3_key"], e)
        return JsonResponse({"error": "The recording couldn't be read from S3."}, status=502)
    return HttpResponse(body, content_type="audio/wav")


# ---- The Slow Speaking quiz question (format 17) ------------------------------------------------
# Its content is the sentence; scoring_options = {target_sound: "z" or "s,z", normalize: bool}
# (normalize is the student's recorder's, as the Phonics question's). The take is scored as a live
# Slow Speaking take is, and earns all the points or none (as a Phonics question).

SLOW_SPEAKING_QUESTION_FORMAT = 17
SLOW_TARGET_SOUNDS = ("s", "z", "ʃ")
MAX_TARGET_SOUNDS = 2
MAX_SENTENCE_WORDS = 6  # VoiceAnalyzer's SLOW_SPEAKING_MAX_WORDS
# Every checked take: <question id>/<time>-<user>-<passed|failed>-<id>.wav + .json (keep_question_take).
STUDENT_SLOW_SPEAKING_QUESTION_RECORDINGS_PREFIX = (
    f"{settings.SHADOWING_S3_ROOT}audios/student_slow_speaking_question_recordings/")


def question_target_sounds(value):
    """ "s, z" -> "s,z": the question's target sounds, tidied up ("sh" is ʃ), as VoiceAnalyzer's
    slow_speaking.target_sound_list. Raises ValueError with a message for the teacher."""
    sounds = list(dict.fromkeys(
        unicodedata.normalize("NFC", t).strip().strip("/") for t in str(value or "").split(",") if t.strip()))
    sounds = ["ʃ" if s == "sh" else s for s in sounds]
    if not sounds:
        raise ValueError("Choose a target sound.")
    if len(sounds) > MAX_TARGET_SOUNDS:
        raise ValueError(f"At most {MAX_TARGET_SOUNDS} target sounds.")
    other = next((s for s in sounds if s not in SLOW_TARGET_SOUNDS), None)
    if other is not None:
        raise ValueError(f"/{other}/ can't be a target sound: choose /s/, /z/ or /ʃ/.")
    return ",".join(sounds)


def question_target_breaks(value, sentence):
    """A question's target breaks (the pairs to say apart, each the 0-based index of the word it
    follows), tidied up: sorted, each once. None (not given): every break counts. Raises ValueError
    with a message for the teacher: not a list, a break the sentence hasn't, or none at all."""
    if value is None:
        return None
    words = re.sub(r"[.!?]+$", "", str(sentence or "").strip()).split()
    if not isinstance(value, list):
        raise ValueError("The pairs to say apart must be a list.")
    breaks = set()
    for i in value:
        if isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < len(words) - 1:
            raise ValueError(f"“{i}” isn't a pair of this sentence: pick the pairs again.")
        breaks.add(i)
    if not breaks:
        raise ValueError("Choose at least one pair of words to say apart.")
    return sorted(breaks)


def question_take_key(token):
    return f"slow_speaking_question_take:{token}"


@api_view(["POST"])
def slow_speaking_assess_question(request):
    """A student's take of a Slow Speaking question (format 17) in a quiz. Multipart: question_id,
    recorded_file (16 kHz mono WAV). VoiceAnalyzer scores it against the question's sentence and
    target sound(s); the points are kept for the quiz's submit under a one-time token (check_answer,
    format 17), and the take is kept in S3 for the teacher. Returns VoiceAnalyzer's verdict plus
    "question_take": {token (send it as the answer), points, max_points, passed}."""
    from .models import Question
    from .phonics_views import QUESTION_POINTS, keep_question_take
    from .shadowing_views import QUESTION_TAKE_TTL_SECONDS

    question = Question.objects.filter(id=request.data.get("question_id"),
                                       format=SLOW_SPEAKING_QUESTION_FORMAT).first()
    if question is None:
        return JsonResponse({"error": "This question no longer exists."}, status=404)
    recorded = request.FILES.get("recorded_file")
    if recorded is None or recorded.size == 0:
        return JsonResponse({"error": "No recording was sent."}, status=400)
    if recorded.size > _MAX_RECORDING_BYTES:
        return JsonResponse({"error": "The recording is too long."}, status=400)
    try:
        target_sound = question_target_sounds((question.scoring_options or {}).get("target_sound"))
    except ValueError as e:
        return JsonResponse({"error": f"This question can't be scored: {e}"}, status=400)
    data = {"sentence": question.content or "", "target_sound": target_sound}
    target_breaks = (question.scoring_options or {}).get("target_breaks")
    if isinstance(target_breaks, list):  # none saved (older questions): every break counts
        data["target_breaks"] = ",".join(str(i) for i in target_breaks)
    recorded_bytes = recorded.read()
    result, error = _analyser(
        "POST", "/api/v1/slow-speaking/score",
        data=data,
        files={"audio": ("recording.wav", recorded_bytes, "audio/wav")},
    )
    if error:
        return error

    passed = result.get("passed") is True
    take = {
        "token": uuid.uuid4().hex,
        "points": QUESTION_POINTS if passed else 0,
        "max_points": QUESTION_POINTS,
        "passed": passed,
    }
    settings.R_CONN.set(
        question_take_key(take["token"]),
        json.dumps({**take, "feedback": result.get("feedback") or [], "question_id": question.id,
                    "user_name": request.user.username}),
        ex=QUESTION_TAKE_TTL_SECONDS,
    )
    keep_question_take(STUDENT_SLOW_SPEAKING_QUESTION_RECORDINGS_PREFIX, request.user, question, recorded_bytes,
                       take, kind=KIND, target_sound=target_sound,
                       score=score_summary(json.dumps(result)), result=result)
    return JsonResponse({**result, "question_take": take})


@api_view(["GET"])
def slow_speaking_question_takes(request):
    """Teacher only. The kept takes of Slow Speaking questions (newest first), as
    phonics_question_takes lists the Phonics questions'."""
    from .phonics_views import list_question_takes

    return list_question_takes(request, STUDENT_SLOW_SPEAKING_QUESTION_RECORDINGS_PREFIX)


def _break_verdicts(breaks, most):
    """(the per-break verdicts, cleaned, None), or (None, the error response): [{index (the break
    after word `index`, from 0), separated (true / false / null)}], at most `most`."""
    if not isinstance(breaks, list) or len(breaks) > most:
        return None, JsonResponse({"error": "breaks must be a list of at most %d." % most}, status=400)
    clean = []
    for b in breaks:
        if not isinstance(b, dict) or not isinstance(b.get("index"), int):
            return None, JsonResponse({"error": "Each break needs an index."}, status=400)
        if b.get("separated") not in (True, False, None):
            return None, JsonResponse({"error": "separated must be true, false or null."}, status=400)
        clean.append({"index": b["index"], "separated": b.get("separated")})
    return clean, None


@api_view(["POST"])
def slow_speaking_judge_question_take(request):
    """Teachers only. Saves the teacher's verdict on a kept take of a Slow Speaking question,
    replacing an earlier one. JSON: {key (as slow_speaking_question_takes gives it), words: [{index,
    said_correctly (true / false / null), heard}] (the words ending with a target sound), breaks:
    [{index, separated (true / false / null)}], comment}. Returns the saved judgement."""
    return _judge(request, STUDENT_SLOW_SPEAKING_QUESTION_RECORDINGS_PREFIX)


def _judge(request, prefix):
    """Saves the teacher's verdict on a kept take under `prefix` (see slow_speaking_judge_question_take)."""
    from .phonics_views import _word_verdicts, save_judgement

    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    words, error = _word_verdicts(request.data.get("words") or [], MAX_SENTENCE_WORDS)
    if error:
        return error
    breaks, error = _break_verdicts(request.data.get("breaks") or [], MAX_SENTENCE_WORDS - 1)
    return error or save_judgement(request, prefix, {"words": words, "breaks": breaks})


@api_view(["POST"])
def slow_speaking_delete_question_takes(request):
    """Teachers only: deletes kept takes of Slow Speaking questions (see phonics_views.delete_takes)."""
    from .phonics_views import delete_takes

    return delete_takes(request, STUDENT_SLOW_SPEAKING_QUESTION_RECORDINGS_PREFIX)


# ---- The live takes (Speaking → Slow Speaking, handed in with slow_speaking_submit) ---------------
# <STUDENT_RECORDINGS_PREFIX><exercise id>/<user>_attempt<n>.wav, with the take and what was sent in
# the .json next to it (its "score" is score_summary's: words and breaks in order, without indexes).
# The teacher's verdict is a third file, .judgement.json, as for the question takes: words
# [{index (1-based, the word's place in the sentence), said_correctly, heard}] and breaks [{index
# (0-based: the break after that word), separated}].


@api_view(["GET"])
def slow_speaking_live_takes(request):
    """Teachers only. The students' live Slow Speaking takes, newest first (phonics_views.list_live_takes)."""
    from .phonics_views import list_live_takes

    return list_live_takes(request, STUDENT_RECORDINGS_PREFIX)


@api_view(["POST"])
def slow_speaking_judge_live_take(request):
    """Teachers only. The teacher's verdict on a live take: JSON {key, words, breaks, comment}, as
    slow_speaking_judge_question_take. Returns the saved verdict."""
    return _judge(request, STUDENT_RECORDINGS_PREFIX)


@api_view(["POST"])
def slow_speaking_delete_live_takes(request):
    """Teachers only: deletes live Slow Speaking takes (see phonics_views.delete_takes)."""
    from .phonics_views import delete_takes

    return delete_takes(request, STUDENT_RECORDINGS_PREFIX)
