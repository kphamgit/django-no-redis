"""Teacher app → Edit question → Format: Change. A question can be changed to another format."""
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api.models import Category, Level, Question, Quiz, Unit
from api.test_group_moves import FakeRedis


class ChangeQuestionFormatTests(TestCase):
    def setUp(self):
        fake = override_settings(R_CONN=FakeRedis())
        fake.enable()
        self.addCleanup(fake.disable)
        level = Level.objects.create(name="Level 1", level_number=1)
        category = Category.objects.create(name="Grammar", category_number=1, level=level)
        unit = Unit.objects.create(name="Be", unit_number=1, category=category)
        quiz = Quiz.objects.create(name="Quiz 1", quiz_number=1, unit=unit)
        # A Speaking (14) with its scoring options and Hide the text.
        self.question = Question.objects.create(quiz=quiz, question_number=1, format=14, content="I am a student.",
                                                answer_key="I am a student.", hide_text=True,
                                                scoring_options={"shadowing": True})
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_user("teacher", password="x", is_staff=True))

    def edit(self, data):
        return self.client.patch(f"/english/questions/{self.question.id}/", data, format="json")

    def test_change_format_drops_the_old_formats_options(self):
        res = self.edit({"format": "1", "content": "I [am] a student.", "answer_key": "am"})
        self.assertEqual(res.status_code, 200, res.data)
        self.question.refresh_from_db()
        self.assertEqual(self.question.format, 1)
        self.assertIsNone(self.question.scoring_options)
        self.assertFalse(self.question.hide_text)

    def test_same_format_keeps_the_options(self):
        res = self.edit({"format": "14", "content": "I am a student."})
        self.assertEqual(res.status_code, 200, res.data)
        self.question.refresh_from_db()
        self.assertEqual(self.question.scoring_options, {"shadowing": True})
        self.assertTrue(self.question.hide_text)

    def test_unknown_format_is_refused(self):
        for bad in ("0", "18", "99"):
            res = self.edit({"format": bad})
            self.assertEqual(res.status_code, 400, bad)
            self.assertIn("no question format", str(res.data))
        self.question.refresh_from_db()
        self.assertEqual(self.question.format, 14)
