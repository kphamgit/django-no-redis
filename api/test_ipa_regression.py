"""The teacher's saved IPA tests: saving one (ipa_views.ipa_save_test) and running them again
(manage.py ipa_regression)."""

import io
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APIRequestFactory, force_authenticate

from api import ipa_views, phonics_views
from api.test_phonics_question import FakeS3


def _reply(*scores, target_sound=None):
    """An IPA reply with these item scores (None: not heard; "p": practice, scored 50)."""
    occurrences = []
    for i, sc in enumerate(scores, start=1):
        occurrences.append({"index": i, "target": f"item{i}", "score": 50.0 if sc == "p" else (sc or 0.0),
                            "missing": sc is None, "counts": sc != "p"})
    return {"overall_score": 80.0, "grade": "Good", "occurrences": occurrences, "feedback": [],
            "target_sound": target_sound}


@override_settings(AWS_STORAGE_BUCKET_NAME="bucket")
class IpaSaveTestTests(SimpleTestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        User = get_user_model()
        self.teacher = User(username="teacher", is_active=True, is_staff=True)
        self.student = User(username="student1", is_active=True)
        self.s3 = FakeS3()
        p = patch.object(ipa_views, "_s3", return_value=self.s3)
        p.start()
        self.addCleanup(p.stop)

    def _save(self, user, **fields):
        data = {"recorded_file": SimpleUploadedFile("r.wav", b"RIFFfake", content_type="audio/wav"),
                "target": "shɪp, sheep", "result": json.dumps(_reply(90, 60)), **fields}
        req = self.factory.post("/api/ipa/save_test/", data, format="multipart")
        force_authenticate(req, user=user)
        return ipa_views.ipa_save_test(req)

    def test_saves_the_recording_and_what_the_app_said(self):
        expected = [{"index": 1, "said_correctly": True}, {"index": 2, "said_correctly": False},
                    {"index": 3, "said_correctly": None}]
        res = self._save(self.teacher, target_sound="iː", expected=json.dumps(expected), note="a short ee on purpose")
        self.assertEqual(res.status_code, 200)
        body = json.loads(res.content)
        key = body["key"]
        self.assertIn("audios/teacher_ipa_tests/", key)
        self.assertEqual((body["recording"], body["record"]), (f"{key}.wav", f"{key}.json"))
        self.assertEqual(body["expected_count"], 2)
        self.assertTrue(body["bucket"])
        self.assertEqual(self.s3.objects[f"{key}.wav"], b"RIFFfake")
        record = json.loads(self.s3.objects[f"{key}.json"])
        self.assertEqual(record["target"], "shɪp, sheep")
        self.assertEqual(record["target_sound"], "iː")
        self.assertEqual(record["expected"], expected[:2])  # unanswered items aren't kept
        self.assertEqual(record["note"], "a short ee on purpose")
        self.assertEqual(record["result"]["occurrences"][1]["score"], 60)
        self.assertEqual(record["saved_by"], "teacher")

    def test_teachers_only_and_bad_input_refused(self):
        self.assertEqual(self._save(self.student).status_code, 403)
        self.assertEqual(self._save(self.teacher, result="not json").status_code, 400)
        self.assertEqual(self._save(self.teacher, result=json.dumps({"x": 1})).status_code, 400)
        self.assertEqual(self._save(self.teacher, target="").status_code, 400)
        self.assertEqual(self.s3.objects, {})


@override_settings(AWS_STORAGE_BUCKET_NAME="bucket")
class IpaRegressionCommandTests(SimpleTestCase):
    def setUp(self):
        self.s3 = FakeS3()
        self.archive = Path(tempfile.mkdtemp())
        p = patch.object(phonics_views, "_s3", return_value=self.s3)
        p.start()
        self.addCleanup(p.stop)
        record = {"target": "shɪp, sheep, tea", "target_sound": "iː", "note": "ee test",
                  "expected": [{"index": 2, "said_correctly": True}, {"index": 3, "said_correctly": True}],
                  "result": _reply("p", 85, 60, target_sound="iː")}
        self.s3.put_object(Bucket="bucket", Key="dev/audios/teacher_ipa_tests/20261218-101500-abc123.wav", Body=b"RIFF1")
        self.s3.put_object(Bucket="bucket", Key="dev/audios/teacher_ipa_tests/20261218-101500-abc123.json",
                           Body=json.dumps(record).encode())

    def _run(self, *args, now=None):
        out = io.StringIO()
        reply = now or _reply("p", 65, 75, target_sound="iː")
        with patch.object(phonics_views, "_analyser", return_value=(reply, None)) as analyser:
            call_command("ipa_regression", "--root", "dev/", "--archive", str(self.archive), *args, stdout=out)
        return out.getvalue(), analyser

    def test_copies_rescores_and_reports_what_changed(self):
        report, analyser = self._run()
        folder = self.archive / "dev" / "ipa_tests"
        self.assertEqual((folder / "20261218-101500-abc123.wav").read_bytes(), b"RIFF1")
        self.assertIn("IPA tests in S3 (dev/): 1, 1 new copied", report)
        # scored with what was saved
        self.assertEqual(analyser.call_args.kwargs["data"], {"target": "shɪp, sheep, tea", "target_sound": "iː"})
        self.assertEqual(analyser.call_args.args[1], "/api/v1/phonics/ipa/score")
        self.assertNotIn("#1", report)  # practice: left out
        self.assertIn("pass/fail changed: 2", report)
        self.assertIn('#2 "item2":  85.0 ✓ →  65.0 ✗', report)
        self.assertIn("agrees with how you said it: then 1 of 2, now 1 of 2", report)
        self.assertIn("APP DISAGREES", report)

        # Already copied: not copied again, and --no-fetch doesn't read S3.
        self.assertIn("1, 0 new copied", self._run()[0])
        self.s3.objects.clear()
        self.assertIn("pass/fail changed: 2", self._run("--no-fetch")[0])

    def test_a_test_that_cant_be_scored_is_reported(self):
        out = io.StringIO()
        error = phonics_views.JsonResponse({"error": "Can't reach the phonics assessment server."}, status=502)
        with patch.object(phonics_views, "_analyser", return_value=(None, error)):
            call_command("ipa_regression", "--root", "dev/", "--archive", str(self.archive), stdout=out)
        self.assertIn("couldn't be scored", out.getvalue())
        self.assertIn("Can't reach the phonics assessment server.", out.getvalue())

