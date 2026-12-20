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
        self.assertEqual(message["content"]["key"], key)

    def test_no_recording(self):
        self.client.force_authenticate(self.student)
        self.assertEqual(self.post().status_code, 400)


class DeletePlaygroundVoicesTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.student = User.objects.create_user(username="stu", password="pw")
        self.teacher = User.objects.create_user(username="teacher", password="pw", is_staff=True)

    def delete(self, keys):
        return self.client.post("/api/playground/voice/delete/", {"keys": keys}, format="json")

    def key(self, rest):
        from django.conf import settings
        return f"{settings.SHADOWING_S3_ROOT}audios/playground_voices/{rest}"

    @mock.patch("api.playground_views._s3")
    def test_the_teacher_deletes(self, s3):
        self.client.force_authenticate(self.teacher)
        keys = [self.key("stu/20261219-101500-123456.wav")]
        res = self.delete(keys)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"deleted": keys, "failed": []})
        objects = s3.return_value.delete_objects.call_args.kwargs["Delete"]["Objects"]
        self.assertEqual(objects, [{"Key": keys[0]}])

    @mock.patch("api.playground_views.get_s3_audio_url", side_effect=lambda key, expires_in: f"https://signed/{key}")
    @mock.patch("api.playground_views._s3")
    def test_the_teacher_lists_newest_first(self, s3, signed):
        from datetime import datetime, timezone as dt_timezone
        old = self.key("stu/20261218-090000-000000.wav")
        new = self.key("lan/20261219-090000-000000.wav")
        s3.return_value.get_paginator.return_value.paginate.return_value = [{"Contents": [
            {"Key": old, "LastModified": datetime(2026, 12, 18, 9, tzinfo=dt_timezone.utc)},
            {"Key": new, "LastModified": datetime(2026, 12, 19, 9, tzinfo=dt_timezone.utc)},
            {"Key": self.key("stray.txt"), "LastModified": datetime(2026, 12, 19, tzinfo=dt_timezone.utc)},
        ]}]
        self.client.force_authenticate(self.teacher)
        res = self.client.get("/api/playground/voices/")
        self.assertEqual(res.status_code, 200)
        voices = res.json()["voices"]
        self.assertEqual([v["key"] for v in voices], [new, old])
        self.assertEqual(voices[0]["user_name"], "lan")
        self.assertEqual(voices[0]["audio_url"], f"https://signed/{new}")
        self.assertTrue(voices[0]["deleted_after"].startswith("2027-01-18"))
        self.client.force_authenticate(self.student)
        self.assertEqual(self.client.get("/api/playground/voices/").status_code, 403)

    @mock.patch("api.playground_views._s3")
    def test_students_cannot(self, s3):
        self.client.force_authenticate(self.student)
        self.assertEqual(self.delete([self.key("stu/20261219-101500-123456.wav")]).status_code, 403)
        s3.return_value.delete_objects.assert_not_called()

    @mock.patch("api.playground_views._s3")
    def test_only_playground_recordings(self, s3):
        self.client.force_authenticate(self.teacher)
        for bad in ["audios/phonics/letters/a.mp3", self.key("../x.wav"), self.key("stu/../../a.wav"),
                    self.key("stu"), self.key("a/b/1.wav")]:
            self.assertEqual(self.delete([bad]).status_code, 400, bad)
        self.assertEqual(self.delete([]).status_code, 400)
        s3.return_value.delete_objects.assert_not_called()


class DeleteOldPlaygroundVoicesTests(TestCase):
    @mock.patch("api.playground_views._s3")
    def test_deletes_only_old_ones(self, s3):
        from datetime import timedelta
        from django.utils import timezone
        from api.playground_views import delete_old_playground_voices
        now = timezone.now()
        s3.return_value.get_paginator.return_value.paginate.return_value = [{"Contents": [
            {"Key": "old.wav", "LastModified": now - timedelta(days=31)},
            {"Key": "new.wav", "LastModified": now - timedelta(days=29)},
        ]}]
        self.assertEqual(delete_old_playground_voices(), 1)
        objects = s3.return_value.delete_objects.call_args.kwargs["Delete"]["Objects"]
        self.assertEqual(objects, [{"Key": "old.wav"}])
