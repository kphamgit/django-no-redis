"""A target sound on the Phonics and IPA tabs' sends: only that sound is judged in the students' takes
(phonics_views.phonics_send / question_as_drill, ipa_views.ipa_send / ipa_attempt, check_verdicts)."""

import json
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from api import ipa_views, phonics_views
from api.management.commands.check_verdicts import live_phonics_checks, live_phonics_request
from api.test_phonics_views import _FakeRedis, _fake_response

# PhonicsAnalyser's score-question reply for "z, z, ease" with target /z/ (question_scorer.py).
QUESTION_RESULT = {
    "target": "z, z, ease", "target_sound": "z", "passed": False, "counted": 1, "passed_count": 0,
    "expected_count": 3, "detected_count": 3,
    "items": [
        {"index": 1, "target": "z", "mode": "letter", "counts": False, "passed": False, "missing": False,
         "score": 0.0, "tip": None, "heard_phonemes": [], "start_ms": 0, "end_ms": 400},
        {"index": 2, "target": "z", "mode": "letter", "counts": False, "passed": False, "missing": False,
         "score": 0.0, "tip": None, "heard_phonemes": [], "start_ms": 500, "end_ms": 900},
        {"index": 3, "target": "ease", "mode": "word", "counts": True, "passed": False, "missing": False,
         "score": 74.0, "target_status": "devoiced", "tip": 'The /z/ at the end of "ease" sounded like /s/.',
         "heard_phonemes": ["iː", "s"], "start_ms": 1000, "end_ms": 1600},
    ],
    "feedback": ['#3 "ease": The /z/ at the end of "ease" sounded like /s/.'],
    "audio_duration_ms": 1700, "model_id": "m",
}
SOUNDS = {"target": "z, z, ease", "items": [], "sounds": [
    {"ipa": "z", "hint": "buzz", "items": ["z", "ease"]},
    {"ipa": "iː", "hint": "long ee", "items": ["ease"], "vowel": True},
]}


class PhonicsTargetSoundTests(SimpleTestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        User = get_user_model()
        self.teacher = User(username="teacher", is_active=True, is_staff=True)
        self.student = User(username="student1", is_active=True)
        self.redis = _FakeRedis()
        self.s3 = MagicMock()
        for p in (
            patch.object(phonics_views.settings, "R_CONN", self.redis, create=True),
            patch.object(phonics_views.settings, "AWS_STORAGE_BUCKET_NAME", "bucket", create=True),
            patch.object(phonics_views, "_s3", return_value=self.s3),
        ):
            p.start()
            self.addCleanup(p.stop)

    def _send(self, data):
        req = self.factory.post("/api/phonics/send/", data, format="multipart")
        force_authenticate(req, user=self.teacher)
        return phonics_views.phonics_send(req)

    @patch("api.phonics_views.requests.request")
    def test_send_keeps_a_target_sound_the_words_have(self, mock_request):
        mock_request.return_value = _fake_response(200, json_data=SOUNDS)
        res = self._send({"letters": "z, z, ease", "voice": "voiced_english", "target_sound": "z"})
        self.assertEqual(res.status_code, 200)
        body = json.loads(res.content)
        self.assertEqual(body["target_sound"], "z")
        self.assertEqual(self.redis.published[-1][1]["content"]["target_sound"], "z")
        self.assertEqual(mock_request.call_args.kwargs["params"], {"target": "z, z, ease"})

    @patch("api.phonics_views.requests.request")
    def test_send_without_a_target_sound_is_unchanged(self, mock_request):
        res = self._send({"letters": "s, s, s", "voice": "voiced_english"})
        self.assertEqual(res.status_code, 200)
        self.assertIsNone(json.loads(res.content)["target_sound"])
        mock_request.assert_not_called()

    @patch("api.phonics_views.requests.request")
    def test_send_refuses_a_target_sound_that_cant_be_judged(self, mock_request):
        mock_request.return_value = _fake_response(200, json_data=SOUNDS)
        cases = [
            ({"letters": "z, z, ease", "voice": "voiced_english", "target_sound": "s"}, "None of the words has the sound /s/"),
            ({"letters": "z, z, ease", "voice": "voiced_english", "target_sound": "iː"}, "/iː/"),  # vowels: not for Phonics
            ({"letters": "s, s, s", "voice": "voiced_english", "target_sound": "s"}, "Add at least one word"),
            ({"letters": "sờ, sờ", "voice": "voiced_vietnamese", "target_sound": "s"}, "Standard (letters & words)"),
        ]
        for data, message in cases:
            with self.subTest(data=data):
                res = self._send(data)
                self.assertEqual(res.status_code, 400)
                self.assertIn(message, json.loads(res.content)["error"])
        self.assertEqual(self.redis.published, [])

    @patch("api.phonics_views.requests.request")
    def test_send_takes_two_target_sounds(self, mock_request):
        mock_request.return_value = _fake_response(200, json_data={"sounds": [
            {"ipa": "b", "items": ["bus", "buzz"]}, {"ipa": "s", "items": ["bus"]}, {"ipa": "z", "items": ["buzz"]}]})
        res = self._send({"letters": "bus, buzz, bus", "voice": "voiced_english", "target_sound": " s , z "})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(json.loads(res.content)["target_sound"], "s,z")
        self.assertEqual(self.redis.published[-1][1]["content"]["target_sound"], "s,z")
        for sounds, message in (("s,z,b", "At most 2"), ("s,ʃ", "/ʃ/")):
            with self.subTest(sounds=sounds):
                res = self._send({"letters": "bus, buzz, bus", "voice": "voiced_english", "target_sound": sounds})
                self.assertEqual(res.status_code, 400)
                self.assertIn(message, json.loads(res.content)["error"])

    def test_each_word_keeps_its_own_target_sound(self):
        result = {**QUESTION_RESULT, "target_sound": "s,z", "items": [
            {**QUESTION_RESULT["items"][2], "target": "buzz", "target_sound": "z", "target_heard": "s",
             "targets": [{"sound": "z", "passed": False, "status": "devoiced", "heard": "s", "model_heard": None,
                          "span_ms": [1300, 1600]}, {"bad": 1}]},
        ]}
        occ = phonics_views.question_as_drill(result)["occurrences"][0]
        self.assertEqual(occ["target_sound"], "z")
        self.assertEqual(occ["targets"], [{"sound": "z", "passed": False, "status": "devoiced", "heard": "s",
                                           "model_heard": None, "span_ms": [1300, 1600]}])
        summary = phonics_views._score_summary(json.dumps(phonics_views.question_as_drill(result)))
        self.assertEqual((summary["target_sound"], summary["sounds"][0]["target_sound"]), ("s,z", "z"))

    @patch("api.phonics_views.requests.post")
    def test_a_take_is_scored_as_a_question_and_summarised_with_pass_fail(self, mock_post):
        mock_post.return_value = _fake_response(200, json_data=QUESTION_RESULT)
        wav = SimpleUploadedFile("r.wav", b"RIFFfake", content_type="audio/wav")
        req = self.factory.post("/api/phonics/attempt/", {"audio": wav, "target": "z, z, ease",
                                                          "drill_type": "question", "target_sound": "z"},
                                format="multipart")
        force_authenticate(req, user=self.student)
        res = phonics_views.phonics_attempt(req)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(mock_post.call_args.args[0].endswith("/api/v1/phonics/score-question"))
        self.assertEqual(mock_post.call_args.kwargs["data"], {"target": "z, z, ease", "target_sound": "z"})
        body = json.loads(res.content)
        self.assertEqual((body["drill_type"], body["overall_score"], body["grade"]), ("question", 0.0, "Try Again"))
        self.assertEqual([o["grade"] for o in body["occurrences"]], ["Practice", "Practice", "Failed"])
        self.assertEqual(body["occurrences"][2]["feedback"], ['The /z/ at the end of "ease" sounded like /s/.'])

        summary = phonics_views._score_summary(json.dumps(body))
        self.assertEqual(summary["target_sound"], "z")
        self.assertEqual(summary["sounds"][0], {"target": "z", "score": 0.0, "grade": "Practice", "missing": False,
                                                "counts": False, "passed": False})
        # check_verdicts: the question's pass/fail decides (74 would be "right" for a drill), and
        # practice items aren't checked.
        self.assertEqual(live_phonics_checks(summary), {3: (False, "74 (Failed)")})

    def test_a_question_attempt_needs_its_target_sound(self):
        wav = SimpleUploadedFile("r.wav", b"RIFFfake", content_type="audio/wav")
        req = self.factory.post("/api/phonics/attempt/", {"audio": wav, "target": "ease", "drill_type": "question"},
                                format="multipart")
        force_authenticate(req, user=self.student)
        self.assertEqual(phonics_views.phonics_attempt(req).status_code, 400)

    def test_all_passed_and_drill_summaries_are_as_before(self):
        result = {**QUESTION_RESULT, "passed": True,
                  "items": [{**it, "passed": it["counts"]} for it in QUESTION_RESULT["items"]]}
        self.assertEqual(phonics_views.question_as_drill(result)["overall_score"], 100.0)
        self.assertEqual(phonics_views.question_as_drill(result)["grade"], "Passed")
        drill = {"overall_score": 80, "grade": "Good", "occurrences": [{"target": "s", "score": 80, "grade": "Good"}]}
        summary = phonics_views._score_summary(json.dumps(drill))
        self.assertNotIn("target_sound", summary)
        self.assertEqual(summary["sounds"], [{"target": "s", "score": 80.0, "grade": "Good", "missing": False}])

    def test_the_summary_keeps_the_heard_target_sound(self):
        result = {"overall_score": 0, "grade": "Try Again", "target_sound": "z", "occurrences": [
            {"target": "is", "score": 0, "grade": "Failed", "counts": True, "passed": False, "target_heard": "s",
             "model_heard": "ð"},
            {"target": "buzz", "score": 0, "grade": "Missing", "counts": True, "passed": False, "target_heard": ""},
            {"target": "z", "score": 0, "grade": "Practice", "counts": False, "passed": False, "target_heard": None},
        ]}
        sounds = phonics_views._score_summary(json.dumps(result))["sounds"]
        self.assertEqual([s.get("target_heard") for s in sounds], ["s", "", None])
        self.assertNotIn("target_heard", sounds[2])
        self.assertEqual([s.get("model_heard") for s in sounds], ["ð", None, None])

    def test_the_target_sound_span_is_passed_on_when_well_formed(self):
        result = {**QUESTION_RESULT, "items": [
            {**QUESTION_RESULT["items"][2], "target_span_ms": [1350, 1600.4]},
            {**QUESTION_RESULT["items"][2], "index": 4, "target_span_ms": [1600, 1350]},
            {**QUESTION_RESULT["items"][2], "index": 5, "target_span_ms": "x"},
        ]}
        spans = [o["target_span_ms"] for o in phonics_views.question_as_drill(result)["occurrences"]]
        self.assertEqual(spans, [[1350, 1600], None, None])

    def test_check_verdicts_rescores_with_the_question_scorer(self):
        exercise = {"letters": ["s", "miss"], "voices": ["voiceless", "voiced_english"], "voice": "voiced_english",
                    "target_sound": "s"}
        self.assertEqual(live_phonics_request(exercise), ("question", {"target": "s-, miss", "target_sound": "s"}))


class IpaTargetSoundTests(SimpleTestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.teacher = get_user_model()(username="teacher", is_active=True, is_staff=True)
        self.redis = _FakeRedis()
        p = patch.object(ipa_views.settings, "R_CONN", self.redis, create=True)
        p.start()
        self.addCleanup(p.stop)

    def _send(self, target_sound):
        req = self.factory.post("/api/ipa/send/", {"target": "shɪp, sheep", "target_sound": target_sound},
                                format="multipart")
        force_authenticate(req, user=self.teacher)
        return ipa_views.ipa_send(req)

    @patch("api.ipa_views.requests.get")
    def test_send_keeps_a_sound_of_the_items_vowels_included(self, mock_get):
        mock_get.return_value = _fake_response(200, json_data={"target": "shɪp, sheep", "items": [
            {"display_text": "shɪp", "canonical_ipa": "ʃɪp", "phonemes": ["ʃ", "ɪ", "p"]},
            {"display_text": "sheep", "canonical_ipa": "ʃiːp", "phonemes": ["ʃ", "iː", "p"]},
        ]})
        res = self._send("iː")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(json.loads(res.content)["target_sound"], "iː")
        self.assertEqual(self.redis.published[-1][1]["content"]["target_sound"], "iː")

        res = self._send("z")
        self.assertEqual(res.status_code, 400)
        self.assertIn("None of the words has the sound /z/", json.loads(res.content)["error"])

        res = self._send("")
        self.assertIsNone(json.loads(res.content)["target_sound"])

    @patch("api.ipa_views.requests.post")
    def test_attempt_passes_the_target_sound_on(self, mock_post):
        mock_post.return_value = _fake_response(200, json_data={"overall_score": 88.0, "target_sound": "iː"})
        wav = SimpleUploadedFile("r.wav", b"RIFFfake", content_type="audio/wav")
        req = self.factory.post("/api/ipa/attempt/", {"audio": wav, "target": "shɪp, sheep", "target_sound": "iː"},
                                format="multipart")
        force_authenticate(req, user=self.teacher)
        self.assertEqual(ipa_views.ipa_attempt(req).status_code, 200)
        self.assertEqual(mock_post.call_args.kwargs["data"], {"target": "shɪp, sheep", "target_sound": "iː"})
