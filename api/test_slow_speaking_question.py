"""Slow Speaking questions (format 17): saving, scoring a take, and the quiz's submit. VoiceAnalyzer,
Redis and S3 are replaced by fakes."""
import json
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api import phonics_views, slow_speaking_views
from api.models import Category, Level, Question, Quiz, Unit
from api.test_phonics_question import FakeRedis, FakeS3, reply
from api.utils import check_answer

VERDICT = {
    "passed": True, "words_passed": True, "breaks_passed": True, "feedback": ["Clear breaks."],
    "items": [{"target": "he", "counts": False}, {"target": "is", "counts": True, "passed": True}],
    "breaks": [{"pair": "he_is", "verdict": "separated", "break_ms": 300}],
}


class SlowSpeakingQuestionTests(TestCase):
    def setUp(self):
        self.redis = FakeRedis()
        fake = override_settings(R_CONN=self.redis)
        fake.enable()
        self.addCleanup(fake.disable)
        self.s3 = MagicMock()
        s3_patch = patch.object(phonics_views, "_s3", return_value=self.s3)
        s3_patch.start()
        self.addCleanup(s3_patch.stop)
        self.client = APIClient()
        self.teacher = User.objects.create_user("t", password="x", is_staff=True)
        self.student = User.objects.create_user("stu", password="x")
        self.client.force_authenticate(self.teacher)
        category = Category.objects.create(
            name="c", category_number=1, level=Level.objects.create(name="l", level_number=1))
        unit = Unit.objects.create(name="u", unit_number=1, category=category)
        self.quiz = Quiz.objects.create(name="q", quiz_number=1, unit=unit)

    def create(self, **data):
        return self.client.post("/english/questions/", {
            "quiz_id": self.quiz.id, "question_number": 1, "format": "17", "content": "He is happy.",
            "answer_key": "x", "instructions": "", "timeout": 30000,
            "scoring_options": {"target_sound": "z", "normalize": False}, **data}, format="json")

    def assess(self, body, status=200):
        self.client.force_authenticate(self.student)
        with patch.object(phonics_views.requests, "request", return_value=reply(status, body)) as call:
            response = self.client.post("/api/slow_speaking/assess_question/", {
                "question_id": Question.objects.get().id,
                "recorded_file": SimpleUploadedFile("r.wav", b"RIFF", "audio/wav")}, format="multipart")
        return response, call

    def test_save_tidies_the_target_and_keys_the_sentence(self):
        self.assertEqual(self.create(scoring_options={"target_sound": "s, sh", "normalize": True}).status_code, 201)
        question = Question.objects.get()
        self.assertEqual((question.format, question.answer_key, question.scoring_options),
                         (17, "He is happy.", {"target_sound": "s,ʃ", "normalize": True}))

    def test_bad_target_sounds_are_refused(self):
        for sounds in ("", "t", "s,z,sh"):
            res = self.create(scoring_options={"target_sound": sounds})
            self.assertEqual(res.status_code, 400, sounds)
        self.assertFalse(Question.objects.exists())

    def test_target_breaks_are_saved_tidied_and_sent_to_the_scorer(self):
        res = self.create(scoring_options={"target_sound": "z", "target_breaks": [1, 1]})
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(Question.objects.get().scoring_options["target_breaks"], [1])
        _, call = self.assess(VERDICT)
        self.assertEqual(call.call_args.kwargs["data"], {"sentence": "He is happy.", "target_sound": "z", "target_breaks": "1"})
        record = json.loads(next(c.kwargs["Body"] for c in self.s3.put_object.call_args_list
                                 if c.kwargs["Key"].endswith(".json")))
        self.assertEqual(record["scoring_options"]["target_breaks"], [1])
        # "He is happy" has two breaks, 0 and 1; none at all isn't a choice either.
        Question.objects.all().delete()
        for bad in ([2], [], "0", [True], [-1]):
            res = self.create(scoring_options={"target_sound": "z", "target_breaks": bad})
            self.assertEqual(res.status_code, 400, bad)
        self.assertFalse(Question.objects.exists())

    def test_take_is_scored_kept_and_counts_once(self):
        self.create()
        res, call = self.assess(VERDICT)
        self.assertEqual(res.status_code, 200, res.content)
        sent = call.call_args.kwargs
        self.assertTrue(call.call_args.args[1].endswith("/api/v1/slow-speaking/score"))
        self.assertEqual(sent["data"], {"sentence": "He is happy.", "target_sound": "z"})
        take = res.json()["question_take"]
        self.assertEqual((take["points"], take["max_points"], take["passed"]), (10, 10, True))
        # Kept for the teacher, with what the review needs and without the token.
        keys = [c.kwargs["Key"] for c in self.s3.put_object.call_args_list]
        self.assertTrue(all(k.startswith(f"{slow_speaking_views.STUDENT_SLOW_SPEAKING_QUESTION_RECORDINGS_PREFIX}"
                                         f"{Question.objects.get().id}/") for k in keys))
        record = json.loads(next(c.kwargs["Body"] for c in self.s3.put_object.call_args_list
                                 if c.kwargs["Key"].endswith(".json")))
        self.assertEqual((record["format"], record["kind"], record["target_sound"]), (17, "slow_speaking", "z"))
        self.assertEqual(record["score"]["breaks_passed"], True)
        self.assertNotIn(take["token"], json.dumps(record))

        first = check_answer(17, take["token"], "")
        self.assertEqual((first["error_flag"], first["score"]), (False, 10))
        self.assertEqual(first["slow_speaking_results"]["feedback"], ["Clear breaks."])
        again = check_answer(17, take["token"], "")
        self.assertEqual((again["error_flag"], again["score"]), (True, 0))

    def test_a_failed_take_earns_nothing(self):
        self.create()
        res, _ = self.assess({**VERDICT, "passed": False, "breaks_passed": False})
        take = res.json()["question_take"]
        self.assertEqual((take["points"], take["passed"]), (0, False))
        self.assertEqual(check_answer(17, take["token"], "")["score"], 0)

    def test_errors(self):
        self.create()
        res, _ = self.assess({"detail": "down"}, status=503)
        self.assertGreaterEqual(res.status_code, 400)
        Question.objects.update(format=15)
        res, _ = self.assess(VERDICT)
        self.assertEqual(res.status_code, 404)
        self.assertEqual(check_answer(17, "", "")["score"], 0)

    def test_takes_list_is_for_teachers(self):
        self.client.force_authenticate(self.student)
        self.assertEqual(self.client.get("/api/slow_speaking/question_takes/").status_code, 403)


class SlowSpeakingTakeReviewTests(TestCase):
    """The teacher's review of the kept takes (teacher app: Slow Speaking Recordings)."""

    def setUp(self):
        fake = override_settings(R_CONN=FakeRedis())
        fake.enable()
        self.addCleanup(fake.disable)
        self.s3 = FakeS3()
        presigner = MagicMock(generate_presigned_url=lambda op, Params, ExpiresIn: f"https://s3/{Params['Key']}")
        for name, value in (("_s3", MagicMock(wraps=self.s3)), ("_presigner", presigner)):
            p = patch.object(phonics_views, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        self.client = APIClient()
        self.teacher = User.objects.create_user("t", password="x", is_staff=True)
        self.student = User.objects.create_user("stu", password="x")
        category = Category.objects.create(
            name="c", category_number=1, level=Level.objects.create(name="l", level_number=1))
        unit = Unit.objects.create(name="u", unit_number=1, category=category)
        quiz = Quiz.objects.create(name="q", quiz_number=1, unit=unit)
        self.question = Question.objects.create(quiz=quiz, question_number=1, format=17, content="He is happy.",
                                                answer_key="He is happy.", scoring_options={"target_sound": "z"})

    def take(self):
        """A student checks a take; returns its key."""
        self.client.force_authenticate(self.student)
        with patch.object(phonics_views.requests, "request", return_value=reply(200, VERDICT)):
            self.client.post("/api/slow_speaking/assess_question/", {
                "question_id": self.question.id,
                "recorded_file": SimpleUploadedFile("r.wav", b"RIFF", "audio/wav")}, format="multipart")
        self.client.force_authenticate(self.teacher)
        return max(k for k in self.s3.objects if k.endswith(".wav"))[:-4]

    def test_list_judge_and_delete(self):
        key = self.take()
        body = self.client.get("/api/slow_speaking/question_takes/").json()
        self.assertEqual([t["key"] for t in body["takes"]], [key])
        record = body["takes"][0]["record"]
        self.assertEqual((record["student"]["username"], record["kind"], record["result"]["breaks"][0]["pair"]),
                         ("stu", "slow_speaking", "he_is"))
        self.assertEqual(body["questions"], [{"id": self.question.id, "content": "He is happy."}])

        res = self.client.post("/api/slow_speaking/judge_question_take/", {
            "key": key, "words": [{"index": 2, "said_correctly": True, "heard": "ɪz"}],
            "breaks": [{"index": 0, "separated": False}], "comment": "linked he-is"}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        judged = self.client.get("/api/slow_speaking/question_takes/").json()["takes"][0]["judgement"]
        self.assertEqual((judged["words"][0]["said_correctly"], judged["breaks"], judged["comment"]),
                         (True, [{"index": 0, "separated": False}], "linked he-is"))

        res = self.client.post("/api/slow_speaking/delete_question_takes/", {"keys": [key]}, format="json")
        self.assertEqual(res.json(), {"deleted": [key], "failed": []})
        self.assertEqual(self.s3.objects, {})

    def test_teachers_only_and_bad_input(self):
        key = self.take()
        for data in ({"key": key, "breaks": [{"index": 0, "separated": "yes"}]},
                     {"key": key, "breaks": "no"},
                     {"key": key, "words": [{"index": 1, "said_correctly": "yes"}]},
                     {"key": "elsewhere/x"}):
            self.assertEqual(self.client.post("/api/slow_speaking/judge_question_take/", data,
                                              format="json").status_code, 400, data)
        self.client.force_authenticate(self.student)
        self.assertEqual(self.client.post("/api/slow_speaking/judge_question_take/", {"key": key},
                                          format="json").status_code, 403)
        self.assertEqual(self.client.post("/api/slow_speaking/delete_question_takes/", {"keys": [key]},
                                          format="json").status_code, 403)

    def test_live_takes_list_judge_and_delete(self):
        base = f"{slow_speaking_views.STUDENT_RECORDINGS_PREFIX}ex1/stu_attempt1"
        self.s3.put_object(None, base + ".wav", b"RIFF", None)
        self.s3.put_object(None, base + ".json", json.dumps({
            "kind": "slow_speaking", "user_name": "stu", "exercise_id": "ex1", "attempt": 1,
            "exercise": {"sentence": "He is happy", "target_sound": "z"},
            "score": {"passed": False, "words": [{"target": "he", "counts": False}, {"target": "is", "counts": True}],
                      "breaks": [{"pair": "he_is", "verdict": "joined", "break_ms": 10}]}}).encode(), None)
        self.client.force_authenticate(self.teacher)
        takes = self.client.get("/api/slow_speaking/live_takes/").json()["takes"]
        self.assertEqual([(t["key"], t["user_name"], t["attempt"]) for t in takes], [(base, "stu", 1)])
        self.assertEqual(takes[0]["record"]["exercise"]["sentence"], "He is happy")

        res = self.client.post("/api/slow_speaking/judge_live_take/", {
            "key": base, "words": [{"index": 2, "said_correctly": True, "heard": ""}],
            "breaks": [{"index": 0, "separated": True}], "comment": ""}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        judged = self.client.get("/api/slow_speaking/live_takes/").json()["takes"][0]["judgement"]
        self.assertEqual(judged["breaks"], [{"index": 0, "separated": True}])
        # A question take's key isn't a live take.
        other = f"{slow_speaking_views.STUDENT_SLOW_SPEAKING_QUESTION_RECORDINGS_PREFIX}1/x"
        self.assertEqual(self.client.post("/api/slow_speaking/judge_live_take/", {"key": other},
                                          format="json").status_code, 400)

        self.client.force_authenticate(self.student)
        self.assertEqual(self.client.get("/api/slow_speaking/live_takes/").status_code, 403)
        self.client.force_authenticate(self.teacher)
        res = self.client.post("/api/slow_speaking/delete_live_takes/", {"keys": [base]}, format="json")
        self.assertEqual(res.json(), {"deleted": [base], "failed": []})
        self.assertEqual(self.s3.objects, {})
