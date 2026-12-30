"""POST /api/create-azure-audio/: only teachers and student staff may make audio."""
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from api import views

URL = "/api/create-azure-audio/"


@patch.object(views, "tts_blob_exists", return_value=False)
@patch.object(views, "synthesize_azure_audio", return_value="https://blob.test/cat.mp3")
class CreateAzureAudioTests(TestCase):
    def post(self, user=None):
        client = APIClient()
        if user:
            client.force_authenticate(user)
        return client.post(URL, {"text": "cat", "blob_name": "cat"}, format="json")

    def test_no_login_is_refused(self, synthesize, _exists):
        self.assertEqual(self.post().status_code, 401)
        synthesize.assert_not_called()

    def test_student_is_refused(self, synthesize, _exists):
        self.assertEqual(self.post(User.objects.create_user("student")).status_code, 403)
        synthesize.assert_not_called()

    def test_teacher_makes_audio(self, synthesize, _exists):
        res = self.post(User.objects.create_user("teacher", is_staff=True))
        self.assertEqual((res.status_code, res.json()["blob_name"]), (200, "cat"))
        synthesize.assert_called_once()

    def test_student_staff_makes_audio(self, synthesize, _exists):
        user = User.objects.create_user("helper")
        user.profile.student_staff = True
        user.profile.save()
        self.assertEqual(self.post(User.objects.get(pk=user.pk)).status_code, 200)
        synthesize.assert_called_once()

    @patch("english.vietdict.call", return_value=(200, {}))
    def test_part_of_speech_gets_both_speeds(self, call, synthesize, _exists):
        client = APIClient()
        client.force_authenticate(User.objects.create_user("teacher", is_staff=True))
        res = client.post(URL, {"pos_id": 5, "text": "cat", "pron": ""}, format="json")
        self.assertEqual((res.status_code, res.json()["slow_blob_name"]), (200, "slow_cat"))
        self.assertEqual(synthesize.call_count, 2)
        call.assert_called_once_with("POST", "/v1/parts-of-speech/5/audio-blob", {"audio_blob": "cat"})
