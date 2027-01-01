"""Teacher app → New / Edit Quiz → Transcript: a video quiz's transcript is saved, returned and cloned."""
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api.models import Category, Level, Quiz, Unit
from api.test_group_moves import FakeRedis


class QuizTranscriptTests(TestCase):
    def setUp(self):
        fake = override_settings(R_CONN=FakeRedis())
        fake.enable()
        self.addCleanup(fake.disable)
        level = Level.objects.create(name="Level 1", level_number=1)
        category = Category.objects.create(name="Grammar", category_number=1, level=level)
        self.unit = Unit.objects.create(name="Be", unit_number=1, category=category)
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_user("teacher", password="x", is_staff=True))

    def test_create_edit_clone(self):
        res = self.client.post("/english/quizzes/", {"name": "Video 1", "unit_id": self.unit.id, "quiz_number": 1,
                                                     "quiz_type": "video", "video_url": "https://youtu.be/abcdefghijk",
                                                     "transcript": "Hello.\nHow are you?"}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data["transcript"], "Hello.\nHow are you?")
        quiz_id = res.data["id"]
        res = self.client.patch(f"/english/quizzes/{quiz_id}/", {"transcript": "Hi."}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(Quiz.objects.get(id=quiz_id).transcript, "Hi.")
        self.assertEqual(Quiz.objects.get(id=quiz_id).name, "Video 1")
        res = self.client.post(f"/english/quizzes/{quiz_id}/clone")
        self.assertEqual(Quiz.objects.get(id=res.data["id"]).transcript, "Hi.")
        # None given: an empty one.
        res = self.client.post("/english/quizzes/", {"name": "Quiz 2", "unit_id": self.unit.id, "quiz_number": 2},
                               format="json")
        self.assertEqual(res.data["transcript"], "")
