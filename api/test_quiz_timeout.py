"""Teacher app → Edit Quiz → Timeout: when set (not empty or 0), students get it as every question's
timeout; the teacher app still gets each question's own."""
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api.models import Category, Level, Question, Quiz, Unit
from api.test_group_moves import FakeRedis


class QuizTimeoutTests(TestCase):
    def setUp(self):
        fake = override_settings(R_CONN=FakeRedis())
        fake.enable()
        self.addCleanup(fake.disable)
        level = Level.objects.create(name="Level 1", level_number=1)
        category = Category.objects.create(name="Grammar", category_number=1, level=level)
        unit = Unit.objects.create(name="Be", unit_number=1, category=category)
        self.quiz = Quiz.objects.create(name="Quiz 1", quiz_number=1, unit=unit)
        for n, timeout in ((1, 30000), (2, 0)):
            Question.objects.create(quiz=self.quiz, question_number=n, format=1, content="I [am].",
                                    answer_key="am", timeout=timeout)
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_user("teacher", password="x", is_staff=True))

    def student_timeouts(self):
        return [self.client.get(f"/api/quizzes/{self.quiz.id}/questions/{n}/").json()["timeout"] for n in (1, 2)]

    def set_quiz_timeout(self, value):
        res = self.client.patch(f"/english/quizzes/{self.quiz.id}/", {"timeout": value}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        return res

    def test_no_quiz_timeout_keeps_each_questions_own(self):
        self.assertEqual(self.student_timeouts(), [30000, 0])
        self.set_quiz_timeout(0)
        self.assertEqual(self.student_timeouts(), [30000, 0])

    def test_quiz_timeout_replaces_the_questions(self):
        res = self.set_quiz_timeout(15000)
        self.assertEqual(res.data["timeout"], 15000)
        self.assertEqual(self.student_timeouts(), [15000, 15000])
        # The teacher app still sees and edits each question's own.
        teacher = self.client.get(f"/english/quizzes/{self.quiz.id}/questions").json()
        self.assertEqual([q["timeout"] for q in teacher], [30000, 0])
        self.set_quiz_timeout(None)
        self.assertEqual(self.student_timeouts(), [30000, 0])
