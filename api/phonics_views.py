"""PhonicsAnalyser Django proxy endpoints.

Forwards authenticated student/teacher phonics drills server-to-server to
VoiceAnalyzer's isolated `/api/v1/phonics/*` pipeline (reusing the same
VOICE_ANALYZER_URL and VOICE_ANALYZER_API_KEY env vars as shadowing_views.py,
so X-API-Key is never exposed to browsers).

Endpoints:
  POST /api/phonics/attempt/    Unified scoring endpoint dispatching by `drill_type`:
                                  - "single"           -> /api/v1/phonics/score
                                  - "repeat"           -> /api/v1/phonics/score-repeat
                                  - "voiceless"        -> /api/v1/phonics/score-voiceless
                                  - "voiceless_repeat" -> /api/v1/phonics/score-voiceless-repeat
  GET  /api/phonics/pronounce/  Reference pronunciation audio (cached in memory per target/mode)
  GET  /api/phonics/phonemes/   Target IPA + plain-English hints preview
  GET  /api/phonics/health/     Phonics pipeline health/readiness check
"""

from collections import OrderedDict
import os
import re
import threading

import requests
from django.http import HttpResponse, JsonResponse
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
    "voiceless": "/api/v1/phonics/score-voiceless",
    "voiceless_repeat": "/api/v1/phonics/score-voiceless-repeat",
}
_VALID_SINGLE_MODES = {"auto", "letter", "word", "letter_name"}
_VALID_PRONOUNCE_MODES = _VALID_SINGLE_MODES | {"voiceless"}

# Bounded in-memory LRU cache for reference clips (a-z + 9 voiceless sounds + common words)
# so repeated student playbacks don't keep hitting the Mac over Cloudflare Tunnel.
_PRONOUNCE_CACHE_MAX = 128
_PRONOUNCE_CACHE: OrderedDict[tuple[str, str], tuple[bytes, str, str]] = OrderedDict()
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
    elif drill_type in ("repeat", "voiceless_repeat"):
        raw_count = request.data.get("expected_count")
        if raw_count is not None and str(raw_count).strip() != "":
            try:
                count_int = int(raw_count)
                if count_int <= 0:
                    raise ValueError("must be positive")
            except (TypeError, ValueError):
                return JsonResponse({"error": "expected_count must be a positive integer."}, status=400)
            form_data["expected_count"] = str(count_int)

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
        result.setdefault("drill_type", drill_type)
    return JsonResponse(result)


@api_view(["GET"])
def phonics_pronounce(request):
    """Stream reference pronunciation audio from VoiceAnalyzer, with in-memory LRU caching."""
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

    if not refresh:
        with _PRONOUNCE_CACHE_LOCK:
            cached = _PRONOUNCE_CACHE.get(cache_key)
            if cached is not None:
                _PRONOUNCE_CACHE.move_to_end(cache_key)
                data, content_type, source = cached
                resp = HttpResponse(data, content_type=content_type)
                resp["X-Audio-Source"] = source
                resp["Cache-Control"] = "private, max-age=3600"
                return resp

    url = f"{VOICE_ANALYZER_URL}/api/v1/phonics/pronounce"
    try:
        res = requests.get(
            url,
            params={"target": target, "mode": mode},
            headers=_auth_headers(),
            timeout=PHONICS_TIMEOUT,
        )
    except requests.RequestException as exc:
        print(f"phonics: can't reach VoiceAnalyzer at {url}:", exc)
        return JsonResponse({"error": "Can't reach the phonics assessment server."}, status=502)

    if not res.ok:
        detail = _extract_upstream_error(res, f"Pronunciation audio failed ({res.status_code}).")
        return JsonResponse({"error": detail}, status=_upstream_error_status(res.status_code))

    data = res.content
    content_type = res.headers.get("Content-Type", "audio/wav")
    source = res.headers.get("X-Audio-Source", "server")

    with _PRONOUNCE_CACHE_LOCK:
        _PRONOUNCE_CACHE[cache_key] = (data, content_type, source)
        _PRONOUNCE_CACHE.move_to_end(cache_key)
        while len(_PRONOUNCE_CACHE) > _PRONOUNCE_CACHE_MAX:
            _PRONOUNCE_CACHE.popitem(last=False)

    resp = HttpResponse(data, content_type=content_type)
    resp["X-Audio-Source"] = source
    resp["Cache-Control"] = "private, max-age=3600"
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
