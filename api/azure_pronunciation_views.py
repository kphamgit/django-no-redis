"""Azure Speech Pronunciation Assessment endpoints.

Uses the backend's `AZURE_SPEECH_KEY` and `AZURE_SERVICE_REGION` (never exposed to
the browser) via `azure-cognitiveservices-speech` to run scripted or unscripted
pronunciation assessment at the phoneme/syllable/word/prosody level.

  GET  /api/azure-pronunciation/status/     Teacher only: are the Azure credentials configured
  POST /api/azure-pronunciation/assess/     Teacher only: assess a recording ("Azure Pronunciation Check")
  POST /api/azure-pronunciation/send/       Teacher only: send a text (and the settings) to the students
  POST /api/azure-pronunciation/submit/     A student's take of the sent text: scored here with the
                                            sent settings, saved to S3, sent to the teacher
  GET  /api/azure-pronunciation/results/    Teacher only: the latest sent text and each student's latest take
  GET  /api/azure-pronunciation/recording/  Teacher only: a student's latest recording

Live sends work like the Phonics ones (phonics_views.phonics_send): the exercise and the takes are
kept in Redis for a day (azure:*), the recordings in S3 under STUDENT_AZURE_RECORDINGS_PREFIX, the
messages are "azure_prompt" (to everyone) and "azure_result" (ws-server: to the teacher only).
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import functools
import re
import uuid
import wave

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from rest_framework.decorators import api_view

_MAX_AUDIO_BYTES = 15 * 1024 * 1024  # 15 MB (~7.5 minutes of 16 kHz mono 16-bit WAV)
_RECOGNITION_TIMEOUT_SECONDS = 60

_ALLOWED_GRANULARITIES = {"Phoneme", "Word", "FullText"}
_ALLOWED_ALPHABETS = {"IPA", "SAPI"}

# Live sends to the students (see the module docstring).
EXERCISE_TTL_SECONDS = 24 * 60 * 60
AZURE_LATEST_KEY = "azure:latest"
# phuyenenglish/<root>audios/student_azure_recordings/<azure_id>/<user>_attempt<n>.wav (+ .json)
STUDENT_AZURE_RECORDINGS_PREFIX = f"{settings.SHADOWING_S3_ROOT}audios/student_azure_recordings/"
_MAX_RECORDING_BYTES = 10 * 1024 * 1024
_MAX_SEND_TEXT = 500


def _parse_bool(value, default: bool) -> bool:
    if value is None or str(value).strip() == "":
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _ticks_to_ms(ticks) -> int | None:
    if ticks is None:
        return None
    try:
        return round(int(ticks) / 10_000)
    except (TypeError, ValueError):
        return None


def _wav_duration_ms(path: str) -> int | None:
    try:
        with wave.open(path, "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate()
            if rate > 0:
                return round((frames / rate) * 1000)
    except Exception:
        return None
    return None


# ---- What Azure heard in a word ----
# With a reference text Azure's recognized text is the reference itself ("leather" comes back as
# "weather"), but each phoneme's N-best list says what it heard: the top candidate of each slot,
# put together, is the word as said (/l ɛ ð ɚ/). heard_word names it from the CMU dictionary; of
# several words with that pronunciation, the one spelled most like the reference word ("rice" for
# "nice", not "reiss"), which suits minimal-pair drills ("ship, ship, sheep").

# Azure's en-US phonemes (IPA, and SAPI's ARPAbet-like names) as CMU's ARPAbet, without stress.
_IPA_TO_ARPABET = {
    "ɑ": "AA", "ɑː": "AA", "æ": "AE", "ʌ": "AH", "ə": "AH", "ɔ": "AO", "ɔː": "AO", "aʊ": "AW",
    "aɪ": "AY", "b": "B", "tʃ": "CH", "ʧ": "CH", "d": "D", "ð": "DH", "ɛ": "EH", "ɝ": "ER",
    "ɚ": "ER", "ɜː": "ER", "eɪ": "EY", "f": "F", "g": "G", "ɡ": "G", "h": "HH", "ɪ": "IH",
    "i": "IY", "iː": "IY", "dʒ": "JH", "ʤ": "JH", "k": "K", "l": "L", "m": "M", "n": "N",
    "ŋ": "NG", "oʊ": "OW", "ɔɪ": "OY", "p": "P", "ɹ": "R", "r": "R", "s": "S", "ʃ": "SH",
    "t": "T", "θ": "TH", "ʊ": "UH", "u": "UW", "uː": "UW", "v": "V", "w": "W", "j": "Y",
    "z": "Z", "ʒ": "ZH",
}
_SAPI_TO_ARPABET = {"ax": "AH", "h": "HH"}


def _to_arpabet(phoneme: str, alphabet: str) -> str | None:
    if alphabet == "SAPI":
        p = phoneme.strip().lower()
        return _SAPI_TO_ARPABET.get(p, p.upper()) if p else None
    return _IPA_TO_ARPABET.get(phoneme.strip())


@functools.lru_cache(maxsize=1)
def _words_by_pronunciation() -> dict:
    """CMU dictionary, reversed: ARPAbet phones without stress -> the words said that way."""
    import cmudict

    index: dict = {}
    for word, prons in cmudict.dict().items():
        for pron in prons:
            index.setdefault(tuple(re.sub(r"\d", "", ph) for ph in pron), []).append(word)
    return index


def _edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def heard_phonemes(phonemes: list[dict]) -> list[str]:
    """Each phoneme as heard: the top N-best candidate, or the expected phoneme when it is (one of)
    the top ones, or when there's no N-best list."""
    heard = []
    for ph in phonemes:
        nbest = [n for n in ph.get("nbest") or [] if n.get("phoneme") and n.get("score") is not None]
        if not nbest:
            heard.append(ph["phoneme"])
            continue
        top = max(float(n["score"]) for n in nbest)
        expected_top = any(n["phoneme"] == ph["phoneme"] and float(n["score"]) >= top for n in nbest)
        heard.append(ph["phoneme"] if expected_top else max(nbest, key=lambda n: float(n["score"]))["phoneme"])
    return heard


def heard_word(reference_word: str, heard: list[str], expected: list[str], alphabet: str) -> str | None:
    """The word Azure heard: `reference_word` when the phonemes are as expected, else the CMU word
    said that way, spelled most like `reference_word`; None when no word is said that way."""
    if heard == expected:
        return reference_word
    phones = [_to_arpabet(p, alphabet) for p in heard]
    if not phones or None in phones:
        return None
    try:
        candidates = _words_by_pronunciation().get(tuple(phones)) or []
    except Exception as e:  # cmudict missing: no names, the phonemes still show
        print("azure: the CMU dictionary is unavailable:", e)
        return None
    if not candidates:
        return None
    ref = reference_word.lower()
    return min(candidates, key=lambda w: (_edit_distance(w, ref), len(w), w))


def _extract_word(raw_word: dict, alphabet: str = "IPA") -> dict:
    pa = raw_word.get("PronunciationAssessment") or {}
    feedback = pa.get("Feedback") or {}
    prosody_fb = feedback.get("Prosody") or {}
    break_fb = prosody_fb.get("Break") or {}
    intonation_fb = prosody_fb.get("Intonation") or {}

    prosody_errors: list[str] = []
    for err in break_fb.get("ErrorTypes") or []:
        if err and err != "None":
            prosody_errors.append(err)
    for err in intonation_fb.get("ErrorTypes") or []:
        if err and err != "None":
            prosody_errors.append(err)

    syllables = []
    for syl in raw_word.get("Syllables") or []:
        syl_pa = syl.get("PronunciationAssessment") or {}
        syllables.append(
            {
                "syllable": syl.get("Syllable", ""),
                "grapheme": syl.get("Grapheme", ""),
                "accuracy_score": syl_pa.get("AccuracyScore"),
                "offset_ms": _ticks_to_ms(syl.get("Offset")),
                "duration_ms": _ticks_to_ms(syl.get("Duration")),
            }
        )

    phonemes = []
    for ph in raw_word.get("Phonemes") or []:
        ph_pa = ph.get("PronunciationAssessment") or {}
        nbest = [
            {
                "phoneme": alt.get("Phoneme", ""),
                "score": alt.get("Score"),
            }
            for alt in (ph_pa.get("NBestPhonemes") or [])
        ]
        phonemes.append(
            {
                "phoneme": ph.get("Phoneme", ""),
                "accuracy_score": ph_pa.get("AccuracyScore"),
                "offset_ms": _ticks_to_ms(ph.get("Offset")),
                "duration_ms": _ticks_to_ms(ph.get("Duration")),
                "nbest": nbest,
            }
        )

    expected = [ph["phoneme"] for ph in phonemes]
    heard = heard_phonemes(phonemes) if phonemes else []
    return {
        "word": raw_word.get("Word", ""),
        # What Azure heard (see heard_phonemes / heard_word); empty / None without phonemes.
        "heard_phonemes": heard,
        "heard_word": heard_word(raw_word.get("Word", ""), heard, expected, alphabet) if heard else None,
        "accuracy_score": pa.get("AccuracyScore"),
        "error_type": pa.get("ErrorType", "None"),
        "prosody_errors": prosody_errors,
        "offset_ms": _ticks_to_ms(raw_word.get("Offset")),
        "duration_ms": _ticks_to_ms(raw_word.get("Duration")),
        "syllables": syllables,
        "phonemes": phonemes,
    }


def _aggregate_segments(segments: list[dict], reference_text: str, alphabet: str = "IPA") -> dict:
    """Combine one or more Azure Speech continuous-recognition JSON segments."""
    if not segments:
        return {
            "recognized_text": "",
            "scores": None,
            "words": [],
        }

    # Fast path: single utterance (covers almost all single words & single sentences) —
    # preserve Azure's exact top-level scores untouched.
    if len(segments) == 1:
        seg = segments[0]
        nbest = (seg.get("NBest") or [{}])[0]
        pa = nbest.get("PronunciationAssessment") or {}
        words = [_extract_word(w, alphabet) for w in (nbest.get("Words") or [])]
        return {
            "recognized_text": (nbest.get("Display") or seg.get("DisplayText") or "").strip(),
            "scores": {
                "pronunciation": pa.get("PronScore"),
                "accuracy": pa.get("AccuracyScore"),
                "fluency": pa.get("FluencyScore"),
                "prosody": pa.get("ProsodyScore"),
                "completeness": pa.get("CompletenessScore"),
            },
            "words": words,
        }

    # Multi-segment passage (pauses between sentences): merge words and aggregate scores.
    texts: list[str] = []
    words: list[dict] = []
    fluency_weighted_sum = 0.0
    fluency_duration_sum = 0.0
    prosody_scores: list[float] = []

    for seg in segments:
        nbest = (seg.get("NBest") or [{}])[0]
        text = (nbest.get("Display") or seg.get("DisplayText") or "").strip()
        if text:
            texts.append(text)

        pa = nbest.get("PronunciationAssessment") or {}
        seg_words = [_extract_word(w, alphabet) for w in (nbest.get("Words") or [])]
        words.extend(seg_words)

        seg_dur = sum((w["duration_ms"] or 0) for w in seg_words) or (_ticks_to_ms(seg.get("Duration")) or 0)
        if pa.get("FluencyScore") is not None and seg_dur > 0:
            fluency_weighted_sum += float(pa["FluencyScore"]) * seg_dur
            fluency_duration_sum += seg_dur
        if pa.get("ProsodyScore") is not None:
            prosody_scores.append(float(pa["ProsodyScore"]))

    scored_words = [
        float(w["accuracy_score"])
        for w in words
        if w["accuracy_score"] is not None and w["error_type"] not in ("Insertion", "Omission")
    ]
    accuracy = round(sum(scored_words) / len(scored_words), 1) if scored_words else None
    fluency = round(fluency_weighted_sum / fluency_duration_sum, 1) if fluency_duration_sum > 0 else None
    prosody = round(sum(prosody_scores) / len(prosody_scores), 1) if prosody_scores else None

    completeness = None
    if reference_text.strip():
        ref_words = [w for w in words if w["error_type"] != "Insertion"]
        matched = [w for w in ref_words if w["error_type"] != "Omission"]
        if ref_words:
            completeness = round((len(matched) / len(ref_words)) * 100.0, 1)

    # Combine available sub-scores using Azure's standard weighting (40% accuracy, 20% each others).
    weighted_terms: list[tuple[float, float]] = []
    if accuracy is not None:
        weighted_terms.append((accuracy, 0.4))
    if prosody is not None:
        weighted_terms.append((prosody, 0.2))
    if fluency is not None:
        weighted_terms.append((fluency, 0.2))
    if completeness is not None:
        weighted_terms.append((completeness, 0.2))
    if weighted_terms:
        total_w = sum(w for _, w in weighted_terms)
        pronunciation = round(sum(v * w for v, w in weighted_terms) / total_w, 1)
    else:
        pronunciation = None

    return {
        "recognized_text": " ".join(texts),
        "scores": {
            "pronunciation": pronunciation,
            "accuracy": accuracy,
            "fluency": fluency,
            "prosody": prosody,
            "completeness": completeness,
        },
        "words": words,
    }


@api_view(["GET"])
def azure_pronunciation_status(request):
    """Teacher only. Report whether Azure Speech credentials are configured."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    has_key = bool(getattr(settings, "AZURE_SPEECH_KEY", None))
    region = getattr(settings, "AZURE_SERVICE_REGION", None) or ""
    return JsonResponse(
        {
            "configured": has_key and bool(region),
            "region": region or None,
        }
    )


class AssessmentError(Exception):
    """Why an assessment couldn't run: `status` is the HTTP status to answer with."""

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


def _error(exc: AssessmentError) -> JsonResponse:
    return JsonResponse({"error": str(exc)}, status=exc.status)


def parse_options(data) -> dict:
    """The assessment settings from a request's fields (the defaults where missing). Raises
    AssessmentError (400) for a bad value. Also what a send keeps for its students' takes."""
    reference_text = (data.get("reference_text") or "").strip()
    language = (data.get("language") or "en-US").strip() or "en-US"
    granularity = (data.get("granularity") or "Phoneme").strip()
    if granularity not in _ALLOWED_GRANULARITIES:
        raise AssessmentError(f"granularity must be one of {sorted(_ALLOWED_GRANULARITIES)}.", 400)
    phoneme_alphabet = (data.get("phoneme_alphabet") or "IPA").strip().upper()
    if phoneme_alphabet not in _ALLOWED_ALPHABETS:
        raise AssessmentError(f"phoneme_alphabet must be one of {sorted(_ALLOWED_ALPHABETS)}.", 400)
    try:
        nbest_phoneme_count = int(data.get("nbest_phoneme_count") or 5)
    except (TypeError, ValueError):
        raise AssessmentError("nbest_phoneme_count must be an integer between 0 and 5.", 400)
    return {
        "reference_text": reference_text,
        "language": language,
        "granularity": granularity,
        "phoneme_alphabet": phoneme_alphabet,
        "enable_miscue": _parse_bool(data.get("enable_miscue"), True),
        "enable_prosody": _parse_bool(data.get("enable_prosody"), True),
        "nbest_phoneme_count": max(0, min(5, nbest_phoneme_count)),
    }


def run_assessment(audio_bytes: bytes, options: dict) -> dict:
    """Assess a WAV recording with Azure Speech Pronunciation Assessment (`options`: parse_options).
    Returns the reply of /assess/. Raises AssessmentError."""
    speech_key = getattr(settings, "AZURE_SPEECH_KEY", None)
    speech_region = getattr(settings, "AZURE_SERVICE_REGION", None)
    if not speech_key or not speech_region:
        raise AssessmentError("AZURE_SPEECH_KEY or AZURE_SERVICE_REGION is not configured on the backend.", 503)
    if not audio_bytes:
        raise AssessmentError("Uploaded audio file is empty.", 400)
    if len(audio_bytes) > _MAX_AUDIO_BYTES:
        raise AssessmentError("Audio file is too large (max 15 MB).", 400)

    reference_text = options["reference_text"]
    language = options["language"]
    granularity_name = options["granularity"]
    phoneme_alphabet = options["phoneme_alphabet"]
    enable_miscue = options["enable_miscue"]
    enable_prosody = options["enable_prosody"]
    nbest_phoneme_count = options["nbest_phoneme_count"]

    try:
        import azure.cognitiveservices.speech as speechsdk
    except ImportError as exc:
        raise AssessmentError(f"azure-cognitiveservices-speech is not installed: {exc}", 500)

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp.write(audio_bytes)
            tmp_path = tmp.name

        duration_ms = _wav_duration_ms(tmp_path)

        speech_config = speechsdk.SpeechConfig(subscription=speech_key, region=speech_region)
        speech_config.speech_recognition_language = language

        audio_config = speechsdk.audio.AudioConfig(filename=tmp_path)
        recognizer = speechsdk.SpeechRecognizer(speech_config=speech_config, audio_config=audio_config)

        granularity_enum = getattr(speechsdk.PronunciationAssessmentGranularity, granularity_name)
        pron_config = speechsdk.PronunciationAssessmentConfig(
            reference_text=reference_text,
            grading_system=speechsdk.PronunciationAssessmentGradingSystem.HundredMark,
            granularity=granularity_enum,
            enable_miscue=enable_miscue if reference_text else False,
        )
        pron_config.phoneme_alphabet = phoneme_alphabet
        if nbest_phoneme_count > 0:
            pron_config.nbest_phoneme_count = nbest_phoneme_count
        if enable_prosody:
            pron_config.enable_prosody_assessment()
        pron_config.apply_to(recognizer)

        segments: list[dict] = []
        cancel_error: list[str] = []
        done = threading.Event()

        def on_recognized(evt):
            if evt.result.reason == speechsdk.ResultReason.RecognizedSpeech:
                raw_json = evt.result.properties.get(speechsdk.PropertyId.SpeechServiceResponse_JsonResult)
                if raw_json:
                    try:
                        segments.append(json.loads(raw_json))
                    except ValueError:
                        pass

        def on_canceled(evt):
            details = evt.result.cancellation_details
            if details.reason == speechsdk.CancellationReason.Error:
                cancel_error.append(details.error_details or str(details.error_code))
            done.set()

        def on_session_stopped(_evt):
            done.set()

        recognizer.recognized.connect(on_recognized)
        recognizer.canceled.connect(on_canceled)
        recognizer.session_stopped.connect(on_session_stopped)

        recognizer.start_continuous_recognition()
        finished = done.wait(timeout=_RECOGNITION_TIMEOUT_SECONDS)
        recognizer.stop_continuous_recognition()

        if not finished:
            raise AssessmentError("Azure pronunciation assessment timed out.", 504)
        if cancel_error:
            raise AssessmentError(f"Azure Speech error: {cancel_error[0]}", 502)

        aggregated = _aggregate_segments(segments, reference_text, phoneme_alphabet)
        return {
            "reference_text": reference_text,
            "recognized_text": aggregated["recognized_text"],
            "language": language,
            "region": speech_region,
            "granularity": granularity_name,
            "phoneme_alphabet": phoneme_alphabet,
            "enable_miscue": enable_miscue if reference_text else False,
            "enable_prosody": enable_prosody,
            "duration_ms": duration_ms,
            "no_speech": len(segments) == 0,
            "scores": aggregated["scores"],
            "words": aggregated["words"],
            "raw": segments[0] if len(segments) == 1 else segments,
        }
    except AssessmentError:
        raise
    except Exception as exc:
        print("azure pronunciation assessment failed:", exc)
        raise AssessmentError(str(exc), 502)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


@api_view(["POST"])
def azure_pronunciation_assess(request):
    """Teacher only. Assess a WAV recording with Azure Speech Pronunciation Assessment API.

    Multipart form fields:
      - audio: WAV file (16 kHz mono 16-bit PCM recommended)
      - reference_text: expected English text (optional; empty runs unscripted assessment)
      - language: BCP-47 locale (default 'en-US')
      - granularity: 'Phoneme' | 'Word' | 'FullText' (default 'Phoneme')
      - phoneme_alphabet: 'IPA' | 'SAPI' (default 'IPA')
      - enable_miscue: 'true' | 'false' (default 'true')
      - enable_prosody: 'true' | 'false' (default 'true')
      - nbest_phoneme_count: 0..5 (default 5)
    """
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    audio_file = request.FILES.get("audio")
    if audio_file is None:
        return JsonResponse({"error": "audio file is required."}, status=400)
    try:
        return JsonResponse(run_assessment(audio_file.read(), parse_options(request.data)))
    except AssessmentError as exc:
        return _error(exc)


# ---- Live sends to the students ----

def _exercise_key(azure_id):
    return f"azure:exercise:{azure_id}"


def _results_key(azure_id):
    return f"azure:results:{azure_id}"  # hash: user name -> their latest take (JSON)


def _attempts_key(azure_id):
    return f"azure:attempts:{azure_id}"  # hash: user name -> takes handed in


def _load_exercise(azure_id):
    raw = settings.R_CONN.get(_exercise_key(azure_id)) if azure_id else None
    return json.loads(raw) if raw else None


def _s3():
    from .shadowing_views import _s3 as shadowing_s3
    return shadowing_s3()


def score_summary(result: dict) -> dict:
    """What the teacher's results table keeps of a take's assessment: the scores, what Azure heard,
    and each word's accuracy and error type (no phonemes: those are in the S3 .json)."""
    return {
        "scores": result.get("scores"),
        "recognized_text": result.get("recognized_text") or "",
        "no_speech": bool(result.get("no_speech")),
        "duration_ms": result.get("duration_ms"),
        "words": [
            {
                "word": w.get("word", ""),
                "accuracy_score": w.get("accuracy_score"),
                "error_type": w.get("error_type", "None"),
            }
            for w in (result.get("words") or [])[:200]
        ],
    }


@api_view(["POST"])
def azure_pronunciation_send(request):
    """Teacher only. Sends a text for the students to read aloud, with the assessment settings
    their takes are scored with. Fields: reference_text (required) and the settings of /assess/
    (parse_options). Publishes "azure_prompt"; returns {azure_id, reference_text, settings...}."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    try:
        options = parse_options(request.data)
    except AssessmentError as exc:
        return _error(exc)
    if not options["reference_text"]:
        return JsonResponse({"error": "Type the text the students should read first."}, status=400)
    if len(options["reference_text"]) > _MAX_SEND_TEXT:
        return JsonResponse({"error": f"The text is too long (at most {_MAX_SEND_TEXT} characters)."}, status=400)

    azure_id = uuid.uuid4().hex[:12]
    content = {"azure_id": azure_id, **options}
    exercise = {**content, "sent_at": timezone.now().isoformat()}
    settings.R_CONN.set(_exercise_key(azure_id), json.dumps(exercise), ex=EXERCISE_TTL_SECONDS)
    settings.R_CONN.set(AZURE_LATEST_KEY, azure_id, ex=EXERCISE_TTL_SECONDS)
    settings.R_CONN.publish("notifications", json.dumps({
        "message_type": "azure_prompt",
        "user_name": request.user.username,
        "content": content,
    }))
    return JsonResponse(exercise)


@api_view(["POST"])
def azure_pronunciation_submit(request):
    """A student's take of a sent text. Multipart: azure_id, recorded_file (the WAV).

    Scores it with Azure using the sent settings, saves the recording and the full result to S3
    (<user>_attempt<n>.wav / .json), keeps the take as the student's latest (Redis, for the
    teacher's panel after a reload) and sends it to the teacher ("azure_result"). Returns
    {take, result}: the take (as the teacher sees it) and the full assessment, for the student."""
    exercise = _load_exercise(request.data.get("azure_id"))
    if exercise is None:
        return JsonResponse({"error": "That reading exercise has ended (or was never sent)."}, status=404)
    recorded = request.FILES.get("recorded_file")
    if recorded is None or recorded.size == 0:
        return JsonResponse({"error": "The recording is required."}, status=400)
    if recorded.size > _MAX_RECORDING_BYTES:
        return JsonResponse({"error": "The recording is too long."}, status=400)
    wav_bytes = recorded.read()

    options = {k: exercise[k] for k in (
        "reference_text", "language", "granularity", "phoneme_alphabet",
        "enable_miscue", "enable_prosody", "nbest_phoneme_count",
    )}
    try:
        result = run_assessment(wav_bytes, options)
    except AssessmentError as exc:
        return _error(exc)

    user_name = request.user.username
    azure_id = exercise["azure_id"]
    attempt = settings.R_CONN.hincrby(_attempts_key(azure_id), user_name, 1)
    settings.R_CONN.expire(_attempts_key(azure_id), EXERCISE_TTL_SECONDS)
    safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", user_name) or "student"
    s3_key = f"{STUDENT_AZURE_RECORDINGS_PREFIX}{azure_id}/{safe_name}_attempt{attempt}.wav"
    try:
        _s3().put_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=s3_key, Body=wav_bytes, ContentType="audio/wav")
    except Exception as e:
        print("azure: uploading the recording failed for", user_name, e)
        return JsonResponse({"error": "Saving your recording failed. Please try again."}, status=502)

    take = {
        "user_name": user_name,
        "azure_id": azure_id,
        "attempt": attempt,
        "submitted_at": timezone.now().isoformat(),
        "recording_s3_key": s3_key,
        "score": score_summary(result),
    }
    # The full result (phonemes, Azure's raw reply) next to the recording. A failed upload is only
    # logged: the take still counts.
    try:
        record = {**take, "exercise": options, "result": result}
        _s3().put_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=s3_key[:-len(".wav")] + ".json",
                         Body=json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8"),
                         ContentType="application/json")
    except Exception as e:
        print("azure: keeping the take's result failed for", user_name, e)
    settings.R_CONN.hset(_results_key(azure_id), user_name, json.dumps(take))
    settings.R_CONN.expire(_results_key(azure_id), EXERCISE_TTL_SECONDS)
    settings.R_CONN.publish("notifications", json.dumps({
        "message_type": "azure_result",  # ws-server sends this to the teacher only
        "user_name": user_name,
        "content": take,
    }))
    return JsonResponse({"take": take, "result": result})


@api_view(["GET"])
def azure_pronunciation_results(request):
    """Teacher only. The latest sent text (or ?azure_id=...) and each student's latest take:
    {exercise: {...} | null, results: [...]}."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    exercise = _load_exercise(request.GET.get("azure_id") or settings.R_CONN.get(AZURE_LATEST_KEY))
    if exercise is None:
        return JsonResponse({"exercise": None, "results": []})
    raw = settings.R_CONN.hgetall(_results_key(exercise["azure_id"]))
    results = sorted((json.loads(v) for v in raw.values()), key=lambda r: r["user_name"])
    return JsonResponse({"exercise": exercise, "results": results})


@api_view(["GET"])
def azure_pronunciation_recording(request):
    """Teacher only: a student's latest recording (?azure_id=...&user_name=...), from S3."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    azure_id = request.GET.get("azure_id") or ""
    raw = settings.R_CONN.hget(_results_key(azure_id), request.GET.get("user_name") or "") if azure_id else None
    take = json.loads(raw) if raw else None
    if not take or not take.get("recording_s3_key"):
        return JsonResponse({"error": "That recording isn't available."}, status=404)
    try:
        body = _s3().get_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=take["recording_s3_key"])["Body"].read()
    except Exception as e:
        print("azure_pronunciation_recording: can't read", take["recording_s3_key"], e)
        return JsonResponse({"error": "The recording couldn't be read from S3."}, status=502)
    resp = HttpResponse(body, content_type="audio/wav")
    resp["Cache-Control"] = "no-store"
    return resp
