"""Unit tests for Slow Speaking (api.slow_speaking_views): VoiceAnalyzer, Redis and S3 replaced by fakes."""

import json
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import JsonResponse
from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from api import slow_speaking_views as views
from api.test_phonics_views import _FakeRedis

SOUNDS = {
    "sentence": "He is happy",
    "words": [{"word": "He", "phonemes": ["h", "iː"]}, {"word": "is", "phonemes": ["ɪ", "z"]},
              {"word": "happy", "phonemes": ["h", "æ", "p", "i"]}],
    "sounds": [{"ipa": "z", "hint": "buzz", "words": ["is"]}],
    "max_words": 6,
}
VERDICT = {
    "passed": False, "words_passed": True, "breaks_passed": False, "feedback": ["'He' and 'is' ran together"],
    "items": [{"target": "he", "counts": False, "passed": False}, {"target": "is", "counts": True, "passed": True, "target_heard": "z"},
              {"target": "happy", "counts": False, "passed": False}],
    "breaks": [{"pair": "He_is", "verdict": "joined", "break_ms": 10.0}, {"pair": "is_happy", "verdict": "separated", "break_ms": 310.0}],
}


class SlowSpeakingTests(SimpleTestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        User = get_user_model()
        self.teacher = User(username="teacher", is_active=True, is_staff=True)
        self.student = User(username="student1", is_active=True)
        self.redis = _FakeRedis()
        self.s3 = MagicMock()
        self.analyser = MagicMock(side_effect=self._reply)
        for p in [
            patch.object(views.settings, "R_CONN", self.redis, create=True),
            patch.object(views.settings, "AWS_STORAGE_BUCKET_NAME", "bucket", create=True),
            patch.object(views, "_s3", return_value=self.s3),
            patch.object(views, "_analyser", self.analyser),
        ]:
            p.start()
            self.addCleanup(p.stop)

    def _reply(self, method, path, **kwargs):
        if path.endswith("/sounds"):
            if "," in kwargs["params"]["sentence"]:
                return None, JsonResponse({"error": "“He,”: only words"}, status=400)
            return SOUNDS, None
        return VERDICT, None

    def _post(self, view, data, user, fmt="multipart"):
        req = self.factory.post("/x/", data, format=fmt)
        force_authenticate(req, user=user)
        return view(req)

    def _get(self, view, params, user):
        req = self.factory.get("/x/", params)
        force_authenticate(req, user=user)
        return view(req)

    def _wav(self):
        return SimpleUploadedFile("recording.wav", b"RIFFfake", content_type="audio/wav")

    def _send(self, **data):
        res = self._post(views.slow_speaking_send, {"sentence": "He is happy.", "target_sound": "z", **data}, self.teacher)
        self.assertEqual(res.status_code, 200, res.content)
        return json.loads(res.content)

    def test_send_publishes_the_sentence(self):
        sent = self._send(normalize="true", listen_first="true")
        self.assertEqual((sent["sentence"], sent["words"], sent["target_sound"], sent["normalize"], sent["listen_first"]),
                         ("He is happy", ["He", "is", "happy"], "z", True, True))
        self.assertEqual(sent["target_breaks"], [0, 1])  # none chosen: every pair
        channel, message = self.redis.published[-1]
        self.assertEqual((channel, message["message_type"], message["content"]), ("notifications", "slow_speaking_prompt", sent))

    def test_send_is_for_the_teacher_with_a_target_that_ends_a_word(self):
        self.assertEqual(self._post(views.slow_speaking_send, {"sentence": "He is happy", "target_sound": "z"}, self.student).status_code, 403)
        res = self._post(views.slow_speaking_send, {"sentence": "He is happy", "target_sound": "s"}, self.teacher)
        self.assertEqual(res.status_code, 400)
        self.assertIn("ends with the sound /s/", json.loads(res.content)["error"])
        self.assertEqual(self._post(views.slow_speaking_send, {"sentence": "He is happy"}, self.teacher).status_code, 400)
        self.assertEqual(self._post(views.slow_speaking_send, {"sentence": "He, is happy", "target_sound": "z"}, self.teacher).status_code, 400)
        self.assertEqual(self.redis.published, [])

    def test_send_with_target_breaks(self):
        self.assertEqual(self._send(target_breaks="1")["target_breaks"], [1])
        self.assertEqual(self._post(views.slow_speaking_send, {"sentence": "He is happy", "target_sound": "z",
                                                               "target_breaks": [1, 0, 1]}, self.teacher, fmt="json")
                         .status_code, 200)
        self.assertEqual(self.redis.published[-1][1]["content"]["target_breaks"], [0, 1])
        for bad in ("2", "x", "", " , "):
            res = self._post(views.slow_speaking_send, {"sentence": "He is happy", "target_sound": "z",
                                                        "target_breaks": bad}, self.teacher)
            self.assertEqual(res.status_code, 400, bad)

    def test_attempt_scores_the_sent_sentence(self):
        sent = self._send()
        res = self._post(views.slow_speaking_attempt, {"exercise_id": sent["exercise_id"], "audio": self._wav()}, self.student)
        self.assertEqual(json.loads(res.content), VERDICT)
        method, path = self.analyser.call_args.args
        self.assertEqual((method, path), ("POST", "/api/v1/slow-speaking/score"))
        self.assertEqual(self.analyser.call_args.kwargs["data"],
                         {"sentence": "He is happy", "target_sound": "z", "target_breaks": "0,1"})
        # An exercise sent before target breaks existed: none sent, so every break counts.
        old = json.loads(self.redis.get(views._exercise_key(sent["exercise_id"])))
        del old["target_breaks"]
        self.redis.set(views._exercise_key(sent["exercise_id"]), json.dumps(old))
        self._post(views.slow_speaking_attempt, {"exercise_id": sent["exercise_id"], "audio": self._wav()}, self.student)
        self.assertEqual(self.analyser.call_args.kwargs["data"], {"sentence": "He is happy", "target_sound": "z"})
        # A sentence that wasn't sent isn't scored, for the teacher either.
        unsent = {"sentence": "His bus", "target_sound": "s"}
        self.assertEqual(self._post(views.slow_speaking_attempt, {**unsent, "audio": self._wav()}, self.student).status_code, 400)
        self.assertEqual(self._post(views.slow_speaking_attempt, {**unsent, "audio": self._wav()}, self.teacher).status_code, 400)
        self.assertEqual(self._post(views.slow_speaking_attempt, {"exercise_id": "gone", "audio": self._wav()}, self.student).status_code, 404)

    def test_submit_keeps_the_take_apart_from_live_phonics(self):
        sent = self._send()
        res = self._post(views.slow_speaking_submit, {"exercise_id": sent["exercise_id"], "recorded_file": self._wav(),
                                                      "result": json.dumps(VERDICT)}, self.student)
        self.assertEqual(res.status_code, 200)
        take = json.loads(res.content)
        self.assertEqual(take["kind"], "slow_speaking")
        self.assertTrue(take["recording_s3_key"].endswith(
            f"audios/student_slow_speaking_recordings/{sent['exercise_id']}/student1_attempt1.wav"))
        score = take["score"]
        self.assertEqual((score["passed"], score["words_passed"], score["breaks_passed"]), (False, True, False))
        self.assertEqual([(w["target"], w["counts"]) for w in score["words"]], [("he", False), ("is", True), ("happy", False)])
        self.assertEqual([(b["pair"], b["verdict"], b["break_ms"], b["counts"]) for b in score["breaks"]],
                         [("He_is", "joined", 10.0, True), ("is_happy", "separated", 310.0, True)])
        wav, meta = [c.kwargs for c in self.s3.put_object.call_args_list]
        self.assertEqual(meta["Key"], take["recording_s3_key"][:-4] + ".json")
        self.assertEqual(json.loads(meta["Body"])["exercise"]["sentence"], "He is happy")
        self.assertEqual(json.loads(meta["Body"])["exercise"]["target_breaks"], [0, 1])
        # To the teacher only: the ws-server's teacher-only "phonics_result", told apart by its kind.
        message = self.redis.published[-1][1]
        self.assertEqual((message["message_type"], message["content"]["kind"]), ("phonics_result", "slow_speaking"))

        body = json.loads(self._get(views.slow_speaking_results, {}, self.teacher).content)
        self.assertEqual((body["exercise"]["exercise_id"], [r["user_name"] for r in body["results"]]),
                         (sent["exercise_id"], ["student1"]))
        self.assertEqual(self._get(views.slow_speaking_results, {}, self.student).status_code, 403)
        self.s3.get_object.return_value = {"Body": MagicMock(read=MagicMock(return_value=b"RIFFfake"))}
        params = {"exercise_id": sent["exercise_id"], "user_name": "student1"}
        self.assertEqual(self._get(views.slow_speaking_recording, params, self.teacher).content, b"RIFFfake")
        self.assertEqual(self._get(views.slow_speaking_recording, params, self.student).status_code, 403)

    def test_submit_needs_a_live_exercise_and_a_recording(self):
        self.assertEqual(self._post(views.slow_speaking_submit, {"exercise_id": "gone", "recorded_file": self._wav()}, self.student).status_code, 404)
        sent = self._send()
        self.assertEqual(self._post(views.slow_speaking_submit, {"exercise_id": sent["exercise_id"]}, self.student).status_code, 400)
        self.s3.put_object.assert_not_called()

    def test_sounds_are_for_the_teacher(self):
        self.assertEqual(self._get(views.slow_speaking_sounds, {"sentence": "He is happy"}, self.student).status_code, 403)
        self.assertEqual(json.loads(self._get(views.slow_speaking_sounds, {"sentence": "He is happy"}, self.teacher).content), SOUNDS)
        self.assertEqual(self._get(views.slow_speaking_sounds, {"sentence": " "}, self.teacher).status_code, 400)
