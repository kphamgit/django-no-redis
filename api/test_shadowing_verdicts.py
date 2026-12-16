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
