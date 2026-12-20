"""Playground voices: a student records themselves in the student app's Playground, and the
recording goes to the teacher's Playground tab. Nothing is scored.

POST /api/playground/voice/ (a logged-in user, multipart "audio": the WAV): stores it in S3 at
<SHADOWING_S3_ROOT>audios/playground_voices/<username>/<timestamp>.wav and publishes a
"playground_voice" message on Redis's "notifications" channel, which ws-server passes to the teacher
only: {content: {url, key, sent_at}, user_name}. The url is a link that works for VOICE_LINK_SECONDS.
The student is the logged-in user, never something the request says.

GET /api/playground/voices/ (staff only) lists the recordings kept, newest first (teacher app: Students
Phonics/IPA Recordings → Live Playground Voice Recordings).

POST /api/playground/voice/delete/ (staff only, {"keys": [...]}) deletes recordings; only keys in
the playground_voices folder are accepted. Returns {deleted: [keys], failed: []}.

Recordings older than VOICE_MAX_AGE are deleted by delete_old_playground_voices(): every so often
when a recording arrives, and by `python manage.py delete_old_playground_voices` (e.g. Heroku
Scheduler). There's no S3 expiry rule: the app's AWS user isn't allowed to set one.
"""

import json
import re
import time
from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from rest_framework.decorators import api_view
from rest_framework.response import Response

from english.utils import get_s3_audio_url
from .shadowing_views import _s3

MAX_BYTES = 10 * 1024 * 1024   # a few minutes of 16 kHz mono WAV
VOICE_LINK_SECONDS = 12 * 3600  # long enough for a lesson
VOICE_MAX_AGE = timedelta(days=30)
CLEANUP_EVERY_SECONDS = 6 * 60 * 60
MAX_DELETE_KEYS = 1000          # what one S3 delete_objects call takes
VOICES_LIST_LIMIT = 300         # newest recordings listed
LIST_LINK_SECONDS = 3600        # the list's play links; Refresh gets new ones


def voices_prefix():
    return f"{settings.SHADOWING_S3_ROOT}audios/playground_voices/"


def voice_key(username, when):
    """Where a voice is kept: the user's own folder, named by the time it arrived."""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", username) or "user"
    return f"{voices_prefix()}{safe}/{when.strftime('%Y%m%d-%H%M%S-%f')}.wav"


def is_voice_key(key):
    """A key in the playground_voices folder, at most one folder (the student's) deep."""
    if not isinstance(key, str) or ".." in key or not key.startswith(voices_prefix()):
        return False
    return re.fullmatch(r"[A-Za-z0-9_.-]+/[0-9-]+\.wav", key[len(voices_prefix()):]) is not None


def _delete_keys(s3, keys):
    for start in range(0, len(keys), MAX_DELETE_KEYS):
        s3.delete_objects(Bucket=settings.AWS_STORAGE_BUCKET_NAME,
                          Delete={"Objects": [{"Key": k} for k in keys[start:start + MAX_DELETE_KEYS]],
                                  "Quiet": True})


def delete_old_playground_voices():
    """Delete the recordings more than VOICE_MAX_AGE old. Returns how many were deleted."""
    s3 = _s3()
    cutoff = timezone.now() - VOICE_MAX_AGE
    old = []
    for page in s3.get_paginator("list_objects_v2").paginate(
            Bucket=settings.AWS_STORAGE_BUCKET_NAME, Prefix=voices_prefix()):
        old += [o["Key"] for o in page.get("Contents", []) if o["LastModified"] < cutoff]
    if old:
        _delete_keys(s3, old)
        print(f"🧹 Deleted {len(old)} playground recording(s) over {VOICE_MAX_AGE.days} days old")
    return len(old)


_last_cleanup = 0.0


def maybe_delete_old_playground_voices():
    global _last_cleanup
    if _last_cleanup and time.monotonic() - _last_cleanup < CLEANUP_EVERY_SECONDS:
        return
    _last_cleanup = time.monotonic()
    try:
        delete_old_playground_voices()
    except Exception as e:  # never fail the request for this
        print("delete_old_playground_voices failed:", e)


@api_view(["GET"])
def list_playground_voices(request):
    """Teachers only. {prefix, limit, max_age_days, voices: [{key (the .wav's S3 key), user_name,
    saved_at, deleted_after (when the cleanup deletes it: saved_at + VOICE_MAX_AGE), audio_url}]},
    newest first, at most VOICES_LIST_LIMIT."""
    if not request.user.is_staff:
        return Response({"error": "Only the teacher can list recordings."}, status=403)
    s3 = _s3()
    try:
        objects = [o for page in s3.get_paginator("list_objects_v2").paginate(
            Bucket=settings.AWS_STORAGE_BUCKET_NAME, Prefix=voices_prefix())
            for o in page.get("Contents", []) if is_voice_key(o["Key"])]
    except Exception as e:
        print("list_playground_voices: listing failed:", e)
        return Response({"error": "The recordings couldn't be listed."}, status=502)
    objects.sort(key=lambda o: o["LastModified"], reverse=True)
    voices = []
    for o in objects[:VOICES_LIST_LIMIT]:
        voices.append({
            "key": o["Key"],
            "user_name": o["Key"][len(voices_prefix()):].split("/", 1)[0],
            "saved_at": o["LastModified"].isoformat(),
            "deleted_after": (o["LastModified"] + VOICE_MAX_AGE).isoformat(),
            "audio_url": get_s3_audio_url(o["Key"], expires_in=LIST_LINK_SECONDS),
        })
    return Response({"prefix": voices_prefix(), "limit": VOICES_LIST_LIMIT,
                     "max_age_days": VOICE_MAX_AGE.days, "voices": voices})


@api_view(["POST"])
def delete_playground_voices(request):
    if not request.user.is_staff:
        return Response({"error": "Only the teacher can delete recordings."}, status=403)
    keys = request.data.get("keys")
    if not isinstance(keys, list) or not keys:
        return Response({"error": "No recordings were chosen."}, status=400)
    if len(keys) > MAX_DELETE_KEYS or not all(is_voice_key(k) for k in keys):
        return Response({"error": "Those aren't playground recordings."}, status=400)
    try:
        _delete_keys(_s3(), keys)
    except Exception as e:
        print("delete_playground_voices failed:", e)
        return Response({"error": "Deleting the recordings failed."}, status=502)
    return Response({"deleted": list(dict.fromkeys(keys)), "failed": []})


@api_view(["POST"])
def playground_voice(request):
    audio = request.FILES.get("audio")
    if audio is None:
        return Response({"error": "No recording was sent."}, status=400)
    if audio.size > MAX_BYTES:
        return Response({"error": "The recording is too long."}, status=400)

    now = timezone.now()
    key = voice_key(request.user.username, now)
    try:
        _s3().put_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=key, Body=audio.read(),
                         ContentType="audio/wav")
        url = get_s3_audio_url(key, expires_in=VOICE_LINK_SECONDS)
    except Exception as e:
        print("playground_voice: storing the recording failed:", e)
        return Response({"error": "Saving the recording failed."}, status=502)

    sent_at = now.isoformat()
    try:
        settings.R_CONN.publish("notifications", json.dumps({
            "message_type": "playground_voice",
            "content": {"url": url, "key": key, "sent_at": sent_at},
            "user_name": request.user.username,
        }))
    except Exception as e:
        print("playground_voice: telling the teacher failed:", e)
        return Response({"error": "The recording was saved, but the teacher couldn't be told."}, status=502)
    maybe_delete_old_playground_voices()
    return Response({"sent_at": sent_at}, status=201)
