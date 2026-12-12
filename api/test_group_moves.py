"""Moving users between groups while they're logged in (api/live_groups.py). Redis is replaced by a
small fake, so these never touch the real one."""
import json

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api.models import Group, Profile


class FakeRedis:
    def __init__(self):
        self.keys, self.published, self.hash = set(), [], None

    def exists(self, key):
        return int(key in self.keys)

    def publish(self, channel, message):
        # the hash must already be right when the message goes out
        self.published.append({**json.loads(message), "hash": dict(self.hash or {})})

    def pipeline(self):
        return self

    def delete(self, *keys):
        self.hash = {}

    def hset(self, key, mapping):
        self.hash = mapping

    def execute(self):
        pass


class GroupMoveTests(TestCase):
    def setUp(self):
        self.redis = FakeRedis()
        fake = override_settings(R_CONN=self.redis)
        fake.enable()
        self.addCleanup(fake.disable)
        self.g1 = Group.objects.create(name="Group 1", group_number=1)
        self.g2 = Group.objects.create(name="Morning", group_number=2)
        self.teacher = User.objects.create_user("teacher", password="x", is_staff=True)
        self.student = User.objects.create_user("stu", password="x")
        Profile.objects.filter(user=self.student).update(group=self.g1)
        self.client = APIClient()
        self.client.force_authenticate(self.teacher)

    def update(self, **data):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.patch(f"/english/users/{self.student.id}/update/", data, format="json")

    def group_id(self):
        return Profile.objects.get(user=self.student).group_id

    def test_move_tells_everyone_once(self):
        self.assertEqual(self.update(group=self.g2.id).status_code, 200)
        self.assertEqual(len(self.redis.published), 1)
        message = self.redis.published[0]
        self.assertEqual(message["message_type"], "group_changed")
        self.assertEqual(message["content"], {"users": ["stu"], "group_number": 2, "group": "Morning", "had_group": True})
        self.assertEqual(message["hash"], {"stu": str(self.g2.id)})

    def test_removed_and_first_group(self):
        self.update(group=None, is_staff=True)  # only staff can be without a group
        self.update(group=self.g1.id)
        contents = [m["content"] for m in self.redis.published]
        self.assertEqual([(c["group_number"], c["had_group"]) for c in contents], [(None, True), (1, False)])

    def test_same_group_says_nothing_even_during_a_quiz(self):
        self.redis.keys.add(f"live_quiz_id:{self.g1.id}")
        self.assertEqual(self.update(group=self.g1.id, email="a@b.com", student_staff=True).status_code, 200)
        self.assertEqual(self.redis.published, [])
        self.student.refresh_from_db()
        self.assertEqual(self.student.email, "a@b.com")

    def test_refused_during_either_groups_quiz(self):
        for group, label in [(self.g1, "Group 1"), (self.g2, "Group 2 (Morning)")]:
            self.redis.keys = {f"live_quiz_id:{group.id}"}
            response = self.update(group=self.g2.id, email="new@b.com")
            self.assertEqual(response.status_code, 409)
            self.assertIn(f"{label} has a live quiz running", response.json()["error"])
            self.assertEqual(self.group_id(), self.g1.id)
        self.student.refresh_from_db()
        self.assertEqual(self.student.email, "")  # nothing is half-saved

    def test_refused_into_no_group_with_a_quiz(self):
        self.redis.keys = {"live_quiz_id:none"}
        self.assertEqual(self.update(group=None, is_staff=True).status_code, 409)

    def test_student_needs_a_group(self):
        response = self.update(group=None, email="new@b.com")
        self.assertEqual(response.status_code, 400)
        self.assertIn("must be in a group", response.json()["error"])
        self.student.refresh_from_db()
        self.assertEqual((self.group_id(), self.student.email), (self.g1.id, ""))
        # a teacher without a group can't become a student without one
        self.update(group=None, is_staff=True)
        self.assertEqual(self.update(is_staff=False).status_code, 400)
        self.assertEqual(self.update(is_staff=False, group=self.g2.id).status_code, 200)
        self.assertEqual(self.group_id(), self.g2.id)

    def test_new_user(self):
        def create(**data):
            with self.captureOnCommitCallbacks(execute=True):
                return self.client.post("/english/users/create/", {"name": "new", "password": "secret", **data}, format="json")
        for group in ({}, {"group": None}, {"group": ""}, {"group": 99999}, {"group": "x"}):
            self.assertEqual(create(**group).status_code, 400)
        self.assertFalse(User.objects.filter(username="new").exists())
        response = create(group=self.g2.id)
        self.assertEqual((response.status_code, response.json()["group"]), (201, self.g2.id))
        user = User.objects.get(username="new")
        self.assertTrue(user.check_password("secret"))
        self.assertEqual(user.profile.group, self.g2)
        self.assertEqual([m["content"]["users"] for m in self.redis.published], [["new"]])
        self.assertEqual(self.redis.published[0]["hash"]["new"], str(self.g2.id))

    def register(self, name):
        with self.captureOnCommitCallbacks(execute=True):
            return APIClient().post("/api/user/register/", {"username": name, "password": "x", "email": f"{name}@b.com"}, format="json")

    def test_registration_closed(self):
        with override_settings(REGISTRATION_OPEN=False):
            self.assertEqual(self.register("kid").status_code, 403)
        self.assertFalse(User.objects.filter(username="kid").exists())

    @override_settings(REGISTRATION_OPEN=True)
    def test_self_registered_goes_to_the_lowest_group(self):
        g0 = Group.objects.create(name="Newcomers", group_number=0)
        self.assertEqual(self.register("kid").status_code, 201)
        self.assertEqual(User.objects.get(username="kid").profile.group, g0)
        self.assertEqual(self.redis.published[-1]["hash"]["kid"], str(g0.id))

    @override_settings(REGISTRATION_OPEN=True)
    def test_self_registered_when_there_are_no_groups(self):
        Group.objects.all().delete()
        self.register("kid")
        self.register("kid2")
        self.assertEqual(Group.objects.get().name, "Group 1")
        self.assertEqual(Group.objects.get().profiles.count(), 2)

    def test_staff_get_no_group(self):
        self.assertIsNone(self.teacher.profile.group)

    def test_another_groups_quiz_doesnt_matter(self):
        other = Group.objects.create(name="Group 3", group_number=3)
        self.redis.keys = {f"live_quiz_id:{other.id}"}
        self.assertEqual(self.update(group=self.g2.id).status_code, 200)

    def test_django_admin(self):
        self.teacher.is_superuser = True
        self.teacher.save()
        self.client.force_login(self.teacher)
        url = f"/admin/auth/user/{self.student.id}/change/"
        profile = Profile.objects.get(user=self.student)
        data = {
            "username": "stu", "is_active": "on", "date_joined_0": "2026-01-01", "date_joined_1": "00:00:00",
            "profile-TOTAL_FORMS": 1, "profile-INITIAL_FORMS": 1, "profile-MIN_NUM_FORMS": 0, "profile-MAX_NUM_FORMS": 1,
            "profile-0-id": profile.id, "profile-0-user": self.student.id, "profile-0-group": self.g2.id,
        }
        self.redis.keys = {f"live_quiz_id:{self.g1.id}"}
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(url, data)
        self.assertEqual(response.status_code, 200)  # the form again, with the error
        self.assertContains(response, "has a live quiz running")
        self.assertEqual(self.group_id(), self.g1.id)
        self.redis.keys = set()
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.group_id(), self.g2.id)
        self.assertEqual(len(self.redis.published), 1)
        response = self.client.post(url, {**data, "profile-0-group": ""})
        self.assertContains(response, "must be in a group")
        self.assertEqual(self.group_id(), self.g2.id)
        self.assertEqual(self.client.post(url, {**data, "profile-0-group": "", "is_staff": "on"}).status_code, 302)
        self.assertIsNone(self.group_id())

    def test_delete_group_with_students(self):
        response = self.client.delete(f"/english/groups/{self.g1.id}/")
        self.assertEqual(response.status_code, 409)
        self.assertIn("still has 1 student.", response.json()["error"])
        self.assertEqual(self.group_id(), self.g1.id)

    def test_delete_group(self):
        User.objects.filter(pk=self.student.pk).update(is_staff=True)  # staff don't hold a group back
        self.redis.keys = {f"live_quiz_id:{self.g1.id}"}
        self.assertEqual(self.client.delete(f"/english/groups/{self.g1.id}/").status_code, 409)
        self.redis.keys = {"live_quiz_id:none"}  # its users would join the ones without a group
        self.assertEqual(self.client.delete(f"/english/groups/{self.g1.id}/").status_code, 409)
        self.assertEqual(self.client.delete(f"/english/groups/{self.g2.id}/").status_code, 204)  # empty group
        self.assertEqual(self.redis.published, [])
        self.redis.keys = set()
        self.assertEqual(self.client.delete(f"/english/groups/{self.g1.id}/").status_code, 204)
        self.assertEqual(self.redis.published[0]["content"]["users"], ["stu"])
        self.assertEqual(self.redis.published[0]["hash"], {})

    def test_redis_down_doesnt_block(self):
        with override_settings(R_CONN=None):
            self.assertEqual(self.update(group=self.g2.id).status_code, 200)
        self.assertEqual(self.group_id(), self.g2.id)
