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
"""

import json
import re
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
    """Teacher only. Fields: sentence, target_sound ("z", or two: "s,z"), normalize and listen_first
    ("true"/"false"). Publishes a "slow_speaking_prompt" message and returns it: {exercise_id,
    sentence, words, target_sound, normalize, listen_first}."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    body, error = _sounds(request.data.get("sentence"))
    if error:
        return error
    target_sound = ",".join(t.strip() for t in str(request.data.get("target_sound") or "").split(",") if t.strip())
    error = _target_error(body, target_sound)
    if error:
        return error
    content = {
        "exercise_id": uuid.uuid4().hex[:12],
        "sentence": body["sentence"],
        "words": [w["word"] for w in body["words"]],
        "target_sound": target_sound,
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
    result, error = _analyser(
        "POST", "/api/v1/slow-speaking/score",
        data={"sentence": sentence or "", "target_sound": target_sound or ""},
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
        record = {**take, "exercise": {k: exercise.get(k) for k in ("sentence", "words", "target_sound", "normalize", "listen_first")}}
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
