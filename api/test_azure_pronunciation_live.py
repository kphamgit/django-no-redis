"""Live Azure Pronunciation sends: send, submit (scored with the sent settings), results, recording."""

import json
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from api import azure_pronunciation_views as views
from api.test_phonics_views import _FakeRedis

FAKE_RESULT = {
    "reference_text": "Good morning.",
    "recognized_text": "Good morning.",
    "scores": {"pronunciation": 88.0, "accuracy": 90.0, "fluency": 85.0, "prosody": 80.0, "completeness": 100.0},
    "words": [
        {"word": "Good", "accuracy_score": 95.0, "error_type": "None", "phonemes": [{"phoneme": "g"}]},
        {"word": "morning", "accuracy_score": 70.0, "error_type": "Mispronunciation", "phonemes": []},
    ],
    "no_speech": False,
    "duration_ms": 1200,
}


class AzureLiveTests(SimpleTestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        User = get_user_model()
        self.teacher = User(username="teacher", is_active=True, is_staff=True)
        self.student = User(username="student1", is_active=True)
        self.redis = _FakeRedis()
        self.s3 = MagicMock()
        for p in [
            patch.object(views.settings, "R_CONN", self.redis, create=True),
            patch.object(views.settings, "AWS_STORAGE_BUCKET_NAME", "bucket", create=True),
            patch.object(views, "_s3", return_value=self.s3),
        ]:
            p.start()
            self.addCleanup(p.stop)

    def _send(self, user, **fields):
        req = self.factory.post("/api/azure-pronunciation/send/", fields, format="multipart")
        force_authenticate(req, user=user)
        return views.azure_pronunciation_send(req)

    def _submit(self, azure_id):
        req = self.factory.post(
            "/api/azure-pronunciation/submit/",
            {"azure_id": azure_id, "recorded_file": SimpleUploadedFile("r.wav", b"RIFFdata", content_type="audio/wav")},
            format="multipart",
        )
        force_authenticate(req, user=self.student)
        return views.azure_pronunciation_submit(req)

    def test_send_is_teacher_only_and_needs_text(self):
        self.assertEqual(self._send(self.student, reference_text="Hi").status_code, 403)
        self.assertEqual(self._send(self.teacher, reference_text="  ").status_code, 400)
        self.assertEqual(self._send(self.teacher, reference_text="Hi", granularity="Bad").status_code, 400)

    def test_send_keeps_settings_and_publishes_prompt(self):
        resp = self._send(self.teacher, reference_text="Good morning.", granularity="Word", enable_prosody="false")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.content)
        self.assertEqual(body["granularity"], "Word")
        self.assertFalse(body["enable_prosody"])
        channel, message = self.redis.published[-1]
        self.assertEqual(channel, "notifications")
        self.assertEqual(message["message_type"], "azure_prompt")

    @patch.object(views, "run_assessment", return_value=FAKE_RESULT)
    def test_submit_scores_with_sent_settings_saves_and_notifies(self, mock_run):
        azure_id = json.loads(self._send(self.teacher, reference_text="Good morning.", granularity="Word").content)["azure_id"]
        resp = self._submit(azure_id)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(mock_run.call_args[0][1]["granularity"], "Word")
        body = json.loads(resp.content)
        take = body["take"]
        self.assertEqual(take["attempt"], 1)
        self.assertEqual(take["score"]["scores"]["pronunciation"], 88.0)
        self.assertNotIn("phonemes", take["score"]["words"][0])
        self.assertEqual(body["result"]["words"][0]["phonemes"], [{"phoneme": "g"}])
        keys = [c.kwargs["Key"] for c in self.s3.put_object.call_args_list]
        self.assertTrue(keys[0].endswith(f"student_azure_recordings/{azure_id}/student1_attempt1.wav"))
        self.assertTrue(keys[1].endswith("student1_attempt1.json"))
        self.assertEqual(self.redis.published[-1][1]["message_type"], "azure_result")
        self.assertEqual(json.loads(self._submit(azure_id).content)["take"]["attempt"], 2)

        req = self.factory.get("/api/azure-pronunciation/results/")
        force_authenticate(req, user=self.teacher)
        results = json.loads(views.azure_pronunciation_results(req).content)
        self.assertEqual(results["exercise"]["azure_id"], azure_id)
        self.assertEqual([r["attempt"] for r in results["results"]], [2])

        self.s3.get_object.return_value = {"Body": MagicMock(read=lambda: b"RIFFdata")}
        req = self.factory.get("/api/azure-pronunciation/recording/", {"azure_id": azure_id, "user_name": "student1"})
        force_authenticate(req, user=self.teacher)
        resp = views.azure_pronunciation_recording(req)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.content, b"RIFFdata")

    @patch.object(views, "run_assessment", side_effect=views.AssessmentError("Azure Speech error: x", 502))
    def test_submit_failure_saves_nothing(self, _):
        azure_id = json.loads(self._send(self.teacher, reference_text="Hi").content)["azure_id"]
        self.assertEqual(self._submit(azure_id).status_code, 502)
        self.s3.put_object.assert_not_called()

    def test_submit_unknown_exercise(self):
        self.assertEqual(self._submit("nope").status_code, 404)


class HeardWordTests(SimpleTestCase):
    def test_top_nbest_unless_expected_ties(self):
        phonemes = [
            {"phoneme": "ʃ", "nbest": [{"phoneme": "ʃ", "score": 100}, {"phoneme": "tʃ", "score": 30}]},
            {"phoneme": "i", "nbest": [{"phoneme": "ɪ", "score": 100}, {"phoneme": "i", "score": 20}]},
            {"phoneme": "p", "nbest": [{"phoneme": "b", "score": 100}, {"phoneme": "p", "score": 100}]},
            {"phoneme": "t", "nbest": []},
        ]
        self.assertEqual(views.heard_phonemes(phonemes), ["ʃ", "ɪ", "p", "t"])

    def test_heard_word_spelled_like_the_reference(self):
        self.assertEqual(views.heard_word("sheep", ["ʃ", "ɪ", "p"], ["ʃ", "i", "p"], "IPA"), "ship")
        self.assertEqual(views.heard_word("nice", ["ɹ", "aɪ", "s"], ["n", "aɪ", "s"], "IPA"), "rice")
        self.assertEqual(views.heard_word("think", ["s", "ɪ", "ŋ", "k"], ["θ", "ɪ", "ŋ", "k"], "IPA"), "sink")
        self.assertEqual(views.heard_word("ship", ["ʃ", "ɪ", "p"], ["ʃ", "ɪ", "p"], "IPA"), "ship")
        self.assertIsNone(views.heard_word("ship", ["ʃ", "ʃ", "ʃ"], ["ʃ", "ɪ", "p"], "IPA"))
