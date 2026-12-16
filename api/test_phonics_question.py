"""Phonics questions (format 15): saving, scoring a take, and the quiz's submit. PhonicsAnalyser and
Redis are replaced by fakes."""
import json
from datetime import datetime, timezone as dt_timezone
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api import phonics_views
from api.models import Category, Level, Question, Quiz, Unit
from api.utils import check_answer


class FakeRedis(dict):
    def set(self, key, value, ex=None):
        self[key] = value

    def delete(self, key):
        self.pop(key, None)


def reply(status, body):
    return MagicMock(status_code=status, ok=status < 400, json=lambda: body)


class PhonicsQuestionTests(TestCase):
    def setUp(self):
        self.redis = FakeRedis()
        fake = override_settings(R_CONN=self.redis)
        fake.enable()
        self.addCleanup(fake.disable)
        # Checked takes are kept in S3: a fake one here.
        self.s3 = MagicMock()
        s3_patch = patch.object(phonics_views, "_s3", return_value=self.s3)
        s3_patch.start()
        self.addCleanup(s3_patch.stop)
        self.client = APIClient()
        self.teacher = User.objects.create_user("t", password="x", is_staff=True)
        self.client.force_authenticate(self.teacher)
        category = Category.objects.create(
            name="c", category_number=1, level=Level.objects.create(name="l", level_number=1))
        unit = Unit.objects.create(name="u", unit_number=1, category=category)
        self.quiz = Quiz.objects.create(name="q", quiz_number=1, unit=unit)

    def create(self, **data):
        return self.client.post("/english/questions/", {
            "quiz_id": self.quiz.id, "question_number": 1, "format": "15", "content": "z, z, is",
            "answer_key": "z, z, is", "instructions": "", "timeout": 30000,
            "scoring_options": {"target_sound": "z", "listen_first": True}, **data}, format="json")

    def assess(self, analyser, question_id=None, **data):
        files = {"recorded_file": SimpleUploadedFile("r.wav", b"RIFF", "audio/wav"), **data}
        with patch.object(phonics_views.requests, "request", return_value=analyser) as call:
            response = self.client.post("/api/phonics/assess_question/", {
                "question_id": question_id or Question.objects.get().id, **files}, format="multipart")
        return response, call

    def test_save_and_clone_keep_the_target(self):
        response = self.create()
        self.assertEqual(response.status_code, 201, response.content)
        question = Question.objects.get()
        self.assertEqual((question.format, question.content, question.scoring_options),
                         (15, "z, z, is", {"target_sound": "z", "listen_first": True}))
        clone = self.client.post(f"/english/questions/{question.id}/clone")
        self.assertEqual(clone.json()["scoring_options"], question.scoring_options)

    def test_bad_content_is_refused(self):
        for content in ("", "z-", "s3", ", ,", "is " * 13, "z, s-, th", "z, z, is, is"):
            self.assertEqual(self.create(content=content).status_code, 400, content)
        # Items without commas between them.
        for content in ("ease ease easy", "z, z is"):
            res = self.create(content=content)
            self.assertEqual(res.status_code, 400, content)
            self.assertIn("put a comma", json.dumps(res.json()), content)
        self.assertEqual(self.client.get(
            "/api/phonics/question_sounds/", {"content": "z z is"}).status_code, 400)
        self.create()
        url = f"/english/questions/{Question.objects.get().id}/"
        self.assertEqual(self.client.patch(url, {"content": "is-", "format": "15"}, format="json").status_code, 400)
        # New items alone could lose the target sound; with the options they're fine.
        self.assertEqual(self.client.patch(url, {"content": "s, miss"}, format="json").status_code, 400)
        self.assertEqual(self.client.patch(
            url, {"content": "s, miss", "scoring_options": {"target_sound": "s"}}, format="json").status_code, 200)
        self.assertEqual(self.client.patch(url, {"hint": "buzz"}, format="json").status_code, 200)
        self.assertEqual(self.create(format="3", content="a/b1").status_code, 201)  # only a Phonics one is checked

    def test_take_counts_once(self):
        self.create()
        response, call = self.assess(reply(200, {"passed": True, "items": [], "feedback": []}))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(call.call_args.kwargs["data"], {"target": "z, z, is", "target_sound": "z"})
        token = response.json()["question_take"]["token"]
        result = check_answer(15, token, "")
        self.assertEqual((result["error_flag"], result["score"]), (False, 10))
        self.assertEqual(check_answer(15, token, "")["score"], 0)
        self.assertTrue(check_answer(15, "", "")["error_flag"])
        self.assertEqual(check_answer(9, token, "")["score"], 0)

    def test_every_checked_take_is_kept_for_the_teacher(self):
        self.create()
        question = Question.objects.get()
        body = {"passed": False, "items": [{"target": "is", "heard_phonemes": ["ɪ", "s"]}], "feedback": ["tip"]}
        for _ in range(2):
            self.assess(reply(200, body))
        uploads = [c.kwargs for c in self.s3.put_object.call_args_list]
        self.assertEqual(len(uploads), 4)  # a .wav and a .json per check
        wav, meta = uploads[0], uploads[1]
        prefix = f"{phonics_views.STUDENT_PHONIC_RECORDINGS_PREFIX}{question.id}/"
        self.assertTrue(wav["Key"].startswith(prefix) and wav["Key"].endswith("-t-failed-" + wav["Key"][-10:-4] + ".wav"))
        self.assertEqual((wav["Body"], wav["ContentType"]), (b"RIFF", "audio/wav"))
        self.assertEqual(meta["Key"], wav["Key"][:-4] + ".json")
        record = json.loads(meta["Body"])
        self.assertEqual(record["recording"], wav["Key"])
        self.assertEqual(record["student"]["username"], "t")
        self.assertEqual((record["question_id"], record["content"], record["target_sound"]), (question.id, "z, z, is", "z"))
        self.assertEqual((record["points"], record["passed"], record["result"]), (0, False, body))
        self.assertNotIn("token", json.dumps(record))
        self.assertNotEqual(uploads[2]["Key"], wav["Key"])  # each check its own files

    def test_a_failed_upload_still_gives_the_result(self):
        self.create()
        self.s3.put_object.side_effect = RuntimeError("S3 down")
        response, _ = self.assess(reply(200, {"passed": True, "items": [], "feedback": []}))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["question_take"]["passed"])

    def test_failed_take_is_0_with_its_tips(self):
        self.create(content="S-,  miss", scoring_options=None)
        response, call = self.assess(reply(200, {"passed": False, "items": [], "feedback": ["tip"]}))
        self.assertEqual(call.call_args.kwargs["data"], {"target": "s-, miss", "target_sound": "z"})
        result = check_answer(15, response.json()["question_take"]["token"], "")
        self.assertEqual((result["error_flag"], result["score"]), (True, 0))
        self.assertEqual(result["phonics_results"]["feedback"], ["tip"])

    def test_errors(self):
        self.create()
        self.assertEqual(self.assess(reply(400, {"detail": "bad"}))[0].json(), {"error": "bad"})
        self.assertEqual(self.assess(reply(500, {}))[0].status_code, 502)
        self.assertEqual(self.assess(None, question_id=99999)[0].status_code, 404)
        self.assertEqual(self.assess(None, recorded_file=SimpleUploadedFile("r.wav", b""))[0].status_code, 400)
        self.assertEqual(self.redis, {})

    def test_question_sounds(self):
        body = {"target": "z, is", "items": [], "sounds": [{"ipa": "z", "hint": "", "items": ["z", "is"]}]}
        with patch.object(phonics_views.requests, "request", return_value=reply(200, body)) as call:
            response = self.client.get("/api/phonics/question_sounds/", {"content": "Z,  is"})
            self.assertEqual(response.json(), body)
            self.assertEqual(call.call_args.kwargs["params"], {"target": "z, is"})
            self.assertEqual(self.client.get("/api/phonics/question_sounds/", {"content": "s3"}).status_code, 400)
            self.client.force_authenticate(User.objects.create_user("stu", password="x"))
            self.assertEqual(self.client.get("/api/phonics/question_sounds/", {"content": "z"}).status_code, 403)


class FakeS3:
    """Enough of an S3 client for the kept takes: objects in a dict."""

    def __init__(self):
        self.objects = {}
        self.saved = {}       # key -> LastModified
        self.expiration = {}  # key -> S3's Expiration header (a lifecycle rule covers it)

    def put_object(self, Bucket, Key, Body, ContentType):
        self.objects[Key] = Body
        self.saved[Key] = datetime(2026, 12, 1, 15, 30, tzinfo=dt_timezone.utc)

    def get_object(self, Bucket, Key):
        body = MagicMock()
        body.read.return_value = self.objects[Key]
        res = {"Body": body}
        if Key in self.expiration:
            res["Expiration"] = self.expiration[Key]
        return res

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise RuntimeError("404")

    def get_paginator(self, _name):
        paginator = MagicMock()
        paginator.paginate.side_effect = lambda Bucket, Prefix: [
            {"Contents": [{"Key": k, "LastModified": self.saved[k]} for k in self.objects if k.startswith(Prefix)]}]
        return paginator


class PhonicsTakeReviewTests(TestCase):
    def setUp(self):
        fake = override_settings(R_CONN=FakeRedis())
        fake.enable()
        self.addCleanup(fake.disable)
        self.s3 = FakeS3()
        for target, value in ((phonics_views, "_s3"), (phonics_views, "_presigner")):
            p = patch.object(target, value, return_value=MagicMock(wraps=self.s3) if value == "_s3" else MagicMock(
                generate_presigned_url=lambda op, Params, ExpiresIn: f"https://s3/{Params['Key']}"))
            p.start()
            self.addCleanup(p.stop)
        self.client = APIClient()
        self.teacher = User.objects.create_user("t", password="x", is_staff=True)
        self.student = User.objects.create_user("stu", password="x")
        category = Category.objects.create(
            name="c", category_number=1, level=Level.objects.create(name="l", level_number=1))
        unit = Unit.objects.create(name="u", unit_number=1, category=category)
        quiz = Quiz.objects.create(name="q", quiz_number=1, unit=unit)
        self.question = Question.objects.create(quiz=quiz, question_number=1, format=15, content="z, z, is",
                                                answer_key="z, z, is", scoring_options={"target_sound": "z"})

    def take(self, passed):
        """A student checks a take; returns its key."""
        self.client.force_authenticate(self.student)
        body = {"passed": passed, "items": [{"index": 3, "target": "is", "heard_phonemes": ["ɪ", "z"]}], "feedback": []}
        with patch.object(phonics_views.requests, "request", return_value=reply(200, body)):
            self.client.post("/api/phonics/assess_question/", {
                "question_id": self.question.id,
                "recorded_file": SimpleUploadedFile("r.wav", b"RIFF", "audio/wav")}, format="multipart")
        self.client.force_authenticate(self.teacher)
        return max(k for k in self.s3.objects if k.endswith(".wav"))[:-4]

    def test_list_and_judge(self):
        first = self.take(True)
        self.s3.put_object(None, first.replace(first.rsplit("/", 1)[-1], "20000101-000000-x-failed-aaaaaa") + ".json",
                           b"{}", None)  # no .wav: not listed
        res = self.client.get("/api/phonics/question_takes/", {"question_id": self.question.id})
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual([t["key"] for t in body["takes"]], [first])
        take = body["takes"][0]
        self.assertEqual(take["audio_url"], f"https://s3/{first}.wav")
        self.assertEqual((take["record"]["student"]["username"], take["record"]["passed"]), ("stu", True))
        self.assertIsNone(take["judgement"])
        self.assertEqual(body["questions"], [{"id": self.question.id, "content": "z, z, is"}])

        res = self.client.post("/api/phonics/judge_take/", {
            "key": first, "words": [{"index": 3, "said_correctly": False, "heard": "ɪ s"}], "comment": "iss"},
            format="json")
        self.assertEqual(res.status_code, 200)
        judged = self.client.get("/api/phonics/question_takes/").json()["takes"][0]["judgement"]
        self.assertEqual((judged["judged_by"], judged["words"][0]["said_correctly"], judged["comment"]), ("t", False, "iss"))
        self.assertEqual(take["expires"], {"take": {"at": "2027-01-01T00:00:00+00:00", "from_s3": False}, "judgement": None})
        # With the rule on, S3's own date is shown.
        self.s3.expiration[f"{first}.json"] = 'expiry-date="Sat, 02 Jan 2027 00:00:00 GMT", rule-id="phonics-takes-30d"'
        listed = self.client.get("/api/phonics/question_takes/").json()["takes"][0]
        self.assertEqual(listed["expires"]["take"], {"at": "2027-01-02T00:00:00+00:00", "from_s3": True})
        self.assertEqual(listed["expires"]["judgement"], {"at": "2027-01-01T00:00:00+00:00", "from_s3": False})
        # The take's own files aren't touched.
        self.assertEqual(json.loads(self.s3.objects[f"{first}.json"])["passed"], True)

    def test_newest_first_and_other_questions_filtered(self):
        with patch.object(phonics_views.timezone, "now", side_effect=[
                datetime(2026, 12, 1, tzinfo=dt_timezone.utc), datetime(2026, 12, 2, tzinfo=dt_timezone.utc)]):
            old, new = self.take(True), self.take(False)
        keys = [t["key"] for t in self.client.get("/api/phonics/question_takes/").json()["takes"]]
        self.assertEqual(keys, [new, old])
        self.assertEqual(self.client.get("/api/phonics/question_takes/", {"question_id": 999}).json()["takes"], [])

    def test_teachers_only_and_bad_input(self):
        key = self.take(True)
        self.client.force_authenticate(self.student)
        self.assertEqual(self.client.get("/api/phonics/question_takes/").status_code, 403)
        self.assertEqual(self.client.post("/api/phonics/judge_take/", {"key": key, "words": []}, format="json").status_code, 403)
        self.client.force_authenticate(self.teacher)
        for data in ({"key": "elsewhere/x", "words": []},
                     {"key": key + ".json", "words": []},
                     {"key": key, "words": [{"index": 1, "said_correctly": "yes"}]},
                     {"key": key, "words": "no"}):
            self.assertEqual(self.client.post("/api/phonics/judge_take/", data, format="json").status_code, 400, data)
        gone = key.rsplit("/", 1)[0] + "/gone"
        self.assertEqual(self.client.post("/api/phonics/judge_take/", {"key": gone, "words": []}, format="json").status_code, 404)
