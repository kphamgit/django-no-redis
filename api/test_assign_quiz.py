"""Assigning a quiz to students (english.views.assign_quiz), as the teacher app's checkbox list does."""
import json

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api.models import Assignment, AssignmentStudent, Category, Level, Quiz, QuizAttempt, Unit


class FakeRedis:
    def __init__(self):
        self.published = []

    def publish(self, channel, message):
        self.published.append((channel, json.loads(message)))


class AssignQuizTests(TestCase):
    def setUp(self):
        self.redis = FakeRedis()
        fake = override_settings(R_CONN=self.redis)
        fake.enable()
        self.addCleanup(fake.disable)
        level = Level.objects.create(name="Level 1", level_number=1)
        category = Category.objects.create(name="Grammar", category_number=1, level=level)
        unit = Unit.objects.create(name="Be", unit_number=1, category=category)
        self.quiz = Quiz.objects.create(name="Q1", quiz_number=1, unit=unit)
        self.teacher = User.objects.create_user("teacher", password="x", is_staff=True)
        self.ann = User.objects.create_user("ann", password="x")
        self.bob = User.objects.create_user("bob", password="x")
        self.client = APIClient()
        self.client.force_authenticate(self.teacher)
        self.url = f"/english/quizzes/{self.quiz.id}/assign/"

    def assigned(self):
        return self.client.get(self.url).json()["assigned_user_ids"]

    def test_assign_by_ids_and_list_who_has_it(self):
        self.assertEqual(self.assigned(), [])
        response = self.client.post(self.url, {"user_ids": [self.ann.id]}, format="json")
        self.assertEqual(response.json()["assigned"], 1)
        self.assertEqual(self.assigned(), [self.ann.id])

    def test_nobody_gets_it_twice(self):
        self.client.post(self.url, {"user_ids": [self.ann.id]}, format="json")
        response = self.client.post(self.url, {"user_ids": [self.ann.id, str(self.bob.id)]}, format="json")
        self.assertEqual(response.json()["message"], "Assigned to 1 student(s). 1 already had this quiz.")
        self.assertEqual(AssignmentStudent.objects.filter(user=self.ann).count(), 1)
        # only the already-assigned: no empty assignment is made
        self.client.post(self.url, {"user_ids": [self.ann.id]}, format="json")
        self.assertEqual(Assignment.objects.count(), 2)

    def test_names_still_work(self):
        self.client.post(self.url, {"studentNames": "ann, nobody"}, format="json")
        self.assertEqual(self.assigned(), [self.ann.id])

    def test_bad_ids(self):
        self.assertEqual(self.client.post(self.url, {"user_ids": "1,2"}, format="json").status_code, 400)

    def test_finishing_marks_every_assignment_of_the_quiz_done(self):
        # bob is in the quiz's second assignment: it used to look only at the first
        self.client.post(self.url, {"user_ids": [self.ann.id]}, format="json")
        self.client.post(self.url, {"user_ids": [self.bob.id]}, format="json")
        attempt = QuizAttempt.objects.create(quiz=self.quiz, user_name="bob")
        self.client.force_authenticate(self.bob)
        self.client.post(f"/api/quiz_attempts/{attempt.id}/mark_completed/")
        self.assertEqual(AssignmentStudent.objects.get(user=self.bob).status, "completed")
        self.assertEqual(AssignmentStudent.objects.get(user=self.ann).status, "pending")

    def test_the_new_students_are_told_at_once(self):
        self.client.post(self.url, {"user_ids": [self.ann.id]}, format="json")
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.url, {"user_ids": [self.ann.id, self.bob.id]}, format="json")
        channel, message = self.redis.published[-1]
        self.assertEqual(channel, "notifications")
        self.assertEqual(message["message_type"], "assignment_added")
        self.assertEqual(message["content"]["users"], ["bob"])  # ann already had it
        self.assertEqual(message["content"]["quiz_name"], "Q1")
        self.assertEqual(message["content"]["unit_name"], "Be")
        # nobody new: nothing is published
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.url, {"user_ids": [self.bob.id]}, format="json")
        self.assertEqual(len(self.redis.published), 1)
