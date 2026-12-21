"""Teacher app → Categories → Move: a category and all its units go to another level."""
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api.models import Assignment, Category, Level, Quiz, Unit
from api.test_group_moves import FakeRedis


class MoveCategoryTests(TestCase):
    def setUp(self):
        fake = override_settings(R_CONN=FakeRedis())
        fake.enable()
        self.addCleanup(fake.disable)
        self.level1 = Level.objects.create(name="Level 1", level_number=1)
        self.level2 = Level.objects.create(name="Level 2", level_number=2)
        Category.objects.create(name="L2a", category_number=1, level=self.level2)
        Category.objects.create(name="L2b", category_number=3, level=self.level2)
        self.category = Category.objects.create(name="Grammar", category_number=1, level=self.level1)
        self.unit = Unit.objects.create(name="Be", unit_number=1, category=self.category)
        Unit.objects.create(name="Have", unit_number=2, category=self.category)
        self.quiz = Quiz.objects.create(name="Q1", quiz_number=1, unit=self.unit)
        self.assignment = Assignment.objects.create(quiz=self.quiz, category_id=self.category.id)
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_user("teacher", password="x", is_staff=True))

    def move(self, level_id):
        return self.client.post(f"/english/categories/{self.category.id}/move/", {"new_level_id": level_id},
                                format="json")

    def test_moves_the_category_with_its_units(self):
        res = self.move(self.level2.id)
        self.assertEqual(res.status_code, 200)
        self.assertEqual((res.data["units"], res.data["category_number"]), (2, 4))  # after the last (3)
        self.category.refresh_from_db()
        self.assertEqual(self.category.level_id, self.level2.id)
        self.assertEqual(self.category.units.count(), 2)
        self.assertEqual(self.unit.quizzes.count(), 1)
        self.assignment.refresh_from_db()
        self.assertEqual(self.assignment.category_id, self.category.id)

    def test_refused(self):
        self.assertEqual(self.move(self.level1.id).status_code, 400)  # already there
        self.assertEqual(self.move(999999).status_code, 400)
        self.assertEqual(self.move(None).status_code, 400)
        self.assertEqual(self.client.post("/english/categories/999999/move/", {"new_level_id": self.level2.id},
                                          format="json").status_code, 404)
        self.client.force_authenticate(User.objects.create_user("lan", password="x"))
        self.assertEqual(self.move(self.level2.id).status_code, 403)
        self.category.refresh_from_db()
        self.assertEqual(self.category.level_id, self.level1.id)
