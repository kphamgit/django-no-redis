"""Teacher app → Units → Move: a unit and all its quizzes go to another category."""
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api.models import Assignment, Category, Level, Question, Quiz, Unit
from api.test_group_moves import FakeRedis


class MoveUnitTests(TestCase):
    def setUp(self):
        fake = override_settings(R_CONN=FakeRedis())
        fake.enable()
        self.addCleanup(fake.disable)
        level = Level.objects.create(name="Level 1", level_number=1)
        self.grammar = Category.objects.create(name="Grammar", category_number=1, level=level)
        self.reading = Category.objects.create(name="Reading", category_number=2, level=level)
        Unit.objects.create(name="R1", unit_number=1, category=self.reading)
        Unit.objects.create(name="R2", unit_number=4, category=self.reading)
        self.unit = Unit.objects.create(name="Be", unit_number=1, category=self.grammar)
        self.quiz = Quiz.objects.create(name="Q1", quiz_number=1, unit=self.unit)
        Quiz.objects.create(name="Q2", quiz_number=2, unit=self.unit)
        Question.objects.create(quiz=self.quiz, question_number=1, format=1, content="[am]", answer_key="am")
        self.assignment = Assignment.objects.create(quiz=self.quiz, category_id=self.grammar.id)
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_user("teacher", password="x", is_staff=True))

    def move(self, category_id):
        return self.client.post(f"/english/units/{self.unit.id}/move/", {"new_category_id": category_id}, format="json")

    def test_moves_the_unit_with_its_quizzes(self):
        res = self.move(self.reading.id)
        self.assertEqual(res.status_code, 200)
        self.assertEqual((res.data["quizzes"], res.data["unit_number"]), (2, 5))  # after the last unit (4)
        self.unit.refresh_from_db()
        self.assertEqual(self.unit.category_id, self.reading.id)
        self.assertEqual(self.unit.quizzes.count(), 2)
        self.assertEqual(self.quiz.questions.count(), 1)
        self.assignment.refresh_from_db()
        self.assertEqual(self.assignment.category_id, self.reading.id)

    def test_refused(self):
        self.assertEqual(self.move(self.grammar.id).status_code, 400)  # already there
        self.assertEqual(self.move(999999).status_code, 400)
        self.assertEqual(self.move(None).status_code, 400)
        self.assertEqual(self.client.post("/english/units/999999/move/", {"new_category_id": self.reading.id},
                                          format="json").status_code, 404)
        self.client.force_authenticate(User.objects.create_user("lan", password="x"))
        self.assertEqual(self.move(self.reading.id).status_code, 403)
        self.unit.refresh_from_db()
        self.assertEqual(self.unit.category_id, self.grammar.id)
