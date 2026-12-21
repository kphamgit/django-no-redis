"""Teacher app → Quizzes → Move: a quiz and its questions go to another unit."""
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api.models import Assignment, Category, Level, Question, Quiz, Unit
from api.test_group_moves import FakeRedis


class MoveQuizTests(TestCase):
    def setUp(self):
        fake = override_settings(R_CONN=FakeRedis())
        fake.enable()
        self.addCleanup(fake.disable)
        level = Level.objects.create(name="Level 1", level_number=1)
        grammar = Category.objects.create(name="Grammar", category_number=1, level=level)
        self.reading = Category.objects.create(name="Reading", category_number=2, level=level)
        self.unit = Unit.objects.create(name="Be", unit_number=1, category=grammar)
        self.target = Unit.objects.create(name="Stories", unit_number=1, category=self.reading)
        Quiz.objects.create(name="S1", quiz_number=3, unit=self.target)
        self.quiz = Quiz.objects.create(name="Q1", quiz_number=1, unit=self.unit)
        Question.objects.create(quiz=self.quiz, question_number=1, format=1, content="[am]", answer_key="am")
        self.assignment = Assignment.objects.create(quiz=self.quiz, category_id=grammar.id)
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_user("teacher", password="x", is_staff=True))

    def move(self, unit_id):
        return self.client.post(f"/english/quizzes/{self.quiz.id}/move/", {"new_unit_id": unit_id}, format="json")

    def test_moves_the_quiz_with_its_questions(self):
        res = self.move(self.target.id)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["quiz_number"], 4)  # after the last quiz (3)
        self.quiz.refresh_from_db()
        self.assertEqual(self.quiz.unit_id, self.target.id)
        self.assertEqual(self.quiz.questions.count(), 1)
        self.assignment.refresh_from_db()
        self.assertEqual(self.assignment.category_id, self.reading.id)

    def test_refused(self):
        self.assertEqual(self.move(self.unit.id).status_code, 400)  # already there
        self.assertEqual(self.move(999999).status_code, 400)
        self.assertEqual(self.move(None).status_code, 400)
        self.assertEqual(self.move("abc").status_code, 400)
        self.assertEqual(self.client.post("/english/quizzes/999999/move/", {"new_unit_id": self.target.id},
                                          format="json").status_code, 404)
        self.client.force_authenticate(User.objects.create_user("lan", password="x"))
        self.assertEqual(self.move(self.target.id).status_code, 403)
        self.quiz.refresh_from_db()
        self.assertEqual(self.quiz.unit_id, self.unit.id)
