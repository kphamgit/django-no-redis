"""Deleting kept takes from the teacher app: Phonics questions, live Phonics, Shadowing questions."""

from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from api import phonics_views, shadowing_views
from api.test_phonics_question import FakeS3

SOURCES = [
    ("/api/phonics/delete_question_takes/", phonics_views.STUDENT_PHONICS_QUESTION_RECORDINGS_PREFIX + "201/20261210-090000-minh-passed-abc123"),
    ("/api/phonics/delete_live_takes/", phonics_views.STUDENT_RECORDINGS_PREFIX + "abc123/lan_attempt1"),
    ("/api/shadowing/delete_question_takes/", shadowing_views.STUDENT_SHADOWING_QUESTION_RECORDINGS_PREFIX + "301/20261210-090000-bao-failed-def456"),
]


class DeleteTakesTests(TestCase):
    def setUp(self):
        self.s3 = FakeS3()
        for module in (phonics_views, shadowing_views):
            p = patch.object(module, "_s3", return_value=self.s3)
            p.start()
            self.addCleanup(p.stop)
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_user("t", password="x", is_staff=True))

    def put_take(self, base, judged=True):
        for ext in (".wav", ".json") + ((".judgement.json",) if judged else ()):
            self.s3.put_object(Bucket="b", Key=base + ext, Body=b"x")

    def test_deletes_the_recording_result_and_verdict(self):
        for url, base in SOURCES:
            with self.subTest(url):
                self.put_take(base)
                other = base[:-1] + "Z"
                self.put_take(other)
                res = self.client.post(url, {"keys": [base, base]}, format="json")
                self.assertEqual(res.status_code, 200)
                self.assertEqual(res.json(), {"deleted": [base], "failed": []})
                self.assertFalse([k for k in self.s3.objects if k.startswith(base + ".")])
                self.assertIn(other + ".wav", self.s3.objects)  # only what was asked

    def test_a_refused_recording_keeps_the_whole_take(self):
        url, base = SOURCES[0]
        self.put_take(base)
        self.s3.refuse_delete.add(base + ".wav")
        res = self.client.post(url, {"keys": [base]}, format="json")
        self.assertEqual(res.json(), {"deleted": [], "failed": [base]})
        self.assertEqual(len([k for k in self.s3.objects if k.startswith(base)]), 3)

    def test_a_refused_verdict_still_deletes_the_take(self):
        url, base = SOURCES[1]
        self.put_take(base)
        self.s3.refuse_delete.add(base + ".judgement.json")
        res = self.client.post(url, {"keys": [base]}, format="json")
        self.assertEqual(res.json(), {"deleted": [base], "failed": []})
        self.assertEqual([k for k in self.s3.objects if k.startswith(base)], [base + ".judgement.json"])

    def test_gone_takes_count_as_deleted(self):
        url, base = SOURCES[2]
        res = self.client.post(url, {"keys": [base]}, format="json")
        self.assertEqual(res.json(), {"deleted": [base], "failed": []})

    def test_refuses_other_folders_and_bad_keys(self):
        url, base = SOURCES[0]
        live = SOURCES[1][1]
        for keys in ([live], [base + ".wav"], [base + ".json"], [phonics_views.STUDENT_PHONICS_QUESTION_RECORDINGS_PREFIX],
                     [phonics_views.STUDENT_PHONICS_QUESTION_RECORDINGS_PREFIX + "../x"], [], "abc", [1],
                     [base] * (phonics_views.DELETE_TAKES_MAX + 1)):
            with self.subTest(keys=str(keys)[:60]):
                self.put_take(live)
                res = self.client.post(url, {"keys": keys}, format="json")
                self.assertEqual(res.status_code, 400)
                self.assertIn(live + ".wav", self.s3.objects)

    def test_teachers_only(self):
        url, base = SOURCES[0]
        self.put_take(base)
        self.client.force_authenticate(User.objects.create_user("stu", password="x"))
        for url, base in SOURCES:
            self.assertEqual(self.client.post(url, {"keys": [base]}, format="json").status_code, 403)
        self.assertIn(SOURCES[0][1] + ".wav", self.s3.objects)
