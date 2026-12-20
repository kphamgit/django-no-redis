"""Practices (api/practice_views.py): answered until right, each question's tries counted, kept
apart from quiz attempts; and the teacher's "Copy as practice"."""
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api.models import (Category, Level, PracticeAttempt, PracticeQuestionAttempt, Question, QuestionAttempt,
                        Quiz, QuizAttempt, Unit, VideoSegment)
from api.test_group_moves import FakeRedis


class PracticeSetup(TestCase):
    """A unit with a practice (two cloze questions and a writing one) and a student."""

    def setUp(self):
        fake = override_settings(R_CONN=FakeRedis())
        fake.enable()
        self.addCleanup(fake.disable)
        level = Level.objects.create(name="Level 1", level_number=1)
        category = Category.objects.create(name="Grammar", category_number=1, level=level)
        self.unit = Unit.objects.create(name="Unit 1", unit_number=1, category=category)
        self.practice = Quiz.objects.create(name="Be", quiz_number=1, unit=self.unit, purpose="practice")
        self.cloze = Question.objects.create(quiz=self.practice, question_number=1, format=1,
                                             content="I [am] here.", answer_key="am")
        self.cloze2 = Question.objects.create(quiz=self.practice, question_number=2, format=1,
                                              content="They [are] here.", answer_key="are")
        Question.objects.create(quiz=self.practice, question_number=3, format=13, content="Write.", answer_key="")
        self.student = User.objects.create_user("lan", password="x")
        self.client = APIClient()
        self.client.force_authenticate(self.student)

    def start(self, quiz=None):
        return self.client.post(f"/api/practices/{(quiz or self.practice).id}/start/")

    def check(self, attempt_id, question, answer):
        return self.client.post(f"/api/practice_attempts/{attempt_id}/check/",
                                {"question_id": question.id, "user_answer": answer}, format="json")



class PracticeTests(PracticeSetup):
    def test_start_gives_the_practice_questions_without_answer_keys(self):
        res = self.start()
        self.assertEqual(res.status_code, 200)
        self.assertEqual([q["id"] for q in res.data["questions"]], [self.cloze.id, self.cloze2.id])
        self.assertNotIn("answer_key", res.data["questions"][0])
        self.assertEqual(res.data["skipped"], 1)  # the writing question
        self.assertTrue(PracticeAttempt.objects.filter(id=res.data["practice_attempt_id"], user=self.student).exists())

    def test_a_quiz_is_not_a_practice(self):
        quiz = Quiz.objects.create(name="Quiz", quiz_number=2, unit=self.unit)
        self.assertEqual(self.start(quiz).status_code, 400)

    def test_tries_until_right(self):
        attempt_id = self.start().data["practice_attempt_id"]
        self.assertEqual(self.check(attempt_id, self.cloze, "is").data, {"correct": False, "tries": 1})
        self.assertEqual(self.check(attempt_id, self.cloze, "a/b").data, {"correct": False, "tries": 2})  # unreadable
        self.assertEqual(self.check(attempt_id, self.cloze, "am").data, {"correct": True, "tries": 3})
        # A second click on a solved question doesn't count.
        self.assertEqual(self.check(attempt_id, self.cloze, "am").data, {"correct": True, "tries": 3})
        self.assertEqual(self.check(attempt_id, self.cloze2, "are").data, {"correct": True, "tries": 1})

        row = PracticeQuestionAttempt.objects.get(practice_attempt_id=attempt_id, question=self.cloze)
        self.assertEqual((row.tries, row.solved, row.last_answer), (3, True, "am"))
        # Nothing in the quiz results.
        self.assertFalse(QuizAttempt.objects.exists())
        self.assertFalse(QuestionAttempt.objects.exists())

        res = self.client.post(f"/api/practice_attempts/{attempt_id}/finish/")
        self.assertEqual(res.data["questions"], [
            {"question_id": self.cloze.id, "question_number": 1, "tries": 3, "solved": True},
            {"question_id": self.cloze2.id, "question_number": 2, "tries": 1, "solved": True},
        ])
        self.assertIsNotNone(PracticeAttempt.objects.get(id=attempt_id).completed_at)

    def test_only_the_students_own_run_and_its_questions(self):
        attempt_id = self.start().data["practice_attempt_id"]
        other = Question.objects.create(quiz=Quiz.objects.create(name="Q", quiz_number=3, unit=self.unit),
                                        question_number=1, format=1, content="[x]", answer_key="x")
        self.assertEqual(self.check(attempt_id, other, "x").status_code, 404)
        writing = Question.objects.get(quiz=self.practice, format=13)
        self.assertEqual(self.check(attempt_id, writing, "x").status_code, 404)

        self.client.force_authenticate(User.objects.create_user("bao", password="x"))
        self.assertEqual(self.check(attempt_id, self.cloze, "am").status_code, 404)
        self.assertEqual(self.client.post(f"/api/practice_attempts/{attempt_id}/finish/").status_code, 404)

    def test_practice_must_be_questions_only(self):
        self.client.force_authenticate(User.objects.create_user("teacher", password="x", is_staff=True))
        res = self.client.post("/english/quizzes/", {"name": "P", "unit_id": self.unit.id, "quiz_number": 1,
                                                    "quiz_type": "video", "purpose": "practice"}, format="json")
        self.assertEqual(res.status_code, 400)
        res = self.client.post("/english/quizzes/", {"name": "P", "unit_id": self.unit.id, "quiz_number": 1,
                                                    "quiz_type": "questions_only", "purpose": "practice"}, format="json")
        self.assertEqual(res.status_code, 201)
        self.assertEqual(Quiz.objects.get(id=res.data["id"]).purpose, "practice")
        self.assertEqual(res.data["purpose"], "practice")

    def test_copy_as_practice(self):
        quiz = Quiz.objects.create(name="Video quiz", quiz_number=4, unit=self.unit, quiz_type="video",
                                   video_url="https://example.com/v", description="<p>Be</p>")
        seg1 = VideoSegment.objects.create(quiz=quiz, segment_number=1)
        seg2 = VideoSegment.objects.create(quiz=quiz, segment_number=2)
        Question.objects.create(quiz=quiz, video_segment=seg2, question_number=1, format=4, content="b", answer_key="b")
        Question.objects.create(quiz=quiz, video_segment=seg1, question_number=1, format=1, content="[a]", answer_key="a")
        Question.objects.create(quiz=quiz, video_segment=seg1, question_number=2, format=15, content="z, z, is")

        self.assertEqual(self.client.post(f"/api/quizzes/{quiz.id}/copy_as_practice/").status_code, 403)
        self.client.force_authenticate(User.objects.create_user("teacher", password="x", is_staff=True))
        res = self.client.post(f"/api/quizzes/{quiz.id}/copy_as_practice/")
        self.assertEqual(res.status_code, 201)
        self.assertEqual((res.data["copied"], res.data["skipped"], res.data["quiz_number"]), (2, 1, 5))

        practice = Quiz.objects.get(id=res.data["id"])
        self.assertEqual((practice.name, practice.purpose, practice.quiz_type, practice.unit_id, practice.description),
                         ("Video quiz (practice)", "practice", "questions_only", self.unit.id, "<p>Be</p>"))
        self.assertEqual(list(practice.questions.order_by("question_number").values_list("question_number", "content", "video_segment")),
                         [(1, "[a]", None), (2, "b", None)])
        self.assertEqual(quiz.questions.count(), 3)  # the quiz keeps its own


class ManagePracticeAttemptsTests(PracticeSetup):
    """Teacher app → Utils → Manage Practice Attempts."""

    def test_list_details_and_delete_for_teachers_only(self):
        attempt_id = self.start().data["practice_attempt_id"]
        self.check(attempt_id, self.cloze, "is")
        self.check(attempt_id, self.cloze, "am")
        self.check(attempt_id, self.cloze2, "are")
        newer = self.start().data["practice_attempt_id"]

        # A student sees none of it.
        self.assertEqual(self.client.get("/api/practice_attempts/").status_code, 403)
        self.assertEqual(self.client.get(f"/api/practice_attempts/{attempt_id}/questions/").status_code, 403)
        self.assertEqual(self.client.post("/api/practice_attempts/bulk_delete/", {"ids": [attempt_id]},
                                          format="json").status_code, 403)

        self.client.force_authenticate(User.objects.create_user("teacher", password="x", is_staff=True))
        rows = self.client.get("/api/practice_attempts/").data
        self.assertEqual([r["id"] for r in rows], [newer, attempt_id])  # newest first
        row = rows[1]
        self.assertEqual((row["quiz_name"], row["user_name"], row["questions"], row["checked"], row["solved"],
                          row["first_try"], row["total_tries"]), ("Be", "lan", 2, 2, 2, 1, 3))
        self.assertIsNone(row["completed_at"])

        details = self.client.get(f"/api/practice_attempts/{attempt_id}/questions/").data
        self.assertEqual([(d["question_number"], d["tries"], d["solved"], d["last_answer"]) for d in details],
                         [(1, 2, True, "am"), (2, 1, True, "are")])

        res = self.client.post("/api/practice_attempts/bulk_delete/", {"ids": [attempt_id, 999999]}, format="json")
        self.assertEqual(res.data["deleted"], [attempt_id])
        self.assertEqual(list(PracticeAttempt.objects.values_list("id", flat=True)), [newer])
        self.assertFalse(PracticeQuestionAttempt.objects.filter(practice_attempt_id=attempt_id).exists())

    def test_quiz_attempts_are_for_teachers_only_newest_first(self):
        old = QuizAttempt.objects.create(quiz=self.practice, user_name="lan")
        new = QuizAttempt.objects.create(quiz=self.practice, user_name="lan")
        self.assertEqual(self.client.get("/english/quiz_attempts/").status_code, 403)
        self.assertEqual(self.client.get(f"/english/quiz_attempts/{old.id}/question_attempts/").status_code, 403)
        self.assertEqual(self.client.post("/english/quiz_attempts/bulk_delete/", {"ids": [old.id]},
                                          format="json").status_code, 403)
        self.assertTrue(QuizAttempt.objects.filter(id=old.id).exists())

        self.client.force_authenticate(User.objects.create_user("teacher", password="x", is_staff=True))
        self.assertEqual([r["id"] for r in self.client.get("/english/quiz_attempts/").data], [new.id, old.id])
        self.client.post("/english/quiz_attempts/bulk_delete/", {"ids": [old.id]}, format="json")
        self.assertFalse(QuizAttempt.objects.filter(id=old.id).exists())
