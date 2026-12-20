"""A user's level (Profile.level): set when creating a user, changed on Edit, shown in the user list."""
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api.models import Group, Profile
from api.test_group_moves import FakeRedis


class UserLevelTests(TestCase):
    def setUp(self):
        fake = override_settings(R_CONN=FakeRedis())
        fake.enable()
        self.addCleanup(fake.disable)
        self.group = Group.objects.create(name="Group 1", group_number=1)
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_user("teacher", password="x", is_staff=True))

    def create(self, **extra):
        return self.client.post("/english/users/create/",
                                {"name": "lan", "password": "pw", "group": self.group.id, **extra}, format="json")

    def level_of(self, username):
        return Profile.objects.get(user__username=username).level

    def test_create_with_and_without_a_level(self):
        self.assertEqual(self.create(level=3).status_code, 201)
        self.assertEqual(self.level_of("lan"), 3)
        res = self.client.post("/english/users/create/", {"name": "bao", "password": "pw", "group": self.group.id}, format="json")
        self.assertEqual(res.status_code, 201)
        self.assertIsNone(self.level_of("bao"))

    def test_bad_level_creates_nobody(self):
        for bad in ("two", -1, "1.5"):
            self.assertEqual(self.create(level=bad).status_code, 400, bad)
        self.assertFalse(User.objects.filter(username="lan").exists())

    def test_edit_and_list(self):
        self.create()
        user = User.objects.get(username="lan")
        url = f"/english/users/{user.id}/update/"
        res = self.client.patch(url, {"level": 2}, format="json")
        self.assertEqual((res.status_code, res.json()["level"]), (200, 2))
        self.assertEqual(self.client.get(f"/english/users/{user.id}/detail/").json()["level"], 2)
        listed = {u["username"]: u for u in self.client.get("/english/users/list").json()}
        self.assertEqual(listed["lan"]["level"], 2)
        # A bad level changes nothing, not even the other fields; null clears it.
        self.assertEqual(self.client.patch(url, {"level": "x", "first_name": "Lan"}, format="json").status_code, 400)
        self.assertEqual((self.level_of("lan"), User.objects.get(pk=user.pk).first_name), (2, ""))
        self.assertEqual(self.client.patch(url, {"level": None}, format="json").status_code, 200)
        self.assertIsNone(self.level_of("lan"))

    def test_me_has_the_level(self):
        self.create(level=4)
        self.client.force_authenticate(User.objects.get(username="lan"))
        self.assertEqual(self.client.get("/api/me/").json()["level"], 4)
