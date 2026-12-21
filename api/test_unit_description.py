"""Teacher app → Units: a unit's description is saved on create and edit, and listed."""
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api.models import Category, Level, Unit
from api.test_group_moves import FakeRedis


class UnitDescriptionTests(TestCase):
    def setUp(self):
        fake = override_settings(R_CONN=FakeRedis())
        fake.enable()
        self.addCleanup(fake.disable)
        level = Level.objects.create(name="Level 1", level_number=1)
        self.category = Category.objects.create(name="Grammar", category_number=1, level=level)
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_user("teacher", password="x", is_staff=True))

    def test_create_edit_list(self):
        res = self.client.post("/english/units/", {"name": "Be", "category_id": self.category.id, "unit_number": 1,
                                                   "description": "Am, is, are"}, format="json")
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data["description"], "Am, is, are")
        unit_id = res.data["id"]
        res = self.client.patch(f"/english/units/{unit_id}/edit", {"name": "To be", "description": "Line 1\nLine 2"},
                                format="json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(Unit.objects.get(id=unit_id).description, "Line 1\nLine 2")
        res = self.client.get(f"/english/categories/{self.category.id}/units/")
        self.assertEqual(res.data[0]["description"], "Line 1\nLine 2")
        # No description: an empty one.
        res = self.client.post("/english/units/", {"name": "Have", "category_id": self.category.id, "unit_number": 2},
                               format="json")
        self.assertEqual(res.data["description"], "")
