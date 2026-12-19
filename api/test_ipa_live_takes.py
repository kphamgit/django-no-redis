"""Live IPA Recordings (teacher app): listing and deleting the students' live IPA takes."""

import json
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from api import ipa_views, phonics_views
from api.test_phonics_question import FakeS3


class IpaLiveTakesTests(TestCase):
    def setUp(self):
        self.s3 = FakeS3()
        presigner = MagicMock(generate_presigned_url=lambda op, Params, ExpiresIn: f"https://s3/{Params['Key']}")
        for name, value in (("_s3", MagicMock(return_value=self.s3)), ("_presigner", MagicMock(return_value=presigner))):
            p = patch.object(phonics_views, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.client = APIClient()
        self.teacher = User.objects.create_user("t", password="x", is_staff=True)
        self.client.force_authenticate(self.teacher)
        folder = f"{ipa_views.STUDENT_IPA_RECORDINGS_PREFIX}ipa123/"
        self.s3.put_object(None, folder + "minh_attempt1.wav", b"RIFF")  # an older take: no result kept
        self.s3.put_object(None, folder + "minh_attempt2.wav", b"RIFF")
        self.s3.put_object(None, folder + "minh_attempt2.json", json.dumps({
            "user_name": "minh", "attempt": 2, "exercise": {"items": ["ʃɪp", "ʃiːp"], "target_sound": None},
            "score": {"overall_score": 80, "grade": "Good", "feedback": [], "sounds": []}}).encode())
        # A live Phonics take isn't an IPA one.
        self.s3.put_object(None, f"{phonics_views.STUDENT_RECORDINGS_PREFIX}abc/lan_attempt1.wav", b"RIFF")
        self.key = folder + "minh_attempt2"

    def test_lists_only_ipa_takes(self):
        res = self.client.get("/api/ipa/live_takes/")
        self.assertEqual(res.status_code, 200)
        takes = {t["attempt"]: t for t in res.json()["takes"]}
        self.assertEqual(sorted(takes), [1, 2])
        self.assertEqual((takes[2]["exercise_id"], takes[2]["user_name"]), ("ipa123", "minh"))
        self.assertEqual(takes[2]["record"]["exercise"]["items"], ["ʃɪp", "ʃiːp"])
        self.assertIsNone(takes[1]["record"])
        self.assertEqual(takes[2]["audio_url"], f"https://s3/{self.key}.wav")

    def test_deletes(self):
        res = self.client.post("/api/ipa/delete_live_takes/", {"keys": [self.key]}, format="json")
        self.assertEqual(res.json()["deleted"], [self.key])
        self.assertNotIn(self.key + ".wav", self.s3.objects)
        self.assertNotIn(self.key + ".json", self.s3.objects)
        # Keys outside the IPA folder are refused.
        other = f"{phonics_views.STUDENT_RECORDINGS_PREFIX}abc/lan_attempt1"
        self.assertEqual(self.client.post("/api/ipa/delete_live_takes/", {"keys": [other]}, format="json").status_code, 400)

    def test_judge(self):
        res = self.client.post("/api/ipa/judge_live_take/", {
            "key": self.key, "words": [{"index": 1, "said_correctly": True}, {"index": 2, "said_correctly": False, "heard": "ʃɪp"}],
            "comment": "short vowel"}, format="json")
        self.assertEqual(res.status_code, 200)
        judged = {t["attempt"]: t for t in self.client.get("/api/ipa/live_takes/").json()["takes"]}[2]
        self.assertEqual([w["said_correctly"] for w in judged["judgement"]["words"]], [True, False])
        self.assertEqual(judged["judgement"]["comment"], "short vowel")
        # An older take (no result kept) can't be judged; other folders are refused.
        self.assertEqual(self.client.post("/api/ipa/judge_live_take/", {
            "key": self.key.replace("attempt2", "attempt1"), "words": []}, format="json").status_code, 404)
        other = f"{phonics_views.STUDENT_RECORDINGS_PREFIX}abc/lan_attempt1"
        self.assertEqual(self.client.post("/api/ipa/judge_live_take/", {"key": other, "words": []}, format="json").status_code, 400)

    def test_teachers_only(self):
        self.client.force_authenticate(User.objects.create_user("stu", password="x"))
        self.assertEqual(self.client.get("/api/ipa/live_takes/").status_code, 403)
        self.assertEqual(self.client.post("/api/ipa/delete_live_takes/", {"keys": [self.key]}, format="json").status_code, 403)
        self.assertEqual(self.client.post("/api/ipa/judge_live_take/", {"key": self.key, "words": []}, format="json").status_code, 403)
