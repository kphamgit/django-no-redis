"""Isolated IPA Training Django endpoints.

Completely separate from `api/phonics_views.py` (separate URL prefix `/api/ipa/*`,
separate Redis keys `ipa:*`, separate S3 prefix `student_ipa_recordings/`, and separate
WebSocket message types `ipa_prompt` / `ipa_result`).

Validates teacher-sent IPA strings dynamically against VoiceAnalyzer's
`/api/v1/phonics/ipa/preview`, so adding new custom shorthands in PhonicsAnalyser's
`assets/ipa/aliases.json` works immediately without changing or redeploying Django.
"""

from collections import OrderedDict
import json
import threading
import unicodedata
import uuid

import requests
from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from rest_framework.decorators import api_view

from .phonics_views import (
    EXERCISE_TTL_SECONDS,
    PHONICS_CONNECT_TIMEOUT,
    PHONICS_TIMEOUT,
    VOICE_ANALYZER_API_KEY,
    VOICE_ANALYZER_URL,
    _MAX_RECORDING_BYTES,
    _auth_headers,
    _extract_upstream_error,
    _s3,
    _score_summary,
    _upstream_error_status,
    _youtube_video_id,
)

IPA_LATEST_KEY = "ipa:latest"
STUDENT_IPA_RECORDINGS_PREFIX = f"{settings.SHADOWING_S3_ROOT}audios/student_ipa_recordings/"

_IPA_PRONOUNCE_CACHE_MAX = 128
_IPA_PRONOUNCE_CACHE: OrderedDict[str, tuple[bytes, str, str, str]] = OrderedDict()
_IPA_PRONOUNCE_CACHE_LOCK = threading.Lock()


def _ipa_exercise_key(ipa_id: str) -> str:
    return f"ipa:exercise:{ipa_id}"


def _ipa_results_key(ipa_id: str) -> str:
    return f"ipa:results:{ipa_id}"


def _ipa_attempts_key(ipa_id: str) -> str:
    return f"ipa:attempts:{ipa_id}"


def _load_ipa_exercise(ipa_id: str | None):
    raw = settings.R_CONN.get(_ipa_exercise_key(ipa_id)) if ipa_id else None
    return json.loads(raw) if raw else None


@api_view(["GET"])
def ipa_config(request):
    """Teacher only. Fetch hot-reloaded IPA aliases, slug map, and available clips."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    url = f"{VOICE_ANALYZER_URL}/api/v1/phonics/ipa/config"
    try:
        res = requests.get(url, headers=_auth_headers(), timeout=(PHONICS_CONNECT_TIMEOUT, 10))
    except requests.RequestException as exc:
        print(f"ipa: can't reach VoiceAnalyzer at {url}:", exc)
        return JsonResponse({"error": "Can't reach the phonics assessment server."}, status=502)
    if not res.ok:
        detail = _extract_upstream_error(res, f"IPA config lookup failed ({res.status_code}).")
        return JsonResponse({"error": detail}, status=_upstream_error_status(res.status_code))
    try:
        resp = JsonResponse(res.json())
    except ValueError:
        return JsonResponse({"error": "Invalid JSON from phonics assessment server."}, status=502)
    resp["Cache-Control"] = "no-store"
    return resp


@api_view(["GET"])
def ipa_preview(request):
    """Preview how an IPA string tokenizes using the active `assets/ipa/aliases.json`."""
    target = unicodedata.normalize("NFC", (request.query_params.get("target") or "").strip())
    if not target:
        return JsonResponse({"error": "target query parameter is required."}, status=400)
    url = f"{VOICE_ANALYZER_URL}/api/v1/phonics/ipa/preview"
    try:
        res = requests.get(
            url,
            params={"target": target},
            headers=_auth_headers(),
            timeout=(PHONICS_CONNECT_TIMEOUT, 10),
        )
    except requests.RequestException as exc:
        print(f"ipa: can't reach VoiceAnalyzer at {url}:", exc)
        return JsonResponse({"error": "Can't reach the phonics assessment server."}, status=502)
    if not res.ok:
        detail = _extract_upstream_error(res, f"IPA preview failed ({res.status_code}).")
        return JsonResponse({"error": detail}, status=_upstream_error_status(res.status_code))
    try:
        return JsonResponse(res.json())
    except ValueError:
        return JsonResponse({"error": "Invalid JSON from phonics assessment server."}, status=502)


@api_view(["GET"])
def ipa_pronounce(request):
    """Stream reference IPA audio from VoiceAnalyzer with ETag revalidation."""
    target = unicodedata.normalize("NFC", (request.query_params.get("target") or "").strip())
    if not target:
        return JsonResponse({"error": "target query parameter is required."}, status=400)
    refresh = (request.query_params.get("refresh") or "").strip().lower() in ("1", "true", "yes")
    cache_key = target.lower()

    cached = None
    if not refresh:
        with _IPA_PRONOUNCE_CACHE_LOCK:
            cached = _IPA_PRONOUNCE_CACHE.get(cache_key)

    headers = _auth_headers()
    if cached is not None and cached[3]:
        headers["If-None-Match"] = cached[3]

    url = f"{VOICE_ANALYZER_URL}/api/v1/phonics/ipa/pronounce"
    try:
        res = requests.get(
            url,
            params={"target": target},
            headers=headers,
            timeout=PHONICS_TIMEOUT,
        )
    except requests.RequestException as exc:
        print(f"ipa: can't reach VoiceAnalyzer at {url}:", exc)
        return JsonResponse({"error": "Can't reach the phonics assessment server."}, status=502)

    if res.status_code == 304 and cached is not None:
        data, content_type, source, etag = cached
        with _IPA_PRONOUNCE_CACHE_LOCK:
            _IPA_PRONOUNCE_CACHE.move_to_end(cache_key)
    else:
        if not res.ok:
            detail = _extract_upstream_error(res, f"IPA pronunciation audio failed ({res.status_code}).")
            return JsonResponse({"error": detail}, status=_upstream_error_status(res.status_code))

        data = res.content
        content_type = res.headers.get("Content-Type", "audio/wav")
        source = res.headers.get("X-Audio-Source", "server")
        etag = res.headers.get("ETag", "")

        if etag:
            with _IPA_PRONOUNCE_CACHE_LOCK:
                _IPA_PRONOUNCE_CACHE[cache_key] = (data, content_type, source, etag)
                _IPA_PRONOUNCE_CACHE.move_to_end(cache_key)
                while len(_IPA_PRONOUNCE_CACHE) > _IPA_PRONOUNCE_CACHE_MAX:
                    _IPA_PRONOUNCE_CACHE.popitem(last=False)

    resp = HttpResponse(data, content_type=content_type)
    resp["X-Audio-Source"] = source
    if etag:
        resp["ETag"] = etag
    resp["Cache-Control"] = "no-store"
    return resp


@api_view(["POST"])
def ipa_attempt(request):
    """Score a student or teacher IPA recording via VoiceAnalyzer's `/api/v1/phonics/ipa/score`."""
    target = unicodedata.normalize("NFC", (request.data.get("target") or "").strip())
    if not target:
        return JsonResponse({"error": "target is required."}, status=400)

    audio_file = request.FILES.get("audio")
    if audio_file is None:
        return JsonResponse({"error": "audio file is required."}, status=400)
    audio_bytes = audio_file.read()
    if not audio_bytes:
        return JsonResponse({"error": "Uploaded audio file is empty."}, status=400)

    form_data: dict[str, str] = {"target": target}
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

    url = f"{VOICE_ANALYZER_URL}/api/v1/phonics/ipa/score"
    try:
        res = requests.post(
            url,
            data=form_data,
            files={"audio": (filename, audio_bytes, content_type)},
            headers=_auth_headers(),
            timeout=PHONICS_TIMEOUT,
        )
    except requests.RequestException as exc:
        print(f"ipa: can't reach VoiceAnalyzer at {url}:", exc)
        return JsonResponse({"error": "Can't reach the phonics assessment server."}, status=502)

    if not res.ok:
        detail = _extract_upstream_error(res, f"IPA scoring failed ({res.status_code}).")
        return JsonResponse({"error": detail}, status=_upstream_error_status(res.status_code))

    try:
        result = res.json()
    except ValueError:
        return JsonResponse({"error": "Invalid JSON from phonics assessment server."}, status=502)
    return JsonResponse(result)


@api_view(["POST"])
def ipa_send(request):
    """Teacher only. Validate and broadcast an IPA Training prompt (`ipa_prompt`) to students."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    raw_target = unicodedata.normalize("NFC", str(request.data.get("target") or "").strip())
    if not raw_target:
        return JsonResponse({"error": "Enter at least one IPA sound or word."}, status=400)

    # Validate dynamically through PhonicsAnalyser so newly added `aliases.json` twists
    # are supported immediately with zero Django changes.
    preview_url = f"{VOICE_ANALYZER_URL}/api/v1/phonics/ipa/preview"
    try:
        prev_res = requests.get(
            preview_url,
            params={"target": raw_target},
            headers=_auth_headers(),
            timeout=(PHONICS_CONNECT_TIMEOUT, 10),
        )
    except requests.RequestException as exc:
        print(f"ipa: can't reach VoiceAnalyzer at {preview_url}:", exc)
        return JsonResponse({"error": "Can't reach the phonics assessment server."}, status=502)

    if not prev_res.ok:
        detail = _extract_upstream_error(prev_res, f"Invalid IPA target ({prev_res.status_code}).")
        return JsonResponse({"error": detail}, status=_upstream_error_status(prev_res.status_code))

    try:
        preview_data = prev_res.json()
        parsed_items = preview_data.get("items") or []
    except ValueError:
        return JsonResponse({"error": "Invalid JSON from phonics assessment server."}, status=502)

    if not parsed_items:
        return JsonResponse({"error": "Enter at least one IPA sound or word."}, status=400)

    items = [str(it.get("display_text") or "").strip() for it in parsed_items if it.get("display_text")]
    canonical_items = [str(it.get("canonical_ipa") or "") for it in parsed_items]

    show_ipa = str(request.data.get("show_ipa") or "true").strip().lower() in ("1", "true", "yes", "on")
    video_url = str(request.data.get("video_url") or "").strip()
    video_id = None
    if video_url:
        video_id = _youtube_video_id(video_url)
        if not video_id:
            return JsonResponse(
                {"error": "The video link must be a YouTube video, e.g. https://youtu.be/… or https://www.youtube.com/watch?v=…"},
                status=400,
            )

    ipa_id = uuid.uuid4().hex[:12]
    content = {
        "ipa_id": ipa_id,
        "target": ", ".join(items),
        "items": items,
        "canonical_items": canonical_items,
        "show_ipa": show_ipa,
        "video_id": video_id,
    }
    exercise = {**content, "sent_at": timezone.now().isoformat()}
    settings.R_CONN.set(_ipa_exercise_key(ipa_id), json.dumps(exercise), ex=EXERCISE_TTL_SECONDS)
    settings.R_CONN.set(IPA_LATEST_KEY, ipa_id, ex=EXERCISE_TTL_SECONDS)
    settings.R_CONN.publish(
        "notifications",
        json.dumps({
            "message_type": "ipa_prompt",
            "user_name": request.user.username,
            "content": content,
        }),
    )
    return JsonResponse(content)


@api_view(["POST"])
def ipa_submit(request):
    """Student hands in a recorded IPA take: saved to S3 and broadcast to the teacher."""
    ipa_id = str(request.data.get("ipa_id") or "").strip()
    if not _load_ipa_exercise(ipa_id):
        return JsonResponse({"error": "This IPA exercise is no longer active."}, status=404)

    recorded = request.FILES.get("recorded_file")
    if recorded is None:
        return JsonResponse({"error": "recorded_file is required."}, status=400)
    wav_bytes = recorded.read()
    if not wav_bytes or len(wav_bytes) > _MAX_RECORDING_BYTES:
        return JsonResponse({"error": "Recording is empty or too large."}, status=400)

    user_name = request.user.username
    attempt = int(settings.R_CONN.hincrby(_ipa_attempts_key(ipa_id), user_name, 1))
    settings.R_CONN.expire(_ipa_attempts_key(ipa_id), EXERCISE_TTL_SECONDS)

    s3_key = f"{STUDENT_IPA_RECORDINGS_PREFIX}{ipa_id}/{user_name}_attempt{attempt}.wav"
    _s3().put_object(
        Bucket=settings.AWS_STORAGE_BUCKET_NAME,
        Key=s3_key,
        Body=wav_bytes,
        ContentType="audio/wav",
    )

    take = {
        "user_name": user_name,
        "ipa_id": ipa_id,
        "attempt": attempt,
        "submitted_at": timezone.now().isoformat(),
        "recording_s3_key": s3_key,
        "score": _score_summary(request.data.get("result")),
    }
    settings.R_CONN.hset(_ipa_results_key(ipa_id), user_name, json.dumps(take))
    settings.R_CONN.expire(_ipa_results_key(ipa_id), EXERCISE_TTL_SECONDS)
    settings.R_CONN.publish(
        "notifications",
        json.dumps({
            "message_type": "ipa_result",
            "user_name": user_name,
            "content": take,
        }),
    )
    return JsonResponse(take)


@api_view(["GET"])
def ipa_results(request):
    """Teacher only. Latest sent IPA exercise (or `ipa_id`) and each student's latest take."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    ipa_id = (request.query_params.get("ipa_id") or "").strip()
    if not ipa_id:
        latest = settings.R_CONN.get(IPA_LATEST_KEY)
        ipa_id = latest.decode() if isinstance(latest, bytes) else (latest or "")
    exercise = _load_ipa_exercise(ipa_id)
    if not exercise:
        return JsonResponse({"exercise": None, "results": []})
    raw_map = settings.R_CONN.hgetall(_ipa_results_key(ipa_id)) or {}
    results = [json.loads(v) for v in raw_map.values()]
    return JsonResponse({"exercise": exercise, "results": results})


@api_view(["GET"])
def ipa_recording(request):
    """Teacher only. Stream a student's handed-in IPA recording from S3."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    ipa_id = (request.query_params.get("ipa_id") or "").strip()
    user_name = (request.query_params.get("user_name") or "").strip()
    raw = settings.R_CONN.hget(_ipa_results_key(ipa_id), user_name) if (ipa_id and user_name) else None
    if not raw:
        return JsonResponse({"error": "Recording not found."}, status=404)
    take = json.loads(raw)
    obj = _s3().get_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=take["recording_s3_key"])
    resp = HttpResponse(obj["Body"].read(), content_type="audio/wav")
    resp["Cache-Control"] = "no-store"
    return resp
