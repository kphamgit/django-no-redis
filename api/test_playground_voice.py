import json
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient


class PlaygroundVoiceTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.student = User.objects.create_user(username="stu", password="pw")

    def post(self, **files):
        return self.client.post("/api/playground/voice/", files, format="multipart")

    def test_needs_a_login(self):
        self.assertEqual(self.post(audio=SimpleUploadedFile("a.wav", b"RIFF")).status_code, 401)

    @mock.patch("api.playground_views.get_s3_audio_url", return_value="https://signed/link")
    @mock.patch("api.playground_views._s3")
    def test_stores_it_and_tells_the_teacher(self, s3, signed):
        self.client.force_authenticate(self.student)
        with mock.patch("django.conf.settings.R_CONN") as redis:
            res = self.post(audio=SimpleUploadedFile("anything.wav", b"RIFF...", content_type="audio/wav"))
        self.assertEqual(res.status_code, 201)
        key = s3.return_value.put_object.call_args.kwargs["Key"]
        self.assertIn("audios/playground_voices/stu/", key)
        self.assertTrue(key.endswith(".wav"))
        channel, raw = redis.publish.call_args.args
        message = json.loads(raw)
        self.assertEqual(channel, "notifications")
        self.assertEqual(message["message_type"], "playground_voice")
        self.assertEqual(message["user_name"], "stu")  # the logged-in user, not the file name
        self.assertEqual(message["content"]["url"], "https://signed/link")

    def test_no_recording(self):
        self.client.force_authenticate(self.student)
        self.assertEqual(self.post().status_code, 400)
