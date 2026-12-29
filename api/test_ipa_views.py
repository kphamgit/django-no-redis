"""Unit tests for the isolated IPA Training Django endpoints (api.ipa_views)."""

import json
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from api import ipa_views
from api.test_phonics_views import _FakeRedis, _fake_response


class IpaViewsTests(SimpleTestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        User = get_user_model()
        self.teacher = User(username="teacher", is_active=True, is_staff=True)
        self.student = User(username="student1", is_active=True)
        self.redis = _FakeRedis()
        self.s3 = MagicMock()
        with ipa_views._IPA_PRONOUNCE_CACHE_LOCK:
            ipa_views._IPA_PRONOUNCE_CACHE.clear()
        patches = [
            patch.object(ipa_views.settings, "R_CONN", self.redis, create=True),
            patch.object(ipa_views.settings, "AWS_STORAGE_BUCKET_NAME", "bucket", create=True),
            patch.object(ipa_views, "_s3", return_value=self.s3),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    @patch("api.ipa_views.requests.get")
    def test_ipa_config_is_teacher_only(self, mock_get):
        req_s = self.factory.get("/api/ipa/config/")
        force_authenticate(req_s, user=self.student)
        self.assertEqual(ipa_views.ipa_config(req_s).status_code, 403)
        mock_get.assert_not_called()

        mock_get.return_value = _fake_response(200, json_data={"aliases": {"ee": "iː"}, "slug_map": {}, "available_clips": []})
        req_t = self.factory.get("/api/ipa/config/")
        force_authenticate(req_t, user=self.teacher)
        resp = ipa_views.ipa_config(req_t)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(json.loads(resp.content)["aliases"]["ee"], "iː")

    @patch("api.ipa_views.requests.get")
    def test_ipa_send_validates_via_upstream_and_publishes_ipa_prompt(self, mock_get):
        mock_get.return_value = _fake_response(
            200,
            json_data={
                "target": "neɪshần",
                "items": [{"display_text": "neɪshần", "canonical_ipa": "nˈeɪʃən", "phonemes": ["n", "eɪ", "ʃ", "ə", "n"]}],
            },
        )
        req = self.factory.post("/api/ipa/send/", {"target": "neɪshần", "show_ipa": "true"}, format="multipart")
        force_authenticate(req, user=self.teacher)
        resp = ipa_views.ipa_send(req)
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.content)
        self.assertEqual(body["items"], ["neɪshần"])
        self.assertEqual(body["canonical_items"], ["nˈeɪʃən"])
        self.assertEqual(body["exact_items"], ["n-ˈeɪ-ʃ-ə-n"])
        self.assertTrue(body["show_ipa"])
        self.assertFalse(body["normalize"])  # raw takes unless asked
        self.assertEqual(self.redis.published[-1][1]["message_type"], "ipa_prompt")

        # Student submits take (scored on the server) & teacher loads results
        wav = SimpleUploadedFile("recording.wav", b"RIFFfake", content_type="audio/wav")
        score = {"overall_score": 93.0, "grade": "Excellent", "feedback": ["Great!"], "occurrences": [{"target": "neɪshần", "score": 93.0, "grade": "Excellent"}]}
        req_sub = self.factory.post("/api/ipa/submit/", {"ipa_id": body["ipa_id"], "recorded_file": wav}, format="multipart")
        force_authenticate(req_sub, user=self.student)
        with patch("api.ipa_views.requests.post", return_value=_fake_response(200, json_data=score)) as mock_post:
            sub_resp = ipa_views.ipa_submit(req_sub)
        self.assertEqual(sub_resp.status_code, 200)
        self.assertTrue(mock_post.call_args.args[0].endswith("/api/v1/phonics/ipa/score"))
        self.assertEqual(mock_post.call_args.kwargs["data"], {"target": "neɪshần"})
        self.assertEqual(mock_post.call_args.kwargs["files"]["audio"][1], b"RIFFfake")
        self.assertTrue(
            json.loads(sub_resp.content)["recording_s3_key"].endswith(
                f"audios/student_ipa_recordings/{body['ipa_id']}/student1_attempt1.wav"
            )
        )
        self.assertEqual(self.redis.published[-1][1]["message_type"], "ipa_result")
        # The result is kept next to the recording, with what was sent.
        kept = {c.kwargs["Key"]: c.kwargs["Body"] for c in self.s3.put_object.call_args_list}
        record = json.loads(kept[next(k for k in kept if k.endswith("student1_attempt1.json"))])
        self.assertEqual(record["exercise"]["items"], ["neɪshần"])
        self.assertEqual(record["exercise"]["exact_items"], ["n-ˈeɪ-ʃ-ə-n"])  # alias-proof plain IPA
        self.assertEqual(record["score"]["overall_score"], 93.0)

        req_res = self.factory.get("/api/ipa/results/")
        force_authenticate(req_res, user=self.teacher)
        res_resp = ipa_views.ipa_results(req_res)
        self.assertEqual(res_resp.status_code, 200)
        self.assertEqual(len(json.loads(res_resp.content)["results"]), 1)

    def _send_exercise(self, target_sound=None):
        """Store an exercise as ipa_send would; returns its ipa_id."""
        exercise = {"ipa_id": "abc123", "target": "ʃɪp, ʃiːp", "items": ["ʃɪp", "ʃiːp"],
                    "canonical_items": ["ʃɪp", "ʃiːp"], "show_ipa": True, "target_sound": target_sound}
        self.redis.set(ipa_views._ipa_exercise_key("abc123"), json.dumps(exercise))
        return "abc123"

    def _submit(self, ipa_id, extra=None, score_response=None):
        wav = SimpleUploadedFile("recording.wav", b"RIFFtake", content_type="audio/wav")
        req = self.factory.post("/api/ipa/submit/", {"ipa_id": ipa_id, "recorded_file": wav, **(extra or {})},
                                format="multipart")
        force_authenticate(req, user=self.student)
        with patch("api.ipa_views.requests.post", return_value=score_response) as mock_post:
            return ipa_views.ipa_submit(req), mock_post

    def test_ipa_submit_ignores_the_browsers_score(self):
        ipa_id = self._send_exercise(target_sound="iː")
        made_up = json.dumps({"overall_score": 100.0, "grade": "Excellent", "occurrences": []})
        real = {"overall_score": 41.0, "grade": "Needs work", "feedback": [], "occurrences": []}
        resp, mock_post = self._submit(ipa_id, {"result": made_up}, _fake_response(200, json_data=real))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(json.loads(resp.content)["score"]["overall_score"], 41.0)
        # Scored against the exercise as sent, with its target sound.
        self.assertEqual(mock_post.call_args.kwargs["data"], {"target": "ʃɪp, ʃiːp", "target_sound": "iː"})
        self.assertEqual(self.redis.published[-1][1]["content"]["score"]["overall_score"], 41.0)

    def test_ipa_submit_keeps_the_take_when_scoring_fails(self):
        ipa_id = self._send_exercise()
        resp, _ = self._submit(ipa_id, score_response=_fake_response(500, json_data={"detail": "boom"}))
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.content)
        self.assertIsNone(body["score"])
        self.assertTrue(body["recording_s3_key"].endswith("abc123/student1_attempt1.wav"))
        self.assertEqual(self.redis.published[-1][1]["message_type"], "ipa_result")

    def test_exact_ipa_keeps_every_sound_apart(self):
        # canonical "æthoʊm" would read back as æθoʊm (the "th" alias); the hyphens keep t and h
        item = {"canonical_ipa": "æthoʊm", "phonemes": ["æ", "t", "h", "oʊ", "m"]}
        self.assertEqual(ipa_views.exact_ipa(item), "æ-t-h-oʊ-m")
        self.assertEqual(ipa_views.exact_ipa({"canonical_ipa": "ˈæpəl", "phonemes": ["æ", "p", "əl"]}), "ˈæ-p-əl")
        self.assertIsNone(ipa_views.exact_ipa({"canonical_ipa": "xyz", "phonemes": ["æ"]}))
        self.assertIsNone(ipa_views.exact_ipa({"canonical_ipa": "æ", "phonemes": []}))

    @patch("api.ipa_views.requests.post")
    def test_ipa_attempt_forwards_to_score_endpoint(self, mock_post):
        mock_post.return_value = _fake_response(200, json_data={"drill_type": "ipa", "overall_score": 91.0, "grade": "Excellent"})
        wav = SimpleUploadedFile("clip.wav", b"RIFFfake", content_type="audio/wav")
        req = self.factory.post("/api/ipa/attempt/", {"audio": wav, "target": "bai"}, format="multipart")
        force_authenticate(req, user=self.student)
        resp = ipa_views.ipa_attempt(req)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(json.loads(resp.content)["overall_score"], 91.0)
        self.assertTrue(mock_post.call_args.args[0].endswith("/api/v1/phonics/ipa/score"))
