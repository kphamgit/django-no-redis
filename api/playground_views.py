"""Playground voices: a student records themselves in the student app's Playground, and the
recording goes to the teacher's Playground tab. Nothing is scored.

POST /api/playground/voice/ (a logged-in user, multipart "audio": the WAV): stores it in S3 at
<SHADOWING_S3_ROOT>audios/playground_voices/<username>/<timestamp>.wav and publishes a
"playground_voice" message on Redis's "notifications" channel, which ws-server passes to the teacher
only: {content: {url, sent_at}, user_name}. The url is a link that works for VOICE_LINK_SECONDS.
The student is the logged-in user, never something the request says.
"""

import json
import re

from django.conf import settings
from django.utils import timezone
from rest_framework.decorators import api_view
from rest_framework.response import Response

from english.utils import get_s3_audio_url
from .shadowing_views import _s3

MAX_BYTES = 10 * 1024 * 1024   # a few minutes of 16 kHz mono WAV
VOICE_LINK_SECONDS = 12 * 3600  # long enough for a lesson


def voice_key(username, when):
    """Where a voice is kept: the user's own folder, named by the time it arrived."""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", username) or "user"
    return f"{settings.SHADOWING_S3_ROOT}audios/playground_voices/{safe}/{when.strftime('%Y%m%d-%H%M%S-%f')}.wav"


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
            "content": {"url": url, "sent_at": sent_at},
            "user_name": request.user.username,
        }))
    except Exception as e:
        print("playground_voice: telling the teacher failed:", e)
        return Response({"error": "The recording was saved, but the teacher couldn't be told."}, status=502)
    return Response({"sent_at": sent_at}, status=201)
