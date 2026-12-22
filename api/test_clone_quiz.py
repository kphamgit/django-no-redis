"""Teacher app → Quizzes → Clone: a copy of the quiz, its video segments and questions."""
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api.models import Category, Level, Question, Quiz, Unit, VideoSegment
from api.test_group_moves import FakeRedis


class CloneQuizTests(TestCase):
    def setUp(self):
        fake = override_settings(R_CONN=FakeRedis())
        fake.enable()
        self.addCleanup(fake.disable)
        level = Level.objects.create(name="Level 1", level_number=1)
        category = Category.objects.create(name="Grammar", category_number=1, level=level)
        self.unit = Unit.objects.create(name="Be", unit_number=1, category=category)
        self.quiz = Quiz.objects.create(name="Q1", quiz_number=1, unit=self.unit, video_url="https://v",
                                        quiz_type="video", description="About be")
        self.later = Quiz.objects.create(name="Q2", quiz_number=2, unit=self.unit)
        self.segment = VideoSegment.objects.create(quiz=self.quiz, segment_number=1, start_time="0", end_time="5")
        Question.objects.create(quiz=self.quiz, question_number=1, format=1, content="[am]", answer_key="am",
                                video_segment=self.segment)
        Question.objects.create(quiz=self.quiz, question_number=2, format=1, content="[is]", answer_key="is")
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_user("teacher", password="x", is_staff=True))

    def test_clones_after_the_original(self):
        res = self.client.post(f"/english/quizzes/{self.quiz.id}/clone")
        self.assertEqual(res.status_code, 201)
        self.assertEqual((res.data["name"], res.data["quiz_number"], res.data["questions"]), ("Q1 (copy)", 2, 2))
        clone = Quiz.objects.get(id=res.data["id"])
        self.assertEqual((clone.unit_id, clone.video_url, clone.quiz_type, clone.description),
                         (self.unit.id, "https://v", "video", "About be"))
        self.later.refresh_from_db()
        self.assertEqual(self.later.quiz_number, 3)
        new_segment = clone.video_segments.get()
        self.assertNotEqual(new_segment.id, self.segment.id)
        questions = list(clone.questions.order_by("question_number"))
        self.assertEqual([q.content for q in questions], ["[am]", "[is]"])
        self.assertEqual((questions[0].video_segment_id, questions[1].video_segment_id), (new_segment.id, None))
        # The original is untouched.
        self.assertEqual((self.quiz.questions.count(), self.quiz.video_segments.count()), (2, 1))

    def test_refused(self):
        self.assertEqual(self.client.post("/english/quizzes/999999/clone").status_code, 404)
        self.client.force_authenticate(User.objects.create_user("lan", password="x"))
        self.assertEqual(self.client.post(f"/english/quizzes/{self.quiz.id}/clone").status_code, 403)
        self.assertEqual(Quiz.objects.count(), 2)
