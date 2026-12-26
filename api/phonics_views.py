"""PhonicsAnalyser Django proxy endpoints.

Forwards authenticated student/teacher phonics drills server-to-server to
VoiceAnalyzer's isolated `/api/v1/phonics/*` pipeline (reusing the same
VOICE_ANALYZER_URL and VOICE_ANALYZER_API_KEY env vars as shadowing_views.py,
so X-API-Key is never exposed to browsers).

Endpoints:
  POST /api/phonics/attempt/    Unified scoring endpoint dispatching by `drill_type`:
                                  - "single"           -> /api/v1/phonics/score
                                  - "repeat"           -> /api/v1/phonics/score-repeat
                                  - "word_drill"       -> /api/v1/phonics/score-word-drill
                                  - "voiceless"        -> /api/v1/phonics/score-voiceless
                                  - "voiceless_repeat" -> /api/v1/phonics/score-voiceless-repeat
                                  - "viet_clipped"     -> /api/v1/phonics/score-viet-clipped
                                    (Vietnamese letters clipped to a schwa, "t, t, b")
  GET  /api/phonics/pronounce/  Reference pronunciation audio (cached in memory per target/mode)
  GET  /api/phonics/phonemes/   Target IPA + plain-English hints preview
  GET  /api/phonics/videos/     Teacher only: single-letter coaching video URL map (from videos.json)
  GET  /api/phonics/health/     Phonics pipeline health/readiness check
  POST /api/phonics/send/       Teacher only: send letters/digraphs to the students to listen to
  POST /api/phonics/submit/     A student hands in their take (recording + score) for the teacher
  GET  /api/phonics/results/    Teacher only: the latest sent exercise and each student's latest take
  GET  /api/phonics/recording/  Teacher only: a student's handed-in recording
  GET  /api/phonics/question_sounds/   Teacher only: the sounds in a Phonics question's items
  POST /api/phonics/assess_question/   A student's take of a Phonics question (format 15) in a quiz
"""

from collections import OrderedDict
import json
import os
import re
import threading
import unicodedata
import uuid

import requests
from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from rest_framework.decorators import api_view

_LEGACY_EVALUATE_URL = os.environ.get("VOICE_ANALYZER_EVALUATE_URL", "")
VOICE_ANALYZER_URL = (
    os.environ.get("VOICE_ANALYZER_URL")
    or re.sub(r"/api/evaluate/?$", "", _LEGACY_EVALUATE_URL)
    or "http://127.0.0.1:8001"
).rstrip("/")
VOICE_ANALYZER_API_KEY = os.environ.get("VOICE_ANALYZER_API_KEY", "")

# Tuple timeout (connect_sec, read_sec): read window accommodates first-request
# lazy loading of PhonicsAnalyser's Wav2Vec2 weights (~5-15s cold, ~0.3-1s warm).
PHONICS_CONNECT_TIMEOUT = 5
PHONICS_READ_TIMEOUT = int(os.environ.get("PHONICS_ANALYZER_TIMEOUT", "60"))
PHONICS_TIMEOUT = (PHONICS_CONNECT_TIMEOUT, PHONICS_READ_TIMEOUT)

_DRILL_ENDPOINTS = {
    "single": "/api/v1/phonics/score",
    "repeat": "/api/v1/phonics/score-repeat",
    "word_drill": "/api/v1/phonics/score-word-drill",
    "voiceless": "/api/v1/phonics/score-voiceless",
    "voiceless_repeat": "/api/v1/phonics/score-voiceless-repeat",
    # Vietnamese letters clipped to a schwa ("tờ, bờ" sent as "t, b"): letters/viet/clipped_to_schwa/.
    "viet_clipped": "/api/v1/phonics/score-viet-clipped",
    # A sent exercise with a target sound: scored as a Phonics quiz question (question_as_drill).
    "question": "/api/v1/phonics/score-question",
}
_VALID_SINGLE_MODES = {"auto", "letter", "word", "letter_name"}
_VALID_PRONOUNCE_MODES = _VALID_SINGLE_MODES | {"voiceless", "viet", "viet_clipped"}

# Bounded in-memory LRU cache for reference clips (a-z + 9 voiceless sounds + common words),
# revalidated against VoiceAnalyzer via HTTP ETag / If-None-Match (304 Not Modified) so
# replaced .wav files take effect immediately while unchanged clips send zero audio bytes.
_PRONOUNCE_CACHE_MAX = 128
_PRONOUNCE_CACHE: OrderedDict[tuple[str, str], tuple[bytes, str, str, str]] = OrderedDict()
_PRONOUNCE_CACHE_LOCK = threading.Lock()


def _auth_headers() -> dict[str, str]:
    return {"X-API-Key": VOICE_ANALYZER_API_KEY} if VOICE_ANALYZER_API_KEY else {}


def _extract_upstream_error(res: requests.Response, fallback: str) -> str:
    try:
        payload = res.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict) and "detail" in payload:
        detail = payload["detail"]
        if isinstance(detail, str) and detail.strip():
            return detail
        if isinstance(detail, list):
            parts = [str(d.get("msg", d)) if isinstance(d, dict) else str(d) for d in detail]
            joined = "; ".join(p for p in parts if p)
            if joined:
                return joined
    return fallback


def _upstream_error_status(upstream_status: int) -> int:
    # Preserve client validation errors (400/422) as 400 so the UI can show actionable feedback;
    # map auth/server failures to 502 Bad Gateway.
    if upstream_status in (400, 422):
        return 400
    return 502


@api_view(["POST"])
def phonics_attempt(request):
    """Unified phonics scoring endpoint for the student/teacher frontend.

    Multipart fields:
      - audio (file, required): recorded/uploaded audio clip
      - target (str, required): letter, word, or comma-separated repeat sequence
      - drill_type (str, optional): "single" (default), "repeat", "voiceless", "voiceless_repeat"
      - mode (str, optional): for drill_type="single": "auto" (default), "letter", "word", "letter_name"
      - expected_count (int, optional): for repeat drills, expected number of attempts
      - guard_against (str, optional): comma-separated letter(s)/digraph(s) to strictly guard against (e.g. "b" for "p")
      - target_sound (str, required for drill_type="question"): the IPA consonant that decides, as
        the exercise was sent with (see phonics_send). The reply is PhonicsAnalyser's question
        result with the drills' fields added (question_as_drill).
    """
    drill_type = (request.data.get("drill_type") or "single").strip().lower()
    endpoint = _DRILL_ENDPOINTS.get(drill_type)
    if not endpoint:
        return JsonResponse(
            {
                "error": (
                    f"Invalid drill_type {drill_type!r}. "
                    f"Expected one of: {', '.join(sorted(_DRILL_ENDPOINTS))}."
                )
            },
            status=400,
        )

    target = (request.data.get("target") or "").strip()
    if not target:
        return JsonResponse({"error": "target is required."}, status=400)

    audio_file = request.FILES.get("audio")
    if audio_file is None:
        return JsonResponse({"error": "audio file is required."}, status=400)
    audio_bytes = audio_file.read()
    if not audio_bytes:
        return JsonResponse({"error": "Uploaded audio file is empty."}, status=400)

    form_data: dict[str, str] = {"target": target}
    if drill_type == "single":
        mode = (request.data.get("mode") or "auto").strip().lower()
        if mode not in _VALID_SINGLE_MODES:
            return JsonResponse(
                {"error": f"Invalid mode {mode!r}. Expected one of: {', '.join(sorted(_VALID_SINGLE_MODES))}."},
                status=400,
            )
        form_data["mode"] = mode
    elif drill_type == "question":
        target_sound = str(request.data.get("target_sound") or "").strip()
        if not target_sound:
            return JsonResponse({"error": "target_sound is required."}, status=400)
        form_data["target_sound"] = target_sound
    elif drill_type in ("repeat", "word_drill", "voiceless_repeat"):
        raw_count = request.data.get("expected_count")
        if raw_count is not None and str(raw_count).strip() != "":
            try:
                count_int = int(raw_count)
                if count_int <= 0:
                    raise ValueError("must be positive")
            except (TypeError, ValueError):
                return JsonResponse({"error": "expected_count must be a positive integer."}, status=400)
            form_data["expected_count"] = str(count_int)

    guard_against = (request.data.get("guard_against") or "").strip()
    if guard_against and drill_type in ("single", "repeat", "word_drill"):
        form_data["guard_against"] = guard_against

    filename = getattr(audio_file, "name", None) or "recording.wav"
    content_type = getattr(audio_file, "content_type", None) or "application/octet-stream"

    url = f"{VOICE_ANALYZER_URL}{endpoint}"
    try:
        res = requests.post(
            url,
            data=form_data,
            files={"audio": (filename, audio_bytes, content_type)},
            headers=_auth_headers(),
            timeout=PHONICS_TIMEOUT,
        )
    except requests.RequestException as exc:
        print(f"phonics: can't reach VoiceAnalyzer at {url}:", exc)
        return JsonResponse({"error": "Can't reach the phonics assessment server."}, status=502)

    if not res.ok:
        detail = _extract_upstream_error(res, f"Phonics scoring failed ({res.status_code}).")
        return JsonResponse({"error": detail}, status=_upstream_error_status(res.status_code))

    try:
        result = res.json()
    except ValueError:
        return JsonResponse({"error": "Invalid JSON from phonics assessment server."}, status=502)

    if isinstance(result, dict):
        if drill_type == "question":
            result = question_as_drill(result)
        result.setdefault("drill_type", drill_type)
    return JsonResponse(result)


def question_as_drill(result):
    """A question result (PhonicsAnalyser's score-question: pass/fail per word) with the fields of
    the drills' replies added, so the Phonics tab, the students' view, _score_summary and the
    teacher app show it as they show a drill: overall_score (the share of the counted words that
    passed), grade, and one occurrence per item, with `counts` (False: a letter, or a word without
    the target sound: practice) and `passed`."""
    items = [it for it in (result.get("items") or []) if isinstance(it, dict)]
    counted = [it for it in items if it.get("counts")]
    passed = sum(bool(it.get("passed")) for it in counted)

    def grade(it):
        return ("Practice" if not it.get("counts") else "Missing" if it.get("missing")
                else "Passed" if it.get("passed") else "Failed")

    return {
        **result,
        "overall_score": round(100.0 * passed / len(counted), 1) if counted else 0.0,
        "grade": "Passed" if counted and passed == len(counted) else "Try Again",
        "occurrences": [
            {
                "index": it.get("index"),
                "target": it.get("target"),
                "score": it.get("score") or 0.0,
                "grade": grade(it),
                "missing": bool(it.get("missing")),
                "counts": bool(it.get("counts")),
                "passed": bool(it.get("passed")),
                "heard_phonemes": it.get("heard_phonemes") or [],
                # The target sound's verdict and what was heard for it ("s" for a devoiced /z/,
                # "" dropped, None not judged): PhonicsAnalyser's question_scorer.
                "target_status": it.get("target_status"),
                "target_heard": it.get("target_heard"),
                # The speech model's own guess, when it heard a different sound altogether: a hint.
                "model_heard": it.get("model_heard"),
                # Where the target sound is in the recording, [start, end] ms: for the waveform.
                "target_span_ms": _span(it.get("target_span_ms")),
                # With two target sounds ("s,z"): the word's own, which the fields above are about,
                # and each of its target sounds (a word may have both).
                "target_sound": it.get("target_sound"),
                "targets": _targets(it.get("targets")),
                "start_ms": it.get("start_ms") or 0,
                "end_ms": it.get("end_ms") or 0,
                "feedback": [it["tip"]] if it.get("tip") else [],
            }
            for it in items
        ],
    }


@api_view(["GET"])
def phonics_pronounce(request):
    """Stream reference pronunciation audio from VoiceAnalyzer with ETag revalidation."""
    target = (request.query_params.get("target") or "").strip()
    if not target:
        return JsonResponse({"error": "target query parameter is required."}, status=400)
    mode = (request.query_params.get("mode") or "auto").strip().lower()
    if mode not in _VALID_PRONOUNCE_MODES:
        return JsonResponse(
            {"error": f"Invalid mode {mode!r}. Expected one of: {', '.join(sorted(_VALID_PRONOUNCE_MODES))}."},
            status=400,
        )
    refresh = (request.query_params.get("refresh") or "").strip().lower() in ("1", "true", "yes")
    cache_key = (target.lower(), mode)

    cached = None
    if not refresh:
        with _PRONOUNCE_CACHE_LOCK:
            cached = _PRONOUNCE_CACHE.get(cache_key)

    headers = _auth_headers()
    if cached is not None and cached[3]:
        headers["If-None-Match"] = cached[3]

    url = f"{VOICE_ANALYZER_URL}/api/v1/phonics/pronounce"
    try:
        res = requests.get(
            url,
            params={"target": target, "mode": mode},
            headers=headers,
            timeout=PHONICS_TIMEOUT,
        )
    except requests.RequestException as exc:
        print(f"phonics: can't reach VoiceAnalyzer at {url}:", exc)
        return JsonResponse({"error": "Can't reach the phonics assessment server."}, status=502)

    if res.status_code == 304 and cached is not None:
        data, content_type, source, etag = cached
        with _PRONOUNCE_CACHE_LOCK:
            _PRONOUNCE_CACHE.move_to_end(cache_key)
    else:
        if not res.ok:
            detail = _extract_upstream_error(res, f"Pronunciation audio failed ({res.status_code}).")
            return JsonResponse({"error": detail}, status=_upstream_error_status(res.status_code))

        data = res.content
        content_type = res.headers.get("Content-Type", "audio/wav")
        source = res.headers.get("X-Audio-Source", "server")
        etag = res.headers.get("ETag", "")

        if etag:
            with _PRONOUNCE_CACHE_LOCK:
                _PRONOUNCE_CACHE[cache_key] = (data, content_type, source, etag)
                _PRONOUNCE_CACHE.move_to_end(cache_key)
                while len(_PRONOUNCE_CACHE) > _PRONOUNCE_CACHE_MAX:
                    _PRONOUNCE_CACHE.popitem(last=False)

    resp = HttpResponse(data, content_type=content_type)
    resp["X-Audio-Source"] = source
    if etag:
        resp["ETag"] = etag
    resp["Cache-Control"] = "no-store"
    return resp


@api_view(["GET"])
def phonics_phonemes(request):
    """Preview target IPA phonemes and plain-English hints."""
    target = (request.query_params.get("target") or "").strip()
    if not target:
        return JsonResponse({"error": "target query parameter is required."}, status=400)
    mode = (request.query_params.get("mode") or "auto").strip().lower()
    if mode not in _VALID_SINGLE_MODES:
        return JsonResponse(
            {"error": f"Invalid mode {mode!r}. Expected one of: {', '.join(sorted(_VALID_SINGLE_MODES))}."},
            status=400,
        )

    url = f"{VOICE_ANALYZER_URL}/api/v1/phonics/phonemes"
    try:
        res = requests.get(
            url,
            params={"target": target, "mode": mode},
            headers=_auth_headers(),
            timeout=(PHONICS_CONNECT_TIMEOUT, 15),
        )
    except requests.RequestException as exc:
        print(f"phonics: can't reach VoiceAnalyzer at {url}:", exc)
        return JsonResponse({"error": "Can't reach the phonics assessment server."}, status=502)

    if not res.ok:
        detail = _extract_upstream_error(res, f"Phoneme lookup failed ({res.status_code}).")
        return JsonResponse({"error": detail}, status=_upstream_error_status(res.status_code))

    try:
        return JsonResponse(res.json())
    except ValueError:
        return JsonResponse({"error": "Invalid JSON from phonics assessment server."}, status=502)


@api_view(["GET"])
def phonics_videos(request):
    """Teacher only. Fetch single-letter coaching video URLs from PhonicsAnalyser's videos.json."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    url = f"{VOICE_ANALYZER_URL}/api/v1/phonics/videos"
    try:
        res = requests.get(
            url,
            headers=_auth_headers(),
            timeout=(PHONICS_CONNECT_TIMEOUT, 10),
        )
    except requests.RequestException as exc:
        print(f"phonics: can't reach VoiceAnalyzer at {url}:", exc)
        return JsonResponse({"error": "Can't reach the phonics assessment server."}, status=502)

    if not res.ok:
        detail = _extract_upstream_error(res, f"Phonics videos lookup failed ({res.status_code}).")
        return JsonResponse({"error": detail}, status=_upstream_error_status(res.status_code))

    try:
        resp = JsonResponse(res.json())
    except ValueError:
        return JsonResponse({"error": "Invalid JSON from phonics assessment server."}, status=502)
    resp["Cache-Control"] = "no-store"
    return resp


@api_view(["GET"])
def phonics_health(request):
    """Check VoiceAnalyzer's phonics pipeline readiness."""
    url = f"{VOICE_ANALYZER_URL}/api/v1/phonics/health"
    try:
        res = requests.get(url, timeout=(PHONICS_CONNECT_TIMEOUT, 10))
    except requests.RequestException as exc:
        print(f"phonics: can't reach VoiceAnalyzer at {url}:", exc)
        return JsonResponse({"error": "Can't reach the phonics assessment server."}, status=502)

    if not res.ok:
        detail = _extract_upstream_error(res, f"Phonics health check failed ({res.status_code}).")
        return JsonResponse({"error": detail}, status=502)

    try:
        return JsonResponse(res.json())
    except ValueError:
        return JsonResponse({"error": "Invalid JSON from phonics assessment server."}, status=502)


@api_view(["GET"])
def phonics_videos(request):
    """Teacher only. Fetch single-letter coaching video URLs from PhonicsAnalyser's videos.json."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    url = f"{VOICE_ANALYZER_URL}/api/v1/phonics/videos"
    try:
        res = requests.get(
            url,
            headers=_auth_headers(),
            timeout=(PHONICS_CONNECT_TIMEOUT, 10),
        )
    except requests.RequestException as exc:
        print(f"phonics: can't reach VoiceAnalyzer at {url}:", exc)
        return JsonResponse({"error": "Can't reach the phonics assessment server."}, status=502)

    if not res.ok:
        detail = _extract_upstream_error(res, f"Phonics videos lookup failed ({res.status_code}).")
        return JsonResponse({"error": detail}, status=_upstream_error_status(res.status_code))

    try:
        resp = JsonResponse(res.json())
    except ValueError:
        return JsonResponse({"error": "Invalid JSON from phonics assessment server."}, status=502)
    resp["Cache-Control"] = "no-store"
    return resp


# A sent exercise and its handed-in takes are kept in Redis for a day, like the live Shadowing ones.
EXERCISE_TTL_SECONDS = 24 * 60 * 60
LATEST_KEY = "phonics:latest"  # id of the most recently sent exercise
# Students' handed-in recordings, under the same S3 root as Shadowing's (dev/ locally):
# phuyenenglish/<root>audios/student_phonics_recordings/<phonics_id>/<user>_attempt<n>.wav
STUDENT_RECORDINGS_PREFIX = f"{settings.SHADOWING_S3_ROOT}audios/student_phonics_recordings/"
_MAX_RECORDING_BYTES = 10 * 1024 * 1024


def _latest_key(voice):
    # The last exercise sent with this voice: the English and Vietnamese subtabs each list theirs.
    return f"{LATEST_KEY}:{voice}"


def _exercise_key(phonics_id):
    return f"phonics:exercise:{phonics_id}"


def _results_key(phonics_id):
    return f"phonics:results:{phonics_id}"  # hash: user name -> their latest take (JSON)


def _attempts_key(phonics_id):
    return f"phonics:attempts:{phonics_id}"  # hash: user name -> takes handed in


def _load_exercise(phonics_id):
    raw = settings.R_CONN.get(_exercise_key(phonics_id)) if phonics_id else None
    return json.loads(raw) if raw else None


def _s3():
    from .shadowing_views import _s3 as shadowing_s3
    return shadowing_s3()


# How the sent sounds are voiced (the teacher's dropdown choice in the Phonics tab).
# In English the voiceless letters (_AUTO_VOICELESS: s, t, sh, th...) are voiceless as typed; "TH" is
# a voiced th. A trailing "-" still makes an item voiceless (older strings like "s-, s-, miss").
_SEND_VOICES = {"voiced_english", "voiced_vietnamese"}
# At most this many letters and words in a live send or a Phonics question: fewer pauses to find
# in one recording, so fewer items scored against the wrong stretch (PhonicsAnalyser allows 12).
_SEND_MAX_ITEMS = 3
_SEND_MAX_ITEM_LENGTH = 16
# A trailing "-" marks one item voiceless whatever the dropdown says: "s-, s-, miss".
VOICELESS_MARKER = "-"
# An item: letters (any script, so PhonicsAnalyser's custom sounds like "sờ-v" from
# assets/phonics/words/custom_phonemes.json work), hyphens only between letters, then the
# optional voiceless marker. "sờ-v" is one custom sound; "s-" is a voiceless s. An apostrophe
# between letters makes a contraction ("he's"), played from PhonicsAnalyser's assets/phonics/contractions/.
_SEND_ITEM = re.compile(r"((?:[^\W\d_]+)(?:[-'][^\W\d_]+)*)(-?)")
# What PhonicsAnalyser can play/score, by voicing. Keep in step with PhonicsAnalyser's
# voiceless_metrics.VOICELESS_TARGET_PHONEMES and phonetics.DIGRAPH_PHONEMES.
_VOICELESS_SOUNDS = {"p", "t", "c", "k", "ck", "ch", "f", "ph", "s", "sh", "th", "h"}
_DIGRAPHS = {"ch", "sh", "th", "ng", "wh", "ph", "ck", "qu"}
# English Phonics: the voiceless letters and digraphs are voiceless as typed, "s" and "th"
# included ("s, s, miss"). A voiced s is typed "z"; a voiced th (as in "this") is typed "TH", in
# capitals. The "-" marker is still read, but no longer needed. Keep in step with the frontend's
# phonicsPrompt.ts AUTO_VOICELESS / VOICED_TH.
_AUTO_VOICELESS = set(_VOICELESS_SOUNDS)
_VOICED_TH = "TH"
# Vietnamese Phonics: each letter is typed as it is said, with this schwa ("tờ"); it isn't part of
# the item ("t"). Keep in step with the frontend's phonicsPrompt.ts VIET_SCHWA.
VIET_SCHWA = "ờ"


_YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtube-nocookie.com", "www.youtube-nocookie.com"}


def _youtube_video_id(url: str) -> str | None:
    """The video ID of a YouTube link (youtu.be/ID, youtube.com/watch?v=ID, /embed/ID, /shorts/ID,
    /live/ID) or of a bare 11-character ID; None if it isn't one."""
    from urllib.parse import parse_qs, urlparse

    url = url.strip()
    if _YOUTUBE_ID.fullmatch(url):
        return url
    parsed = urlparse(url if "://" in url else f"https://{url}")
    host = (parsed.hostname or "").lower()
    parts = [p for p in parsed.path.split("/") if p]
    candidate = None
    if host == "youtu.be" and parts:
        candidate = parts[0]
    elif host in _YOUTUBE_HOSTS:
        if parts[:1] == ["watch"]:
            candidate = (parse_qs(parsed.query).get("v") or [None])[0]
        elif len(parts) >= 2 and parts[0] in ("embed", "shorts", "live", "v"):
            candidate = parts[1]
    return candidate if candidate and _YOUTUBE_ID.fullmatch(candidate) else None


def _is_letter_or_digraph(item: str) -> bool:
    return len(item) == 1 or item in _DIGRAPHS


def _send_item_error(item: str, voice: str) -> str | None:
    """Why `item` can't be sent with `voice` (None if it can)."""
    if voice == "voiceless" and item not in _VOICELESS_SOUNDS:
        return (
            f'"{item}" can\'t be voiceless: only {", ".join(sorted(_VOICELESS_SOUNDS))} are. '
            f"Words only work with Standard (letters & words)."
        )
    if voice in ("voiced_vietnamese", "vietnamese_clipped") and not _is_letter_or_digraph(item):
        return (f'"{item}{VIET_SCHWA if voice == "vietnamese_clipped" else ""}" can\'t be sent as Vietnamese: '
                'type a Vietnamese letter as it is said, e.g. "tờ, bờ, chờ".')
    return None


def parse_items(text: str, voice: str) -> list[tuple[str, str]]:
    """The items of "z, z, is" / "s-, s-, miss" as (item, voicing): lower case, without the
    voiceless marker. The items are separated by commas: spaces alone ("ease ease easy") are
    refused, so what the teacher typed is what the students see and say. Raises ValueError with a
    message for the teacher."""
    crowded = next((p.strip() for p in str(text or "").split(",") if len(p.split()) > 1), None)
    if crowded:
        raise ValueError(
            f'"{crowded}": put a comma between the letters and words, e.g. "ease, ease, easy".'
        )
    tokens = [x for x in re.split(r"[,\s]+", str(text or "").strip()) if x]
    if not tokens:
        raise ValueError("Enter at least one letter or digraph.")
    if len(tokens) > _SEND_MAX_ITEMS:
        raise ValueError(f"At most {_SEND_MAX_ITEMS} letters and words.")
    items = []
    for token in tokens:
        # NFC: a Vietnamese keyboard may send "ờ" decomposed; PhonicsAnalyser's lexicon keys are NFC.
        match = _SEND_ITEM.fullmatch(unicodedata.normalize("NFC", token).replace("’", "'"))
        if not match or len(match.group(1)) > _SEND_MAX_ITEM_LENGTH:
            raise ValueError(
                f'"{token}": use letters only (a custom sound may have a "-" inside, e.g. sờ-v), '
                'with an optional "-" at the end for voiceless (e.g. s-).'
            )
        item = match.group(1).lower()
        marked = bool(match.group(2))
        # Vietnamese Phonics: a letter as it is said, "tờ" -> "t", played and scored clipped to
        # the schwa (letters/viet/clipped_to_schwa/t.wav), as the frontend's parsePhonicsString.
        if voice == "voiced_vietnamese":
            if marked or not item.endswith(VIET_SCHWA) or len(item) == len(VIET_SCHWA):
                raise ValueError(f'"{token}": type a Vietnamese letter as it is said, e.g. "tờ, bờ, chờ".')
            item = item[: -len(VIET_SCHWA)]
            error = _send_item_error(item, "vietnamese_clipped")
            if error:
                raise ValueError(error)
            items.append((item, "vietnamese_clipped"))
            continue
        auto_voiceless = voice == "voiced_english" and item in _AUTO_VOICELESS and match.group(1) != _VOICED_TH
        item_voice = "voiceless" if marked or auto_voiceless else voice
        error = _send_item_error(item, item_voice)
        if error:
            raise ValueError(error)
        items.append((item, item_voice))
    return items


@api_view(["POST"])
def phonics_send(request):
    """Teacher only. Sends letters, digraphs or words to the students, who get a Play button for
    them (they fetch the audio themselves from /api/phonics/pronounce/).

    Fields:
      - letters (str, required): items separated by commas or spaces, e.g. "z, z, is". An item
        ending in "-" is voiceless whatever `voice` says: "s-, s-, miss". Custom sounds from
        PhonicsAnalyser's words folder (e.g. "sờ-v") are items too, with English voicing.
      - voice (str, optional): the default voicing of items without a trailing "-":
        "voiced_english" (default) or "voiced_vietnamese"
      - show_letters ("true"/"false", optional): show the letters/words to the students under the
        Play button (default: hidden, a listening exercise)
      - video_url (str, optional): a YouTube link (e.g. an unlisted coaching video); the students
        get its video ID and watch it in the app's YouTube player
      - normalize ("true"/"false", optional): the students' takes are raised to full volume before
        they're scored (default: off, raw takes)
      - target_sound (str, optional): an IPA consonant of the words ("z" in "ease, ease, easy"), or
        two, comma-separated ("s,z" in "bus, buzz, bus"), for Standard (letters & words) only. The
        students' takes are then scored as a Phonics quiz question: only the words with a target
        sound count, and only it decides (drill "question" of phonics_attempt). Refused (400) when
        none of the words has one of them.

    Publishes a "phonics_prompt" message (the ws-server broadcasts it). Returns
    {phonics_id, letters, voices, voice, show_letters, video_id, target_sound, normalize}: the items without
    the marker (lower case), each item's voicing, the dropdown's, whether the students see the
    items, the YouTube video ID (None without a video) and the target sound (None without one)."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    voice = str(request.data.get("voice") or "voiced_english").strip().lower()
    if voice not in _SEND_VOICES:
        return JsonResponse(
            {"error": f"Invalid voice {voice!r}. Expected one of: {', '.join(sorted(_SEND_VOICES))}."},
            status=400,
        )
    try:
        items = parse_items(request.data.get("letters"), voice)
    except ValueError as e:
        return JsonResponse({"error": str(e)}, status=400)
    # One item alone must be a word: a single letter or digraph is sent at least twice ("s, s").
    if len(items) == 1 and _is_letter_or_digraph(items[0][0]):
        only = items[0][0] + (VIET_SCHWA if items[0][1] == "vietnamese_clipped" else "")
        return JsonResponse(
            {"error": f'"{only}": a letter can\'t be sent alone. Send it twice ("{only}, {only}") or send a word.'},
            status=400,
        )
    letters = [item for item, _ in items]
    voices = [item_voice for _, item_voice in items]

    try:
        sounds = target_sound_list(request.data.get("target_sound"))
    except ValueError as e:
        return JsonResponse({"error": str(e)}, status=400)
    target_sound = ",".join(sounds) or None
    if target_sound:
        error = _send_target_sound_error(request.data.get("letters"), voice, sounds)
        if error:
            return error

    phonics_id = uuid.uuid4().hex[:12]
    show_letters = str(request.data.get("show_letters") or "").strip().lower() in ("1", "true", "yes", "on")
    normalize = str(request.data.get("normalize") or "").strip().lower() in ("1", "true", "yes", "on")
    video_url = str(request.data.get("video_url") or "").strip()
    video_id = None
    if video_url:
        video_id = _youtube_video_id(video_url)
        if not video_id:
            return JsonResponse(
                {"error": "The video link must be a YouTube video, e.g. https://youtu.be/… or https://www.youtube.com/watch?v=…"},
                status=400,
            )
    content = {
        "phonics_id": phonics_id, "letters": letters, "voices": voices, "voice": voice, "show_letters": show_letters,
        "video_id": video_id, "target_sound": target_sound, "normalize": normalize,
    }
    # Kept so the students can hand in takes and the teacher's panel can show them after a reload.
    exercise = {**content, "sent_at": timezone.now().isoformat()}
    settings.R_CONN.set(_exercise_key(phonics_id), json.dumps(exercise), ex=EXERCISE_TTL_SECONDS)
    settings.R_CONN.set(LATEST_KEY, phonics_id, ex=EXERCISE_TTL_SECONDS)
    settings.R_CONN.set(_latest_key(voice), phonics_id, ex=EXERCISE_TTL_SECONDS)
    settings.R_CONN.publish("notifications", json.dumps({
        "message_type": "phonics_prompt",
        "user_name": request.user.username,
        "content": content,
    }))
    return JsonResponse(content)


MAX_TARGET_SOUNDS = 2  # as PhonicsAnalyser's question_scorer


def target_sound_list(value):
    """ "s, z" -> ["s", "z"] (duplicates dropped); "" or None -> []. Raises ValueError for more than
    MAX_TARGET_SOUNDS. Used for a send and a Phonics question's scoring_options."""
    sounds = list(dict.fromkeys(t.strip() for t in str(value or "").split(",") if t.strip()))
    if len(sounds) > MAX_TARGET_SOUNDS:
        raise ValueError(f"At most {MAX_TARGET_SOUNDS} target sounds.")
    return sounds


def _send_target_sound_error(letters, voice, sounds):
    """Why a send can't have these target sounds (a 400 response), or None: the items are scored as
    a quiz question, so as there, English voicing, at least one word, and a word with each sound."""
    if voice != "voiced_english":
        return JsonResponse({"error": "A target sound needs “Standard (letters & words)”."}, status=400)
    try:
        target = question_target(letters)
    except ValueError as e:
        return JsonResponse({"error": str(e)}, status=400)
    body, error = _analyser("GET", "/api/v1/phonics/question-sounds", params={"target": target})
    if error:
        return error
    consonants = {str(s.get("ipa")) for s in body.get("sounds") or [] if isinstance(s, dict) and not s.get("vowel")}
    for sound in sounds:
        if sound not in consonants:
            return JsonResponse({"error": f"None of the words has the sound /{sound}/."}, status=400)
    return None


def _number(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if 0 <= n <= 100 else None


def _targets(value):
    """A word's verdict per target sound, as PhonicsAnalyser gives it, the fields checked."""
    out = []
    for t in value if isinstance(value, list) else []:
        if isinstance(t, dict) and isinstance(t.get("sound"), str):
            out.append({
                "sound": t["sound"][:8],
                "passed": bool(t.get("passed")),
                "status": t.get("status") if isinstance(t.get("status"), str) else None,
                "heard": t["heard"][:8] if isinstance(t.get("heard"), str) else None,
                "model_heard": t["model_heard"][:8] if isinstance(t.get("model_heard"), str) else None,
                "span_ms": _span(t.get("span_ms")),
            })
    return out


def _span(value):
    """[start, end] ms from PhonicsAnalyser, or None."""
    if (isinstance(value, list) and len(value) == 2 and all(isinstance(v, (int, float)) for v in value)
            and 0 <= value[0] < value[1]):
        return [int(value[0]), int(value[1])]
    return None


def _score_summary(raw):
    """What the teacher sees of the student's score (their Get Score reply from /attempt/): the
    overall score and grade, the feedback, and one score per sound. None when there's no score
    (a voiceless/voiced mix can't be scored)."""
    try:
        result = json.loads(raw) if raw else None
    except ValueError:
        return None
    if not isinstance(result, dict) or _number(result.get("overall_score")) is None:
        return None
    occurrences = result.get("occurrences") if isinstance(result.get("occurrences"), list) else []
    return {
        "overall_score": _number(result["overall_score"]),
        "grade": str(result.get("grade") or "")[:40],
        "feedback": [str(f)[:300] for f in (result.get("feedback") or [])[:12] if isinstance(f, str)],
        "sounds": [
            {
                "target": str(o.get("target") or "")[:20],
                "score": _number(o.get("score")),
                "grade": str(o.get("grade") or "")[:40],
                "missing": bool(o.get("missing")),
                # With a target sound (a question result, or an IPA take): whether the item counts
                # (False: practice), and the question's own pass/fail. Missing for the drills.
                **({"counts": bool(o["counts"])} if isinstance(o.get("counts"), bool) else {}),
                **({"passed": bool(o["passed"])} if isinstance(o.get("passed"), bool) else {}),
                # What was heard for the target sound: the target, its voiceless partner, or ""
                # (dropped). Missing when PhonicsAnalyser didn't say (older takes, practice items).
                **({"target_heard": str(o["target_heard"])[:8]} if isinstance(o.get("target_heard"), str) else {}),
                **({"model_heard": str(o["model_heard"])[:8]} if isinstance(o.get("model_heard"), str) and o["model_heard"] else {}),
                # The word's own target sound, when the take had two ("s,z").
                **({"target_sound": str(o["target_sound"])[:8]} if isinstance(o.get("target_sound"), str) and o["target_sound"] else {}),
            }
            for o in occurrences[:12]
            if isinstance(o, dict)
        ],
        **({"target_sound": str(result["target_sound"])[:8]} if result.get("target_sound") else {}),
    }


@api_view(["POST"])
def phonics_submit(request):
    """A student hands in their take of a sent exercise. Multipart: phonics_id, recorded_file (the
    WAV), result (optional: their Get Score reply from /api/phonics/attempt/, as JSON).

    Saves the recording to S3 (STUDENT_RECORDINGS_PREFIX), keeps it as the student's latest take
    (Redis, for the teacher's panel after a reload) and sends it to the teacher ("phonics_result":
    the ws-server sends it to the teacher only). Returns the take."""
    exercise = _load_exercise(request.data.get("phonics_id"))
    if exercise is None:
        return JsonResponse({"error": "That phonics exercise has ended (or was never sent)."}, status=404)
    recorded = request.FILES.get("recorded_file")
    if recorded is None or recorded.size == 0:
        return JsonResponse({"error": "The recording is required."}, status=400)
    if recorded.size > _MAX_RECORDING_BYTES:
        return JsonResponse({"error": "The recording is too long."}, status=400)

    user_name = request.user.username
    phonics_id = exercise["phonics_id"]
    attempt = settings.R_CONN.hincrby(_attempts_key(phonics_id), user_name, 1)
    settings.R_CONN.expire(_attempts_key(phonics_id), EXERCISE_TTL_SECONDS)
    safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", user_name) or "student"
    s3_key = f"{STUDENT_RECORDINGS_PREFIX}{phonics_id}/{safe_name}_attempt{attempt}.wav"
    try:
        _s3().put_object(
            Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=s3_key, Body=recorded.read(), ContentType="audio/wav"
        )
    except Exception as e:
        print("phonics: uploading the recording failed for", user_name, e)
        return JsonResponse({"error": "Saving your recording failed. Please try again."}, status=502)

    take = {
        "user_name": user_name,
        "phonics_id": phonics_id,
        "attempt": attempt,
        "submitted_at": timezone.now().isoformat(),
        "recording_s3_key": s3_key,
        "score": _score_summary(request.data.get("result")),
    }
    # The take with what was sent, next to the recording (<user>_attempt<n>.json), for the teacher to
    # judge after Redis has dropped it (teacher app: Students Phonics Recordings → Live). A failed
    # upload is only logged: the student's take still counts.
    try:
        record = {**take, "exercise": {k: exercise.get(k)
                                       for k in ("letters", "voices", "voice", "show_letters", "target_sound", "normalize")}}
        _s3().put_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=s3_key[:-len(".wav")] + ".json",
                         Body=json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8"),
                         ContentType="application/json")
    except Exception as e:
        print("phonics: keeping the take's result failed for", user_name, e)
    settings.R_CONN.hset(_results_key(phonics_id), user_name, json.dumps(take))
    settings.R_CONN.expire(_results_key(phonics_id), EXERCISE_TTL_SECONDS)
    settings.R_CONN.publish("notifications", json.dumps({
        "message_type": "phonics_result",  # ws-server sends this to the teacher only
        "user_name": user_name,
        "content": take,
    }))
    return JsonResponse(take)


@api_view(["GET"])
def phonics_results(request):
    """Teacher only. The latest sent exercise (or ?phonics_id=...; with ?voice=voiced_english or
    voiced_vietnamese, the latest sent with that voice) and each student's latest take:
    {exercise: {...} | null, results: [...]}. Lets the teacher's panel reload after a refresh."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    voice = (request.GET.get("voice") or "").strip().lower()
    if request.GET.get("phonics_id"):
        exercise = _load_exercise(request.GET.get("phonics_id"))
    elif voice in _SEND_VOICES:
        exercise = _load_exercise(settings.R_CONN.get(_latest_key(voice)))
        if exercise is None:
            # Sent before the per-voice keys: the overall latest, if it has this voice.
            exercise = _load_exercise(settings.R_CONN.get(LATEST_KEY))
            if exercise is not None and exercise.get("voice", "voiced_english") != voice:
                exercise = None
    else:
        exercise = _load_exercise(settings.R_CONN.get(LATEST_KEY))
    if exercise is None:
        return JsonResponse({"exercise": None, "results": []})
    raw = settings.R_CONN.hgetall(_results_key(exercise["phonics_id"]))
    results = sorted((json.loads(v) for v in raw.values()), key=lambda r: r["user_name"])
    return JsonResponse({"exercise": exercise, "results": results})


@api_view(["GET"])
def phonics_recording(request):
    """Teacher only: a student's latest handed-in WAV (?phonics_id=...&user_name=...), through
    Django so the teacher's panel can fetch it with its login and play it."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    phonics_id = request.GET.get("phonics_id") or ""
    raw = settings.R_CONN.hget(_results_key(phonics_id), request.GET.get("user_name") or "") if phonics_id else None
    take = json.loads(raw) if raw else None
    if not take or not take.get("recording_s3_key"):
        return JsonResponse({"error": "That recording isn't available."}, status=404)
    try:
        body = _s3().get_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=take["recording_s3_key"])["Body"].read()
    except Exception as e:
        print("phonics_recording: can't read", take["recording_s3_key"], e)
        return JsonResponse({"error": "The recording couldn't be read from S3."}, status=502)
    return HttpResponse(body, content_type="audio/wav")


# ---- A Phonics question (format 15) in a quiz ----
# Its content is the items ("z, z, is", "s-, s-, miss"), English voicing. Only the words are scored;
# letters are practice. scoring_options:
#   target_sound: the IPA consonant that decides, or two ("s,z": each word is checked for its own,
#     and every scored word must pass); DEFAULT_TARGET_SOUND when it's "" or missing (the teacher
#     app always sets one; PhonicsAnalyser can also score without, every word by its score);
#   listen_first: whether the student gets a Play button (missing = yes).
#   normalize: whether the student app raises the take to full volume before sending it (missing =
#     no), as a Live Phonics send's "normalize". The take kept in S3 is the one that was scored.
# PhonicsAnalyser decides pass or fail (its question_scorer.py); the points are all or nothing.

PHONICS_QUESTION_FORMAT = 15
DEFAULT_TARGET_SOUND = "z"
QUESTION_POINTS = 10


def question_target(content):
    """The question's content as PhonicsAnalyser takes it ("z, z, is"). Raises ValueError with a
    message for the teacher (commas and at most _SEND_MAX_ITEMS items: see parse_items)."""
    items = parse_items(content, "voiced_english")
    if all(_is_letter_or_digraph(item) for item, _ in items):
        raise ValueError("Add at least one word: single letters are practice, they aren't scored.")
    return ", ".join(f"{item}{VOICELESS_MARKER}" if voice == "voiceless" else item for item, voice in items)


def question_take_key(token):
    return f"phonics_question_take:{token}"


def _analyser(method, path, **kwargs):
    """(PhonicsAnalyser's JSON reply, None), or (None, the error response)."""
    url = f"{VOICE_ANALYZER_URL}{path}"
    try:
        res = requests.request(method, url, headers=_auth_headers(), timeout=PHONICS_TIMEOUT, **kwargs)
        if res.ok:
            return res.json(), None
    except requests.RequestException as exc:  # unreachable, or its reply isn't JSON
        print(f"phonics: {url} failed:", exc)
        return None, JsonResponse({"error": "Can't reach the phonics assessment server."}, status=502)
    detail = _extract_upstream_error(res, f"Phonics scoring failed ({res.status_code}).")
    return None, JsonResponse({"error": detail}, status=_upstream_error_status(res.status_code))


@api_view(["GET"])
def phonics_question_sounds(request):
    """Teacher only: ?content=z, z, is -> {target (tidied up), items: [{target, mode, phonemes}],
    sounds: [{ipa, hint, items}]}: the sounds the question's target can be chosen from. 400 with a
    message when the content can't be a Phonics question."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    try:
        target = question_target(request.query_params.get("content"))
    except ValueError as e:
        return JsonResponse({"error": str(e)}, status=400)
    body, error = _analyser("GET", "/api/v1/phonics/question-sounds", params={"target": target})
    return error or JsonResponse(body)


# Every checked take of a Phonics question is kept for the teacher to listen to and judge: the
# recording (.wav) and the scoring (.json, same name) under <question id>/ here (dev/... locally).
STUDENT_PHONICS_QUESTION_RECORDINGS_PREFIX = f"{settings.SHADOWING_S3_ROOT}audios/student_phonics_question_recordings/"


def keep_question_take(prefix, user, question, recorded_bytes, take, **fields):
    """Uploads a checked take of a quiz question for the teacher to review: <prefix><question id>/
    <YYYYMMDD-HHMMSS>-<username>-<passed|failed>-<id>.wav and .json. The JSON has the student, the
    question, the points (without the one-time token) and `fields` (what the scorer said). Used for
    Phonics questions (here) and Shadowing / Speaking questions (shadowing_views). A failed upload
    is logged and doesn't stop the student getting their result. Returns the .wav key, or ""."""
    now = timezone.now()
    safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", user.username) or "student"
    base = (f"{prefix}{question.id}/{now:%Y%m%d-%H%M%S}-{safe_name}-"
            f"{'passed' if take['passed'] else 'failed'}-{uuid.uuid4().hex[:6]}")
    record = {
        "saved_at": now.isoformat(),
        "recording": f"{base}.wav",
        "student": {"id": user.id, "username": user.username},
        "question_id": question.id,
        "format": question.format,
        "content": question.content,
        "scoring_options": question.scoring_options or {},
        "points": take["points"],
        "max_points": take["max_points"],
        "passed": take["passed"],
        **fields,
    }
    try:
        s3 = _s3()
        s3.put_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=f"{base}.wav",
                      Body=recorded_bytes, ContentType="audio/wav")
        s3.put_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=f"{base}.json",
                      Body=json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8"),
                      ContentType="application/json")
    except Exception as e:
        print("keeping the question take failed for", user.username, e)
        return ""
    return f"{base}.wav"


@api_view(["POST"])
def phonics_assess_question(request):
    """A student's take of a Phonics question in a quiz. Multipart: question_id, recorded_file (16 kHz
    mono WAV, not normalised). PhonicsAnalyser scores it; the result is kept for the quiz's submit
    under a one-time token, and the take (recording and result) is kept in S3 for the teacher, see
    _keep_question_take. Returns PhonicsAnalyser's reply plus "question_take": {token (send it as
    the answer), points, max_points, passed}."""
    from .models import Question
    from .shadowing_views import QUESTION_TAKE_TTL_SECONDS

    question = Question.objects.filter(id=request.data.get("question_id"), format=PHONICS_QUESTION_FORMAT).first()
    if question is None:
        return JsonResponse({"error": "This question no longer exists."}, status=404)
    recorded = request.FILES.get("recorded_file")
    if recorded is None or recorded.size == 0:
        return JsonResponse({"error": "No recording was sent."}, status=400)
    if recorded.size > _MAX_RECORDING_BYTES:
        return JsonResponse({"error": "The recording is too long."}, status=400)
    try:
        form = {"target": question_target(question.content)}
    except ValueError as e:
        return JsonResponse({"error": f"This question can't be scored: {e}"}, status=400)
    form["target_sound"] = (
        str((question.scoring_options or {}).get("target_sound") or "").strip() or DEFAULT_TARGET_SOUND
    )
    recorded_bytes = recorded.read()
    result, error = _analyser("POST", "/api/v1/phonics/score-question", data=form,
                              files={"audio": ("recording.wav", recorded_bytes, "audio/wav")})
    if error:
        return error

    passed = bool(result.get("passed"))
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
    keep_question_take(STUDENT_PHONICS_QUESTION_RECORDINGS_PREFIX, request.user, question, recorded_bytes, take,
                       target_sound=form["target_sound"], result=result)
    return JsonResponse({**result, "question_take": take})


# The teacher's review of the kept takes (teacher app, Utils → Quiz Question Recordings → Phonics Questions Recordings). A take is
# <base>.wav + <base>.json (see _keep_question_take); the teacher's verdict is a third file,
# <base>.judgement.json, so the take's own files are never rewritten. An S3 lifecycle rule may
# clear the folder after 30 days: a judgement left without its take isn't listed.
TAKES_LIST_LIMIT = 300  # newest takes listed
TAKES_EXPIRY_DAYS = 30  # the S3 lifecycle rule on the folder (set in the AWS console)
_JUDGEMENT_SUFFIX = ".judgement.json"
_COMMENT_MAX = 2000


def _presigner():
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
        region_name=settings.AWS_S3_REGION_NAME,
        config=Config(signature_version="s3v4"),
    )


def _read_json(s3, key):
    """(the file's JSON or None, the date S3 will delete it or None). S3 gives that date
    (x-amz-expiration) only when a lifecycle rule covers the file."""
    try:
        res = s3.get_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=key)
        return json.loads(res["Body"].read()), _s3_expiry(res.get("Expiration"))
    except Exception as e:
        print("phonics: can't read", key, e)
        return None, None


def _s3_expiry(header):
    """The expiry-date of S3's Expiration header ('expiry-date="Fri, 23 Dec 2026 00:00:00 GMT",
    rule-id="..."'), or None."""
    from email.utils import parsedate_to_datetime

    match = re.search(r'expiry-date="([^"]+)"', header or "")
    try:
        return parsedate_to_datetime(match.group(1)) if match else None
    except (TypeError, ValueError):
        return None


def _expected_expiry(saved_at):
    """When the TAKES_EXPIRY_DAYS rule deletes a file saved at `saved_at`: S3 adds the days and
    rounds up to the next midnight UTC."""
    from datetime import datetime, time, timedelta, timezone as dt_timezone

    later = saved_at.astimezone(dt_timezone.utc) + timedelta(days=TAKES_EXPIRY_DAYS)
    return datetime.combine(later.date() + timedelta(days=1), time(0), tzinfo=dt_timezone.utc)


def _expiry(s3_date, saved_at):
    """{at (ISO), from_s3}: S3's own date, or else the one the rule would give (from_s3 false: the
    rule isn't on yet, or doesn't cover the file)."""
    if s3_date is not None:
        return {"at": s3_date.isoformat(), "from_s3": True}
    return {"at": _expected_expiry(saved_at).isoformat() if saved_at else None, "from_s3": False}


@api_view(["GET"])
def phonics_question_takes(request):
    """Teachers only. The kept takes of Phonics questions: see list_question_takes."""
    return list_question_takes(request, STUDENT_PHONICS_QUESTION_RECORDINGS_PREFIX)


def list_question_takes(request, prefix):
    """Teachers only. The kept takes under `prefix` (see keep_question_take), newest first (at most
    TAKES_LIST_LIMIT): ?question_id= for one question. Returns {prefix, limit, takes: [{key (the
    take's name without .wav/.json), audio_url (an hour), record (its .json), judgement (or null),
    expires: {take, judgement (null without one)}: each {at, from_s3}, see _expiry}], expiry_days,
    questions: [{id, content}] (every question with takes in the folder)}."""
    from concurrent.futures import ThreadPoolExecutor

    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    question_id = str(request.query_params.get("question_id") or "").strip()
    if question_id and not question_id.isdigit():
        return JsonResponse({"error": "question_id must be a number."}, status=400)
    s3 = _s3()
    saved = {}  # key -> when it was saved (S3's LastModified)
    try:
        paginator = s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=settings.AWS_STORAGE_BUCKET_NAME,
                                       Prefix=prefix):
            saved.update((o["Key"], o.get("LastModified")) for o in page.get("Contents", []))
    except Exception as e:
        print("listing the question takes failed:", e)
        return JsonResponse({"error": "The takes couldn't be listed."}, status=502)
    keys = set(saved)

    def question_of(key):
        return key[len(prefix):].split("/", 1)[0]

    bases = [k[:-len(".json")] for k in keys
             if k.endswith(".json") and not k.endswith(_JUDGEMENT_SUFFIX) and f"{k[:-len('.json')]}.wav" in keys]
    questions = sorted({question_of(b) for b in bases if question_of(b).isdigit()}, key=int)
    if question_id:
        bases = [b for b in bases if question_of(b) == question_id]
    # Newest first: the file name starts with the time.
    bases.sort(key=lambda b: b.rsplit("/", 1)[-1], reverse=True)
    bases = bases[:TAKES_LIST_LIMIT]

    def load(base):
        judgement_key = base + _JUDGEMENT_SUFFIX
        record, record_expiry = _read_json(s3, f"{base}.json")
        judgement, judgement_expiry = (
            _read_json(s3, judgement_key) if judgement_key in keys else (None, None))
        return {
            "key": base,
            "record": record,
            "judgement": judgement,
            # The .wav is saved with the .json, so it goes at the same time.
            "expires": {
                "take": _expiry(record_expiry, saved.get(f"{base}.json")),
                "judgement": _expiry(judgement_expiry, saved.get(judgement_key)) if judgement else None,
            },
        }

    with ThreadPoolExecutor(max_workers=16) as pool:
        takes = [t for t in pool.map(load, bases) if t["record"] is not None]
    presigner = _presigner()
    for t in takes:
        t["audio_url"] = presigner.generate_presigned_url(
            "get_object", Params={"Bucket": settings.AWS_STORAGE_BUCKET_NAME, "Key": f"{t['key']}.wav"},
            ExpiresIn=3600)

    from .models import Question
    contents = dict(Question.objects.filter(id__in=[int(q) for q in questions]).values_list("id", "content"))
    return JsonResponse({
        "prefix": prefix,
        "limit": TAKES_LIST_LIMIT,
        "expiry_days": TAKES_EXPIRY_DAYS,
        "takes": takes,
        "questions": [{"id": int(q), "content": contents.get(int(q))} for q in questions],
    })


@api_view(["POST"])
def phonics_judge_take(request):
    """Teachers only. Saves the teacher's verdict on a kept take, replacing an earlier one. JSON:
    {key (as phonics_question_takes gives it), words: [{index, said_correctly (true / false / null),
    heard (what the teacher heard, optional)}], comment}. Returns the saved judgement."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    clean, error = _word_verdicts(request.data.get("words"), _SEND_MAX_ITEMS)
    return error or save_judgement(request, STUDENT_PHONICS_QUESTION_RECORDINGS_PREFIX, {"words": clean})


def _word_verdicts(words, most):
    """(the per-item verdicts, cleaned, None), or (None, the error response): [{index, said_correctly
    (true / false / null), heard (what the teacher heard)}], at most `most`."""
    if not isinstance(words, list) or len(words) > most:
        return None, JsonResponse({"error": "words must be a list of at most %d." % most}, status=400)
    clean = []
    for w in words:
        if not isinstance(w, dict) or not isinstance(w.get("index"), int):
            return None, JsonResponse({"error": "Each word needs an index."}, status=400)
        verdict = w.get("said_correctly")
        if verdict not in (True, False, None):
            return None, JsonResponse({"error": "said_correctly must be true, false or null."}, status=400)
        clean.append({"index": w["index"], "said_correctly": verdict, "heard": str(w.get("heard") or "")[:100]})
    return clean, None


# Live takes (Send To Students): the teacher's review. A take is <user>_attempt<n>.wav under the
# exercise's folder, with its result in <user>_attempt<n>.json since 2026-12-16 (older takes have
# the recording only) and the teacher's verdict in .judgement.json.
LIVE_TAKES_LIST_LIMIT = 300
_LIVE_TAKE = re.compile(r"^(?P<exercise_id>[^/]+)/(?P<user>.+)_attempt(?P<attempt>\d+)\.wav$")


@api_view(["GET"])
def phonics_live_takes(request):
    """Teachers only. The students' live Phonics takes: see list_live_takes. ?voice=voiced_vietnamese:
    only the takes of exercises sent from the Vietnamese Phonics subtab; voiced_english: all the others
    (older takes, whose result wasn't kept, count as English: Vietnamese sends came later)."""
    voice = (request.GET.get("voice") or "").strip().lower()
    if voice not in _SEND_VOICES:
        return list_live_takes(request, STUDENT_RECORDINGS_PREFIX)

    def keep(take):
        sent = ((take["record"] or {}).get("exercise") or {}).get("voice") or "voiced_english"
        return (sent == "voiced_vietnamese") == (voice == "voiced_vietnamese")

    return list_live_takes(request, STUDENT_RECORDINGS_PREFIX, keep)


def list_live_takes(request, prefix, keep=None):
    """Teachers only. The students' live takes under `prefix` (<exercise id>/<user>_attempt<n>.wav, as
    live Phonics and live IPA keep them), newest first (at most LIVE_TAKES_LIST_LIMIT).
    Returns {prefix, limit, expiry_days, takes: [{key (without .wav), exercise_id, user_name, attempt,
    saved_at, audio_url (an hour), record (the .json: the take and what was sent; null on older
    takes), judgement | null, expires: {take, judgement | null}: each {at, from_s3}}]}. `keep`: an
    optional test on each take (after the limit), e.g. by the exercise's voice."""
    from concurrent.futures import ThreadPoolExecutor

    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    s3 = _s3()
    objects = {}
    try:
        for page in s3.get_paginator("list_objects_v2").paginate(
                Bucket=settings.AWS_STORAGE_BUCKET_NAME, Prefix=prefix):
            objects.update((o["Key"], o) for o in page.get("Contents", []))
    except Exception as e:
        print("listing the live takes failed:", prefix, e)
        return JsonResponse({"error": "The takes couldn't be listed."}, status=502)
    wavs = sorted((o for k, o in objects.items() if _LIVE_TAKE.match(k[len(prefix):])),
                  key=lambda o: o["LastModified"], reverse=True)[:LIVE_TAKES_LIST_LIMIT]
    # Whether the expiry rule is on: S3 puts the deletion date on a file a rule covers.
    rule_on = False
    if wavs:
        try:
            rule_on = _s3_expiry(s3.head_object(
                Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=wavs[0]["Key"]).get("Expiration")) is not None
        except Exception as e:
            print("phonics: can't check the expiry rule:", e)

    def expiry_of(key):
        obj = objects.get(key)
        return {**_expiry(None, obj["LastModified"]), "from_s3": rule_on} if obj else None

    def load(obj):
        base = obj["Key"][:-len(".wav")]
        m = _LIVE_TAKE.match(obj["Key"][len(prefix):])
        record = _read_json(s3, f"{base}.json")[0] if f"{base}.json" in objects else None
        judgement_key = base + _JUDGEMENT_SUFFIX
        judgement = _read_json(s3, judgement_key)[0] if judgement_key in objects else None
        return {
            "key": base,
            "exercise_id": m["exercise_id"],
            "user_name": (record or {}).get("user_name") or m["user"],
            "attempt": int(m["attempt"]),
            "saved_at": obj["LastModified"].isoformat(),
            "record": record,
            "judgement": judgement,
            "expires": {"take": expiry_of(obj["Key"]), "judgement": expiry_of(judgement_key) if judgement else None},
        }

    with ThreadPoolExecutor(max_workers=16) as pool:
        takes = list(pool.map(load, wavs))
    if keep:
        takes = [t for t in takes if keep(t)]
    presigner = _presigner()
    for t in takes:
        t["audio_url"] = presigner.generate_presigned_url(
            "get_object", Params={"Bucket": settings.AWS_STORAGE_BUCKET_NAME, "Key": f"{t['key']}.wav"},
            ExpiresIn=3600)
    return JsonResponse({"prefix": prefix, "limit": LIVE_TAKES_LIST_LIMIT,
                         "expiry_days": TAKES_EXPIRY_DAYS, "takes": takes})


@api_view(["POST"])
def phonics_judge_live_take(request):
    """Teachers only. The teacher's verdict on a live take, sound by sound: JSON {key, words: [{index
    (1-based, as the take's sounds), said_correctly, heard}], comment}. Only takes whose result was
    kept (a .json) can be judged. Returns the saved verdict."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    clean, error = _word_verdicts(request.data.get("words"), 12)
    return error or save_judgement(request, STUDENT_RECORDINGS_PREFIX, {"words": clean})


DELETE_TAKES_MAX = 500  # takes deleted in one request


def delete_takes(request, prefix):
    """Teachers only. JSON {keys: [take key, ...]} (a take's path under `prefix` without extension, as the
    lists give it): deletes each take's files: the recording (.wav) first, so that if S3 refuses it
    nothing else of the take goes and it's listed in failed; then its result (.json) and the teacher's
    verdict (.judgement.json), whose failures are only logged (S3's 30-day rule clears them). A take
    already gone counts as deleted (S3 ignores a missing key). Returns {deleted: [keys], failed: [keys]}."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    keys = request.data.get("keys")
    if (not isinstance(keys, list) or not keys or len(keys) > DELETE_TAKES_MAX
            or not all(isinstance(k, str) and k.startswith(prefix) and len(k) > len(prefix) and ".." not in k
                       and not k.endswith((".wav", ".json")) for k in keys)):
        return JsonResponse({"error": f"keys must be a list of 1 to {DELETE_TAKES_MAX} takes."}, status=400)
    s3, bucket = _s3(), settings.AWS_STORAGE_BUCKET_NAME
    deleted, failed = [], []
    for key in dict.fromkeys(keys):  # each once
        try:
            s3.delete_object(Bucket=bucket, Key=f"{key}.wav")
        except Exception as e:
            print("delete_takes: can't delete", key, e)
            failed.append(key)
            continue
        for extra in (f"{key}.json", key + _JUDGEMENT_SUFFIX):
            try:
                s3.delete_object(Bucket=bucket, Key=extra)
            except Exception as e:
                print("delete_takes: can't delete", extra, e)
        deleted.append(key)
    return JsonResponse({"deleted": deleted, "failed": failed})


@api_view(["POST"])
def phonics_delete_question_takes(request):
    """Teachers only: deletes kept takes of Phonics questions (see delete_takes)."""
    return delete_takes(request, STUDENT_PHONICS_QUESTION_RECORDINGS_PREFIX)


@api_view(["POST"])
def phonics_delete_live_takes(request):
    """Teachers only: deletes live Phonics takes (see delete_takes)."""
    return delete_takes(request, STUDENT_RECORDINGS_PREFIX)


def save_judgement(request, prefix, verdict):
    """Saves the teacher's verdict (`verdict`: its checks, already validated) on the kept take
    request.data["key"] under `prefix`, as <key>.judgement.json with who, when and the comment,
    replacing an earlier one. Returns the saved judgement, or the error response."""
    key = str(request.data.get("key") or "")
    if not key.startswith(prefix) or ".." in key or key.endswith(".json"):
        return JsonResponse({"error": "Unknown take."}, status=400)
    s3 = _s3()
    try:
        s3.head_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=f"{key}.json")
    except Exception:
        return JsonResponse({"error": "This take no longer exists (takes are cleared after 30 days)."}, status=404)
    judgement = {
        "judged_at": timezone.now().isoformat(),
        "judged_by": request.user.username,
        **verdict,
        "comment": str(request.data.get("comment") or "")[:_COMMENT_MAX],
    }
    try:
        s3.put_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=key + _JUDGEMENT_SUFFIX,
                      Body=json.dumps(judgement, ensure_ascii=False, indent=2).encode("utf-8"),
                      ContentType="application/json")
    except Exception as e:
        print("saving the judgement failed:", e)
        return JsonResponse({"error": "The judgement couldn't be saved."}, status=502)
    return JsonResponse(judgement)
