"""The teacher's verdicts on students' shadowing takes (Utils → Students Shadowing Audios) and the
expiry dates shown with them."""

import json
from datetime import datetime, timezone as dt_timezone
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from api import shadowing_views
from api.models import StudentShadowing

PREFIX = shadowing_views.STUDENT_RECORDINGS_PREFIX
SAVED = datetime(2026, 12, 1, 15, 30, tzinfo=dt_timezone.utc)


class FakeS3:
    """Enough of an S3 client: objects in a dict; `rule` puts S3's deletion date on every file."""

    def __init__(self):
        self.objects = {}
        self.rule = False

    def put_object(self, Bucket, Key, Body, ContentType=None):
        self.objects[Key] = Body

    def get_object(self, Bucket, Key):
        body = MagicMock()
        body.read.return_value = self.objects[Key]
        return {"Body": body}

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise RuntimeError("404")
        return {"Expiration": 'expiry-date="Fri, 01 Jan 2027 00:00:00 GMT", rule-id="r"'} if self.rule else {}

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)

    def get_paginator(self, _name):
        paginator = MagicMock()
        paginator.paginate.side_effect = lambda Bucket, Prefix: [{"Contents": [
            {"Key": k, "Size": len(v), "LastModified": SAVED} for k, v in self.objects.items() if k.startswith(Prefix)]}]
        return paginator


class ShadowingVerdictTests(TestCase):
    def setUp(self):
        self.s3 = FakeS3()
        for name, value in (("_s3", MagicMock(return_value=self.s3)),
                            ("get_s3_audio_url", lambda key: f"https://s3/{key}")):
            p = patch.object(shadowing_views, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.client = APIClient()
        self.teacher = User.objects.create_user("t", password="x", is_staff=True)
        self.client.force_authenticate(self.teacher)
        self.key = f"{PREFIX}ex1/minh_attempt1.wav"
        self.s3.put_object(None, self.key, b"RIFF")
        self.take = StudentShadowing.objects.create(
            user_name="minh", shadowing_id="ex1", sentence="Make it.", attempt=1, recording_s3_key=self.key,
            melody_score_pct=72, words_link_assessment="1 / 1 targeted links linked\nmake_it: linked")

    def listed(self):
        res = self.client.get("/api/shadowing/student_recordings/")
        self.assertEqual(res.status_code, 200)
        return res.json()

    def judge(self, **data):
        return self.client.post("/api/shadowing/judge_take/", {
            "id": self.take.id, "melody": True, "links": [{"pair": "make_it", "linked": False}],
            "comment": "", **data}, format="json")

    def test_judge_list_and_expiry(self):
        body = self.listed()
        take = body["takes"][0]
        self.assertIsNone(take["verdict"])
        # No rule yet: the date the rule would give (30 days, rounded up to midnight UTC).
        self.assertEqual(take["expires"], {"take": {"at": "2027-01-01T00:00:00+00:00", "from_s3": False}, "verdict": None})
        self.assertEqual(body["expiry_days"], 30)

        res = self.judge(comment="linked to me")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(json.loads(self.s3.objects[f"{PREFIX}ex1/minh_attempt1.judgement.json"])["links"],
                         [{"pair": "make_it", "linked": False}])
        self.s3.rule = True
        body = self.listed()
        take = body["takes"][0]
        self.assertEqual((take["verdict"]["melody"], take["verdict"]["comment"], take["verdict"]["judged_by"]),
                         (True, "linked to me", "t"))
        self.assertTrue(take["expires"]["take"]["from_s3"])
        self.assertEqual(take["expires"]["verdict"]["at"], "2027-01-01T00:00:00+00:00")
        self.assertEqual(body["orphan_files"], [])  # a verdict file isn't an orphan recording

    def test_save_take_keeps_the_mode(self):
        """Normal Speaking (mode "speaking") and Shadowing takes share the folder; the row and the
        S3 record say which it was. An exercise without a mode (sent before it existed) was Shadowing."""
        student = User.objects.create_user("lan", password="x")
        for shadowing_id, mode, want in (("ex2", "speaking", "speaking"), ("ex3", None, "shadowing")):
            exercise = {"shadowing_id": shadowing_id, "sentence": "Turn it on.", "options": {}}
            if mode:
                exercise["mode"] = mode
            take = shadowing_views._save_take(student, exercise, {}, b"RIFF", 0)
            self.assertEqual(take["recording_s3_key"], f"{PREFIX}{shadowing_id}/lan_attempt1.wav")
            self.assertEqual(StudentShadowing.objects.get(pk=take["id"]).mode, want)
            record = json.loads(self.s3.objects[f"{PREFIX}{shadowing_id}/lan_attempt1.json"])
            self.assertEqual(record["mode"], want)
        modes = {t["shadowing_id"]: t["mode"] for t in self.listed()["takes"]}
        self.assertEqual(modes, {"ex1": "", "ex2": "speaking", "ex3": "shadowing"})  # ex1: an older take

    def test_deleting_a_take_deletes_its_verdict(self):
        self.judge()
        res = self.client.post("/api/shadowing/delete_takes/", {"ids": [self.take.id]}, format="json")
        self.assertEqual(res.json()["deleted"], [self.take.id])
        self.assertEqual(self.s3.objects, {})

    def test_teachers_only_and_bad_input(self):
        for data in ({"melody": "yes"}, {"links": "no"}, {"links": [{"pair": "a_b", "linked": "maybe"}]}):
            self.assertEqual(self.judge(**data).status_code, 400, data)
        self.assertEqual(self.judge(id=999).status_code, 404)
        del self.s3.objects[self.key]
        self.assertEqual(self.judge().status_code, 404)  # the recording is gone
        self.client.force_authenticate(User.objects.create_user("stu", password="x"))
        self.assertEqual(self.judge().status_code, 403)


class FakeRedis(dict):
    def set(self, key, value, ex=None):
        self[key] = value


class ShadowingQuestionTakeTests(TestCase):
    """A Speaking question's checked takes are kept, listed and judged (Shadowing Quiz Questions
    Recordings)."""

    def setUp(self):
        from django.test import override_settings
        from api import phonics_views
        from api.models import Category, Level, Question, Quiz, Unit

        fake = override_settings(R_CONN=FakeRedis())
        fake.enable()
        self.addCleanup(fake.disable)
        self.s3 = FakeS3()
        presigner = MagicMock(generate_presigned_url=lambda op, Params, ExpiresIn: f"https://s3/{Params['Key']}")
        evaluation = {
            "summary": {"overall_score_pct": 80, "pronunciation_score_pct": 80, "heard_transcript": "MAKE IT"},
            "word_stress_check": {"pitch_direction_score_pct": 72},
            "stage4_pronunciation": {"recorded_links": [{"pair": "make_it", "is_linked": True}]},
        }
        for target, name, value in ((phonics_views, "_s3", MagicMock(return_value=self.s3)),
                                    (phonics_views, "_presigner", MagicMock(return_value=presigner)),
                                    (shadowing_views, "_evaluate", MagicMock(return_value=(evaluation, None)))):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.client = APIClient()
        self.teacher = User.objects.create_user("t", password="x", is_staff=True)
        self.student = User.objects.create_user("stu", password="x")
        category = Category.objects.create(
            name="c", category_number=1, level=Level.objects.create(name="l", level_number=1))
        unit = Unit.objects.create(name="u", unit_number=1, category=category)
        quiz = Quiz.objects.create(name="q", quiz_number=1, unit=unit)
        self.question = Question.objects.create(quiz=quiz, question_number=1, format=14, content="Make it.",
                                                answer_key="Make it.", scoring_options={"targeted_words": "make"})

    def check_take(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.force_authenticate(self.student)
        res = self.client.post("/api/shadowing/assess_question/", {
            "question_id": self.question.id,
            "recorded_file": SimpleUploadedFile("r.wav", b"RIFF", "audio/wav")}, format="multipart")
        self.assertEqual(res.status_code, 200)
        self.client.force_authenticate(self.teacher)
        return res.json()["question_take"]

    def test_kept_listed_and_judged(self):
        take = self.check_take()
        wav = [k for k in self.s3.objects if k.endswith(".wav")]
        self.assertEqual(len(wav), 1)
        self.assertTrue(wav[0].startswith(f"{shadowing_views.STUDENT_SHADOWING_QUESTION_RECORDINGS_PREFIX}{self.question.id}/"))
        record = json.loads(self.s3.objects[wav[0][:-4] + ".json"])
        self.assertEqual((record["format"], record["melody_score_pct"], record["pct"], record["passed"]),
                         (14, 72, take["pct"], take["passed"]))
        self.assertEqual(record["words_link_assessment"], "make_it: linked")
        self.assertNotIn("token", json.dumps(record))

        listed = self.client.get("/api/shadowing/question_takes/").json()
        self.assertEqual(len(listed["takes"]), 1)
        key = listed["takes"][0]["key"]
        self.assertEqual(listed["questions"], [{"id": self.question.id, "content": "Make it."}])

        res = self.client.post("/api/shadowing/judge_question_take/", {
            "key": key, "melody": False, "links": [{"pair": "make_it", "linked": True}], "comment": "flat"},
            format="json")
        self.assertEqual(res.status_code, 200)
        judged = self.client.get("/api/shadowing/question_takes/").json()["takes"][0]["judgement"]
        self.assertEqual((judged["melody"], judged["links"], judged["comment"]),
                         (False, [{"pair": "make_it", "linked": True}], "flat"))

    def test_judging_needs_a_teacher_and_good_input(self):
        self.check_take()
        key = self.client.get("/api/shadowing/question_takes/").json()["takes"][0]["key"]
        for data in ({"key": key, "melody": "yes", "links": []}, {"key": "elsewhere/x", "melody": None, "links": []}):
            self.assertEqual(self.client.post("/api/shadowing/judge_question_take/", data, format="json").status_code, 400)
        self.client.force_authenticate(self.student)
        self.assertEqual(self.client.get("/api/shadowing/question_takes/").status_code, 403)
        self.assertEqual(self.client.post("/api/shadowing/judge_question_take/",
                                          {"key": key, "melody": None, "links": []}, format="json").status_code, 403)

    def test_shadowing_is_a_speaking_flag_or_an_older_format_9(self):
        from types import SimpleNamespace as Q
        is_sh = shadowing_views.is_shadowing_question
        self.assertTrue(is_sh(Q(format=9, scoring_options=None)))
        self.assertTrue(is_sh(Q(format=14, scoring_options={"shadowing": True})))
        self.assertFalse(is_sh(Q(format=14, scoring_options={"shadowing": False})))
        self.assertFalse(is_sh(Q(format=14, scoring_options=None)))

    def test_a_shadowing_speaking_question_needs_its_audio(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.force_authenticate(self.student)
        post = lambda: self.client.post("/api/shadowing/assess_question/", {  # noqa: E731
            "question_id": self.question.id,
            "recorded_file": SimpleUploadedFile("r.wav", b"RIFF", "audio/wav")}, format="multipart")
        self.assertEqual(post().status_code, 200)  # plain Speaking: no audio is fine without stress words
        self.question.scoring_options = {"targeted_words": "make", "shadowing": True}
        self.question.save()
        res = post()
        self.assertEqual(res.status_code, 400)
        self.assertIn("no audio to repeat", res.json()["error"])

    def test_vietnamese_codes_only_for_shadowing(self):
        codes = (["make"], {"make": "mếch"})
        self.client.force_authenticate(self.student)
        with patch.object(shadowing_views, "_sentence_viet_words", return_value=codes[0]), \
                patch.object(shadowing_views, "_sentence_viet", return_value=codes[1]):
            url = f"/api/shadowing/question_viet/{self.question.id}/"
            self.assertEqual(self.client.get(url).json(), {"sentence_viet_words": [], "sentence_viet": {}})
            self.question.scoring_options = {"targeted_words": "make", "shadowing": True}
            self.question.save()
            self.assertEqual(self.client.get(url).json()["sentence_viet_words"], ["make"])
            self.question.format, self.question.scoring_options = 9, {"targeted_words": "make"}
            self.question.save()
            self.assertEqual(self.client.get(url).json()["sentence_viet"], {"make": "mếch"})
