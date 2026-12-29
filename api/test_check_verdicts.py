"""manage.py check_verdicts: collecting judged takes from S3 into the archive, comparing the app's
checks with the teacher's verdicts, rescoring, and the live Shadowing take's .json."""

import json
import tempfile
from datetime import datetime, timezone as dt_timezone
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase

from api import phonics_views, shadowing_views
from api.management.commands import check_verdicts as cv
from api.test_phonics_question import FakeS3

ROOT = settings.SHADOWING_S3_ROOT


def put_json(s3, key, data):
    s3.put_object(Bucket="b", Key=key, Body=json.dumps(data).encode())


class CheckVerdictsTests(TestCase):
    def setUp(self):
        self.s3 = FakeS3()
        for module in (phonics_views, shadowing_views):
            p = patch.object(module, "_s3", return_value=self.s3)
            p.start()
            self.addCleanup(p.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Path(tmp.name)

        # A Phonics quiz take: "is" passed (the teacher says wrong), "zoo" failed (the teacher agrees).
        q = f"{ROOT}audios/student_phonics_question_recordings/201/20261210-090000-minh-passed-abc123"
        self.s3.put_object(Bucket="b", Key=q + ".wav", Body=b"wav-q")
        put_json(self.s3, q + ".json", {
            "student": {"username": "minh"}, "content": "z, is, zoo", "target_sound": "z",
            "result": {"items": [
                {"index": 1, "target": "z", "counts": False, "passed": True},
                {"index": 2, "target": "is", "counts": True, "passed": True, "heard_phonemes": ["ɪ", "s"]},
                {"index": 3, "target": "zoo", "counts": True, "passed": False, "heard_phonemes": ["s", "u"]},
            ]}})
        put_json(self.s3, q + ".judgement.json", {"words": [
            {"index": 2, "said_correctly": False, "heard": "iss"},
            {"index": 3, "said_correctly": False, "heard": ""}], "comment": ""})

        # A live Phonics take ("z, z, ease"): the app says right, wrong, not heard; the teacher all right.
        lp = f"{ROOT}audios/student_phonics_recordings/abc123/lan_attempt1"
        self.s3.put_object(Bucket="b", Key=lp + ".wav", Body=b"wav-lp")
        put_json(self.s3, lp + ".json", {
            "user_name": "lan", "exercise": {"letters": ["z", "z", "ease"], "voices": ["voiced_english"] * 3},
            "score": {"overall_score": 60, "grade": "Fair", "sounds": [
                {"target": "Z", "score": 92, "grade": "Excellent", "missing": False},
                {"target": "Z", "score": 40, "grade": "Poor", "missing": False},
                {"target": "EASE", "score": None, "grade": "", "missing": True}]}})
        put_json(self.s3, lp + ".judgement.json", {"words": [
            {"index": i, "said_correctly": True, "heard": ""} for i in (1, 2, 3)], "comment": "fine"})
        # An older live Phonics take: judged, but its result wasn't kept.
        self.s3.put_object(Bucket="b", Key=f"{ROOT}audios/student_phonics_recordings/old/an_attempt1.wav", Body=b"x")
        put_json(self.s3, f"{ROOT}audios/student_phonics_recordings/old/an_attempt1.judgement.json",
                 {"words": [{"index": 1, "said_correctly": True, "heard": ""}], "comment": ""})
        # Not judged: never copied.
        self.s3.put_object(Bucket="b", Key=f"{ROOT}audios/student_phonics_recordings/abc123/bao_attempt1.wav", Body=b"y")

        # A live Shadowing take: melody 72% (good), make_it linked; the teacher: melody not good.
        self.ref = f"{ROOT}audios/shadowing_reference_sentences/ref1.mp3"
        self.s3.put_object(Bucket="b", Key=self.ref, Body=b"ref")
        ls = f"{ROOT}audios/live_students_shadowing_recordings/sh1/minh_attempt2"
        self.s3.put_object(Bucket="b", Key=ls + ".wav", Body=b"wav-ls")
        put_json(self.s3, ls + ".json", {
            "user_name": "minh", "sentence": "Make it a good one.", "reference_s3_key": self.ref,
            "options": {"targeted_words": "make it"}, "melody_score_pct": 72,
            "words_link_assessment": "1 / 1 targeted links linked\nmake_it: linked"})
        put_json(self.s3, ls + ".judgement.json",
                 {"melody": False, "links": [{"pair": "make_it", "linked": True}], "comment": "flat"})

    def run_command(self, *args):
        out = StringIO()
        call_command("check_verdicts", "--root", ROOT, "--archive", str(self.archive), *args, stdout=out, stderr=StringIO())
        return out.getvalue()

    def test_collects_and_compares(self):
        out = self.run_command()
        base = self.archive / (ROOT.rstrip("/") or "production")
        self.assertTrue((base / "phonics_questions/201/20261210-090000-minh-passed-abc123.wav").exists())
        self.assertTrue((base / "live_phonics/abc123/lan_attempt1.judgement.json").exists())
        self.assertFalse((base / "live_phonics/abc123/bao_attempt1.wav").exists())  # not judged
        self.assertTrue((base / "references" / self.ref).exists())
        # Phonics questions: "is" disagrees, "zoo" agrees (the practice "z" isn't a check).
        self.assertRegex(out, r"Phonics quiz questions\s+1\s+2\s+1 of 2 \(50%\)")
        # Live Phonics: 1 of 3 (the old take has no result).
        self.assertRegex(out, r"Live Phonics\s+1\s+3\s+1 of 3 \(33%\)")
        self.assertRegex(out, r"Live Shadowing\s+1\s+2\s+1 of 2 \(50%\)")
        self.assertRegex(out, r"All\s+3\s+7\s+3 of 7 \(43%\)")
        self.assertIn('#2 "is": you said wrong, the app right (heard /ɪ s/)', out)
        self.assertIn('#2 "z": you said right, the app wrong (40 (Poor))', out)
        self.assertIn("melody: you said wrong, the app right (72%)", out)
        self.assertIn("comment: flat", out)
        self.assertIn('you heard iss', out)
        self.assertIn("an_attempt1: the app's result wasn't kept", out)
        history = (base / "history.jsonl").read_text().splitlines()
        self.assertEqual(len(history), 1)
        self.assertEqual(json.loads(history[0])["sources"]["live_phonics"]["then"], {"agreed": 1, "checks": 3})

    def test_archive_outlives_s3_and_picks_up_changed_verdicts(self):
        self.run_command()
        key = f"{ROOT}audios/student_phonics_recordings/abc123/lan_attempt1.judgement.json"
        put_json(self.s3, key, {"words": [{"index": 2, "said_correctly": False, "heard": ""}], "comment": ""})
        self.s3.saved[key] = datetime(2026, 12, 2, tzinfo=dt_timezone.utc)  # judged again
        out = self.run_command()
        self.assertIn("1 verdicts updated", out)
        self.assertRegex(out, r"Live Phonics\s+1\s+1\s+1 of 1")
        self.s3.objects.clear()  # S3's rule deleted everything
        self.s3.saved.clear()
        out = self.run_command()
        self.assertRegex(out, r"All\s+3\s+5\s+")
        self.assertIn("Runs (newest last)", out)
        self.assertEqual(out.count("as scored:"), 3)

    def test_rescore(self):
        calls = []

        def analyser(method, path, data=None, files=None):
            calls.append((path, data))
            if path == "/api/v1/phonics/score-question":
                return {"items": [{"index": 2, "target": "is", "counts": True, "passed": False, "heard_phonemes": ["ɪ", "s"]},
                                  {"index": 3, "target": "zoo", "counts": True, "passed": False}]}, None
            return {"overall_score": 90, "occurrences": [
                {"target": "Z", "score": 95}, {"target": "Z", "score": 80}, {"target": "EASE", "score": 75}]}, None

        evaluation = {"word_stress_check": {"pitch_direction_score_pct": 30},
                      "stage4_pronunciation": {"recorded_links": [{"pair": "make_it", "is_linked": True}]}}
        with patch.object(phonics_views, "_analyser", side_effect=analyser), \
                patch.object(shadowing_views, "_evaluate", return_value=(evaluation, None)) as evaluate:
            out = self.run_command("--rescore")
        self.assertIn(("/api/v1/phonics/score-question", {"target": "z, is, zoo", "target_sound": "z"}), calls)
        self.assertIn(("/api/v1/phonics/score-repeat", {"target": "z, z, ease"}), calls)
        sentence, options, reference, name, audio = evaluate.call_args.args
        self.assertEqual((sentence, reference, name, audio), ("Make it a good one.", b"ref", "reference.mp3", b"wav-ls"))
        self.assertRegex(out, r"All\s+3\s+7\s+3 of 7 \(43%\)\s+7 of 7 \(100%\)")
        self.assertIn("Disagreements (as rescored now): 0", out)
        self.assertIn("4 checks now agree that didn't, 0 no longer agree", out)

    def test_vietnamese_phonics_is_its_own_source(self):
        # A Vietnamese take ("tờ, bờ") next to the English ones: "t" 82 (right), "b" not heard; the
        # teacher says both were right.
        vn = f"{ROOT}audios/student_phonics_recordings/vn1/lan_attempt1"
        self.s3.put_object(Bucket="b", Key=vn + ".wav", Body=b"wav-vn")
        put_json(self.s3, vn + ".json", {
            "user_name": "lan", "attempt": 1,
            "exercise": {"letters": ["t", "b"], "voices": ["vietnamese_clipped"] * 2, "voice": "voiced_vietnamese"},
            "score": {"overall_score": 41, "grade": "Try Again", "feedback": [], "sounds": [
                {"target": "t", "score": 82, "grade": "Good", "missing": False},
                {"target": "b", "score": None, "grade": "", "missing": True}]}})
        put_json(self.s3, vn + ".judgement.json", {"words": [
            {"index": 1, "said_correctly": True, "heard": ""}, {"index": 2, "said_correctly": True, "heard": ""}], "comment": ""})
        base = self.archive / (ROOT.rstrip("/") or "production")

        calls = []

        def analyser(method, path, data=None, files=None):
            calls.append((path, data))
            return {"overall_score": 90, "occurrences": [{"target": "t", "score": 90}, {"target": "b", "score": 75}]}, None

        with patch.object(phonics_views, "_analyser", side_effect=analyser):
            out = self.run_command("--source", "live_vn_phonics", "--rescore")
        self.assertEqual(calls, [("/api/v1/phonics/score-viet-clipped", {"target": "t, b"})])
        self.assertRegex(out, r"Live VN Phonics\s+1\s+2\s+1 of 2 \(50%\)\s+2 of 2 \(100%\)")
        self.assertNotRegex(out, r"Live Phonics\s")
        self.assertTrue((base / "live_vn_phonics/vn1/lan_attempt1.wav").exists())
        self.assertFalse((base / "live_vn_phonics/abc123").exists())  # the English take isn't copied

        # All sources: each take counted once, in its own language.
        out = self.run_command()
        self.assertRegex(out, r"Live Phonics\s+1\s+3\s+1 of 3 \(33%\)")
        self.assertRegex(out, r"Live VN Phonics\s+1\s+2\s+1 of 2 \(50%\)")
        self.assertFalse((base / "live_phonics/vn1").exists())

    def test_live_ipa(self):
        # "ʃɪp, ʃiːp" with target sound iː: ʃɪp is practice, ʃiːp failed; the teacher says it was right.
        take = f"{ROOT}audios/student_ipa_recordings/ipa1/minh_attempt1"
        self.s3.put_object(Bucket="b", Key=take + ".wav", Body=b"wav-ipa")
        put_json(self.s3, take + ".json", {
            "user_name": "minh", "exercise": {"items": ["ʃɪp", "ʃiːp"], "target_sound": "iː"},
            "score": {"overall_score": 40, "grade": "Try Again", "sounds": [
                {"target": "ʃɪp", "score": 90, "grade": "Excellent", "missing": False, "counts": False},
                {"target": "ʃiːp", "score": 40, "grade": "Try Again", "missing": False, "counts": True, "passed": False}]}})
        put_json(self.s3, take + ".judgement.json", {"words": [
            {"index": 2, "said_correctly": True, "heard": ""}], "comment": ""})
        calls = []

        def analyser(method, path, data=None, files=None):
            calls.append((path, data))
            return {"overall_score": 85, "occurrences": [
                {"target": "ʃɪp", "score": 90, "counts": False},
                {"target": "ʃiːp", "score": 85, "counts": True, "passed": True}]}, None

        with patch.object(phonics_views, "_analyser", side_effect=analyser):
            out = self.run_command("--source", "live_ipa", "--rescore")
        self.assertEqual(calls, [("/api/v1/phonics/ipa/score", {"target": "ʃɪp, ʃiːp", "target_sound": "iː"})])
        self.assertRegex(out, r"Live IPA\s+1\s+1\s+0 of 1 \(0%\)\s+1 of 1 \(100%\)")
        self.assertIn("1 checks now agree that didn't, 0 no longer agree", out)

    def test_live_ipa_rescores_the_plain_ipa_when_kept(self):
        # typed with aliases ("shɪp, sheep"); the plain IPA kept with the take is what's re-scored
        take = f"{ROOT}audios/student_ipa_recordings/ipa2/minh_attempt1"
        self.s3.put_object(Bucket="b", Key=take + ".wav", Body=b"wav-ipa")
        put_json(self.s3, take + ".json", {
            "user_name": "minh",
            "exercise": {"items": ["shɪp", "sheep"], "exact_items": ["ʃ-ɪ-p", "ʃ-iː-p"], "target_sound": "iː"},
            "score": {"overall_score": 40, "grade": "Try Again", "sounds": [
                {"target": "shɪp", "score": 90, "grade": "Excellent", "missing": False, "counts": False},
                {"target": "sheep", "score": 40, "grade": "Try Again", "missing": False, "counts": True, "passed": False}]}})
        put_json(self.s3, take + ".judgement.json", {"words": [
            {"index": 2, "said_correctly": True, "heard": ""}], "comment": ""})
        calls = []

        def analyser(method, path, data=None, files=None):
            calls.append((path, data))
            return {"overall_score": 85, "occurrences": [
                {"target": "ʃ-ɪ-p", "score": 90, "counts": False},
                {"target": "ʃ-iː-p", "score": 85, "counts": True, "passed": True}]}, None

        with patch.object(phonics_views, "_analyser", side_effect=analyser):
            self.run_command("--source", "live_ipa", "--rescore")
        self.assertEqual(calls, [("/api/v1/phonics/ipa/score", {"target": "ʃ-ɪ-p, ʃ-iː-p", "target_sound": "iː"})])

    def test_slow_speaking_questions(self):
        # "He is happy" (target /z/): "is" passed, he|is separated, is|happy the app couldn't tell. The
        # teacher: "is" said wrong, he|is linked, is|happy separated.
        take = f"{ROOT}audios/student_slow_speaking_question_recordings/301/20261225-100000-minh-passed-aaa111"
        self.s3.put_object(Bucket="b", Key=take + ".wav", Body=b"wav-ss")
        put_json(self.s3, take + ".json", {
            "student": {"username": "minh"}, "content": "He is happy.", "target_sound": "z",
            "result": {"passed": True, "items": [
                {"index": 1, "target": "he", "counts": False, "passed": True},
                {"index": 2, "target": "is", "counts": True, "passed": True, "target_heard": "z"},
                {"index": 3, "target": "happy", "counts": False, "passed": True}],
                "breaks": [
                    {"index": 0, "word1": "he", "word2": "is", "verdict": "separated", "break_ms": 310},
                    {"index": 1, "word1": "is", "word2": "happy", "verdict": None, "break_ms": None}]}})
        put_json(self.s3, take + ".judgement.json", {
            "words": [{"index": 2, "said_correctly": False, "heard": "ɪs"}],
            "breaks": [{"index": 0, "separated": False}, {"index": 1, "separated": True}], "comment": "too fast"})
        calls = []

        def analyser(method, path, data=None, files=None):
            calls.append((path, data, files["audio"][1]))
            return {"passed": False, "items": [
                {"index": 2, "target": "is", "counts": True, "passed": False, "target_heard": "s"}],
                "breaks": [{"index": 0, "word1": "he", "word2": "is", "verdict": "joined", "break_ms": 20},
                           {"index": 1, "word1": "is", "word2": "happy", "verdict": "separated", "break_ms": 280}]}, None

        out = self.run_command("--source", "slow_speaking_questions")
        # As scored: "is" and he|is disagree; is|happy wasn't checked by the app.
        self.assertRegex(out, r"Slow Speaking quiz questions\s+1\s+3\s+0 of 2 \(0%\)")
        self.assertIn('#2 "is": you said wrong, the app right (heard /z/)', out)
        self.assertIn('break "he | is": you said wrong, the app right (separated, 310 ms)', out)
        self.assertIn('you heard ɪs; too fast', out)
        with patch.object(phonics_views, "_analyser", side_effect=analyser):
            out = self.run_command("--source", "slow_speaking_questions", "--no-fetch", "--rescore")
        self.assertEqual(calls, [("/api/v1/slow-speaking/score", {"sentence": "He is happy.", "target_sound": "z"}, b"wav-ss")])
        self.assertRegex(out, r"Slow Speaking quiz questions\s+1\s+3\s+0 of 2 \(0%\)\s+3 of 3 \(100%\)")
        self.assertIn("2 checks now agree that didn't, 0 no longer agree", out)

    def test_slow_speaking_question_counts_only_its_target_breaks(self):
        # Saved with one target break, is|happy: he|is is practice for the app and for the teacher.
        take = f"{ROOT}audios/student_slow_speaking_question_recordings/302/20261226-100000-minh-passed-bbb222"
        self.s3.put_object(Bucket="b", Key=take + ".wav", Body=b"wav-ss2")
        put_json(self.s3, take + ".json", {
            "student": {"username": "minh"}, "content": "He is happy.", "target_sound": "z",
            "scoring_options": {"target_sound": "z", "target_breaks": [1]},
            "result": {"passed": True, "items": [{"index": 2, "target": "is", "counts": True, "passed": True}],
                       "breaks": [{"index": 0, "word1": "he", "word2": "is", "verdict": "joined", "counts": False},
                                  {"index": 1, "word1": "is", "word2": "happy", "verdict": "separated", "counts": True}]}})
        put_json(self.s3, take + ".judgement.json", {
            "words": [{"index": 2, "said_correctly": True, "heard": ""}],
            "breaks": [{"index": 0, "separated": True}, {"index": 1, "separated": True}], "comment": ""})
        calls = []

        def analyser(method, path, data=None, files=None):
            calls.append(data)
            return {"passed": True, "items": [{"index": 2, "target": "is", "counts": True, "passed": True}],
                    "breaks": [{"index": 1, "word1": "is", "word2": "happy", "verdict": "separated", "counts": True}]}, None

        with patch.object(phonics_views, "_analyser", side_effect=analyser):
            out = self.run_command("--source", "slow_speaking_questions", "--rescore")
        self.assertEqual(calls, [{"sentence": "He is happy.", "target_sound": "z", "target_breaks": "1"}])
        self.assertRegex(out, r"Slow Speaking quiz questions\s+1\s+2\s+2 of 2 \(100%\)")
        self.assertNotIn('break "he | is"', out)

    def test_live_slow_speaking(self):
        # A live take of "He is happy" (/z/): its summary has no indexes. "is" failed (heard /s/), he|is
        # linked; the teacher: "is" right, he|is linked, is|happy separated (the app couldn't tell).
        take = f"{ROOT}audios/student_slow_speaking_recordings/ex9/lan_attempt2"
        self.s3.put_object(Bucket="b", Key=take + ".wav", Body=b"wav-live-ss")
        put_json(self.s3, take + ".json", {
            "kind": "slow_speaking", "user_name": "lan", "exercise_id": "ex9", "attempt": 2,
            "exercise": {"sentence": "He is happy", "words": ["He", "is", "happy"], "target_sound": "z"},
            "score": {"passed": False, "words": [
                {"target": "he", "counts": False, "passed": True, "missing": False},
                {"target": "is", "counts": True, "passed": False, "missing": False, "target_heard": "s"},
                {"target": "happy", "counts": False, "passed": True, "missing": False}],
                "breaks": [{"pair": "he_is", "verdict": "joined", "break_ms": 15},
                           {"pair": "is_happy", "verdict": None, "break_ms": None}]}})
        put_json(self.s3, take + ".judgement.json", {
            "words": [{"index": 2, "said_correctly": True, "heard": ""}],
            "breaks": [{"index": 0, "separated": False}, {"index": 1, "separated": True}], "comment": ""})
        # Handed in without a score: only its breaks can be judged.
        bare = f"{ROOT}audios/student_slow_speaking_recordings/ex9/bao_attempt1"
        self.s3.put_object(Bucket="b", Key=bare + ".wav", Body=b"wav-bare")
        put_json(self.s3, bare + ".json", {"user_name": "bao", "exercise": {
            "sentence": "He is happy", "words": ["He", "is", "happy"], "target_sound": "z"}, "score": None})
        put_json(self.s3, bare + ".judgement.json", {"words": [], "breaks": [{"index": 0, "separated": True}], "comment": ""})
        calls = []

        def analyser(method, path, data=None, files=None):
            calls.append((path, data))
            return {"passed": True, "items": [
                {"index": 2, "target": "is", "counts": True, "passed": True, "target_heard": "z"}],
                "breaks": [{"index": 0, "word1": "he", "word2": "is", "verdict": "joined", "break_ms": 15},
                           {"index": 1, "word1": "is", "word2": "happy", "verdict": "separated", "break_ms": 290}]}, None

        out = self.run_command("--source", "live_slow_speaking")
        self.assertRegex(out, r"Live Slow Speaking\s+2\s+4\s+1 of 2 \(50%\)")
        self.assertIn('#2 "is": you said right, the app wrong (heard /s/)', out)
        with patch.object(phonics_views, "_analyser", side_effect=analyser):
            out = self.run_command("--source", "live_slow_speaking", "--no-fetch", "--rescore")
        self.assertEqual(calls, [("/api/v1/slow-speaking/score", {"sentence": "He is happy", "target_sound": "z"})] * 2)
        self.assertRegex(out, r"Live Slow Speaking\s+2\s+4\s+1 of 2 \(50%\)\s+3 of 4 \(75%\)")
        # bao's he|is: the teacher heard a pause, the rescored app a link.
        self.assertIn('break "he | is": you said right, the app wrong (joined, 15 ms)', out)

    def test_live_slow_speaking_counts_only_the_target_breaks(self):
        # Sent with one target break, is|happy: he|is was measured (joined) but is practice, and the
        # teacher's verdict on it isn't a check either.
        take = f"{ROOT}audios/student_slow_speaking_recordings/ex8/lan_attempt1"
        self.s3.put_object(Bucket="b", Key=take + ".wav", Body=b"wav-target")
        exercise = {"sentence": "He is happy", "words": ["He", "is", "happy"], "target_sound": "z", "target_breaks": [1]}
        put_json(self.s3, take + ".json", {
            "kind": "slow_speaking", "user_name": "lan", "exercise_id": "ex8", "attempt": 1, "exercise": exercise,
            "score": {"passed": True, "words": [
                {"target": "he", "counts": False, "passed": True, "missing": False},
                {"target": "is", "counts": True, "passed": True, "missing": False, "target_heard": "z"},
                {"target": "happy", "counts": False, "passed": True, "missing": False}],
                "breaks": [{"pair": "he_is", "verdict": "joined", "break_ms": 0, "counts": False},
                           {"pair": "is_happy", "verdict": "separated", "break_ms": 250, "counts": True}]}})
        put_json(self.s3, take + ".judgement.json", {
            "words": [{"index": 2, "said_correctly": True, "heard": ""}],
            "breaks": [{"index": 0, "separated": True}, {"index": 1, "separated": True}], "comment": ""})
        calls = []

        def analyser(method, path, data=None, files=None):
            calls.append(data)
            return {"passed": True, "items": [{"index": 2, "target": "is", "counts": True, "passed": True}],
                    "breaks": [{"index": 0, "word1": "he", "word2": "is", "verdict": "joined", "counts": False},
                               {"index": 1, "word1": "is", "word2": "happy", "verdict": "separated", "counts": True}]}, None

        with patch.object(phonics_views, "_analyser", side_effect=analyser):
            out = self.run_command("--source", "live_slow_speaking", "--rescore")
        self.assertEqual(calls, [{"sentence": "He is happy", "target_sound": "z", "target_breaks": "1"}])
        self.assertRegex(out, r"Live Slow Speaking\s+1\s+2\s+2 of 2 \(100%\)\s+2 of 2 \(100%\)")
        self.assertNotIn('break "he | is"', out)

    def test_live_phonics_request_matches_the_student_app(self):
        req = cv.live_phonics_request
        self.assertEqual(req({"letters": ["ease", "easy"], "voice": "voiced_english"}),
                         ("word_drill", {"target": "ease, easy"}))
        self.assertEqual(req({"letters": ["s", "s"], "voice": "voiceless"}), ("voiceless_repeat", {"target": "s, s"}))
        self.assertEqual(req({"letters": ["s", "s", "miss"], "voices": ["voiceless", "voiceless", "voiced_english"],
                              "voice": "voiced_english"}), ("repeat", {"target": "s-, s-, miss"}))
        self.assertEqual(req({"letters": ["easy"], "voice": "voiced_english"}), ("single", {"target": "easy", "mode": "auto"}))
        self.assertEqual(req({"letters": ["t", "b"], "voices": ["vietnamese_clipped", "vietnamese_clipped"],
                              "voice": "voiced_vietnamese"}), ("viet_clipped", {"target": "t, b"}))


class LiveShadowingRecordTests(TestCase):
    def test_save_take_keeps_its_record_next_to_the_recording(self):
        s3 = FakeS3()
        user = User.objects.create_user("minh", password="x")
        evaluation = {"summary": {"overall_score_pct": 80, "heard_transcript": "MAKE IT"},
                      "word_stress_check": {"pitch_direction_score_pct": 72},
                      "stage4_pronunciation": {"recorded_links": [{"pair": "make_it", "is_linked": True}]}}
        exercise = {"shadowing_id": "sh1", "sentence": "Make it.", "s3_key": "ref.mp3", "options": {"targeted_words": "make it"}}
        with patch.object(shadowing_views, "_s3", return_value=s3):
            take = shadowing_views._save_take(user, exercise, evaluation, b"wav", 0)
        record = json.loads(s3.objects[shadowing_views.record_key(take["recording_s3_key"])])
        self.assertEqual(record["take_id"], take["id"])
        self.assertEqual(record["melody_score_pct"], 72)
        self.assertEqual(record["reference_s3_key"], "ref.mp3")
        self.assertIn("make_it: linked", record["words_link_assessment"])
        self.assertEqual(record["evaluation"], evaluation)
