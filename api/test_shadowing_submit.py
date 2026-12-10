"""Speaking/Shadowing: Get Score (shadowing_assess) scores only; Submit (shadowing_submit) hands
the scored take in to the teacher."""

import json
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from api import shadowing_views as views
from api.test_phonics_views import _FakeRedis

EVALUATION = {"summary": {"overall_score_pct": 80}}


class ShadowingSubmitTests(SimpleTestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        User = get_user_model()
        self.student = User(username="student1", is_active=True)
        self.other = User(username="student2", is_active=True)
        self.redis = _FakeRedis()
        self.redis.set(views._exercise_key("ex1"), json.dumps({"shadowing_id": "ex1", "sentence": "Hi.", "s3_key": "", "options": {}}))
        self.save_take = MagicMock(return_value={"attempt": 1, "recording_s3_key": "k.wav", "id": 7})
        patches = [
            patch.object(views.settings, "R_CONN", self.redis, create=True),
            patch.object(views, "_evaluate", return_value=(dict(EVALUATION), None)),
            patch.object(views, "_save_take", self.save_take),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _post(self, view, data, user=None):
        req = self.factory.post("/x/", data, format="multipart")
        force_authenticate(req, user=user or self.student)
        return view(req)

    def _wav(self, body=b"RIFFtake"):
        return SimpleUploadedFile("recording.wav", body, content_type="audio/wav")

    def _get_score(self):
        res = self._post(views.shadowing_assess, {"shadowing_id": "ex1", "recorded_file": self._wav()})
        self.assertEqual(res.status_code, 200)
        return json.loads(res.content)

    def test_get_score_keeps_nothing_for_the_teacher(self):
        body = self._get_score()
        self.assertEqual(body["summary"], EVALUATION["summary"])
        self.assertRegex(body["take_token"], r"^[0-9a-f]{32}$")
        self.save_take.assert_not_called()
        self.assertEqual(self.redis.published, [])

    def test_submit_hands_the_scored_take_in_once(self):
        token = self._get_score()["take_token"]
        data = lambda: {"shadowing_id": "ex1", "take_token": token, "recorded_file": self._wav()}  # noqa: E731
        res = self._post(views.shadowing_submit, data())
        self.assertEqual(res.status_code, 200)
        self.assertEqual(json.loads(res.content), {"attempt": 1})
        self.save_take.assert_called_once()
        message = self.redis.published[-1][1]
        self.assertEqual(message["message_type"], "shadowing_result")
        self.assertEqual(message["content"]["evaluation"], EVALUATION)
        self.assertEqual(message["content"]["take_id"], 7)
        # The token is used up.
        self.assertEqual(self._post(views.shadowing_submit, data()).status_code, 400)

    def test_submit_refuses_another_recording_student_or_token(self):
        token = self._get_score()["take_token"]
        swapped = {"shadowing_id": "ex1", "take_token": token, "recorded_file": self._wav(b"RIFFother")}
        self.assertEqual(self._post(views.shadowing_submit, swapped).status_code, 400)
        theirs = {"shadowing_id": "ex1", "take_token": token, "recorded_file": self._wav()}
        self.assertEqual(self._post(views.shadowing_submit, theirs, user=self.other).status_code, 400)
        bogus = {"shadowing_id": "ex1", "take_token": "nope", "recorded_file": self._wav()}
        self.assertEqual(self._post(views.shadowing_submit, bogus).status_code, 400)
        self.save_take.assert_not_called()
