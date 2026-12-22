"""Azure Speech Pronunciation Assessment endpoints for teacher evaluation.

Uses the backend's `AZURE_SPEECH_KEY` and `AZURE_SERVICE_REGION` (never exposed to
the browser) via `azure-cognitiveservices-speech` to run scripted or unscripted
pronunciation assessment at the phoneme/syllable/word/prosody level.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import wave

from django.conf import settings
from django.http import JsonResponse
from rest_framework.decorators import api_view

_MAX_AUDIO_BYTES = 15 * 1024 * 1024  # 15 MB (~7.5 minutes of 16 kHz mono 16-bit WAV)
_RECOGNITION_TIMEOUT_SECONDS = 60

_ALLOWED_GRANULARITIES = {"Phoneme", "Word", "FullText"}
_ALLOWED_ALPHABETS = {"IPA", "SAPI"}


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


def _extract_word(raw_word: dict) -> dict:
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

    return {
        "word": raw_word.get("Word", ""),
        "accuracy_score": pa.get("AccuracyScore"),
        "error_type": pa.get("ErrorType", "None"),
        "prosody_errors": prosody_errors,
        "offset_ms": _ticks_to_ms(raw_word.get("Offset")),
        "duration_ms": _ticks_to_ms(raw_word.get("Duration")),
        "syllables": syllables,
        "phonemes": phonemes,
    }


def _aggregate_segments(segments: list[dict], reference_text: str) -> dict:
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
        words = [_extract_word(w) for w in (nbest.get("Words") or [])]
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
        seg_words = [_extract_word(w) for w in (nbest.get("Words") or [])]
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

    speech_key = getattr(settings, "AZURE_SPEECH_KEY", None)
    speech_region = getattr(settings, "AZURE_SERVICE_REGION", None)
    if not speech_key or not speech_region:
        return JsonResponse(
            {"error": "AZURE_SPEECH_KEY or AZURE_SERVICE_REGION is not configured on the backend."},
            status=503,
        )

    audio_file = request.FILES.get("audio")
    if audio_file is None:
        return JsonResponse({"error": "audio file is required."}, status=400)
    audio_bytes = audio_file.read()
    if not audio_bytes:
        return JsonResponse({"error": "Uploaded audio file is empty."}, status=400)
    if len(audio_bytes) > _MAX_AUDIO_BYTES:
        return JsonResponse({"error": "Audio file is too large (max 15 MB)."}, status=400)

    reference_text = (request.data.get("reference_text") or "").strip()
    language = (request.data.get("language") or "en-US").strip() or "en-US"
    granularity_name = (request.data.get("granularity") or "Phoneme").strip()
    if granularity_name not in _ALLOWED_GRANULARITIES:
        return JsonResponse(
            {"error": f"granularity must be one of {sorted(_ALLOWED_GRANULARITIES)}."},
            status=400,
        )
    phoneme_alphabet = (request.data.get("phoneme_alphabet") or "IPA").strip().upper()
    if phoneme_alphabet not in _ALLOWED_ALPHABETS:
        return JsonResponse(
            {"error": f"phoneme_alphabet must be one of {sorted(_ALLOWED_ALPHABETS)}."},
            status=400,
        )
    enable_miscue = _parse_bool(request.data.get("enable_miscue"), True)
    enable_prosody = _parse_bool(request.data.get("enable_prosody"), True)
    try:
        nbest_phoneme_count = int(request.data.get("nbest_phoneme_count") or 5)
    except (TypeError, ValueError):
        return JsonResponse({"error": "nbest_phoneme_count must be an integer between 0 and 5."}, status=400)
    nbest_phoneme_count = max(0, min(5, nbest_phoneme_count))

    try:
        import azure.cognitiveservices.speech as speechsdk
    except ImportError as exc:
        return JsonResponse({"error": f"azure-cognitiveservices-speech is not installed: {exc}"}, status=500)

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
            return JsonResponse({"error": "Azure pronunciation assessment timed out."}, status=504)
        if cancel_error:
            return JsonResponse({"error": f"Azure Speech error: {cancel_error[0]}"}, status=502)

        aggregated = _aggregate_segments(segments, reference_text)
        return JsonResponse(
            {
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
        )
    except Exception as exc:
        print("azure_pronunciation_assess failed:", exc)
        return JsonResponse({"error": str(exc)}, status=502)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
