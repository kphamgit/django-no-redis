"""The student's result per quiz of a category (api.views.category_quiz_results): the star."""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from api.models import Category, Level, Question, QuestionAttempt, Quiz, QuizAttempt, Unit


class CategoryQuizResultsTests(TestCase):
    def setUp(self):
        level = Level.objects.create(name="Level 1", level_number=1)
        self.category = Category.objects.create(name="Grammar", category_number=1, level=level)
        unit = Unit.objects.create(name="Be", unit_number=1, category=self.category)
        self.quiz = Quiz.objects.create(name="Q1", quiz_number=1, unit=unit)
        self.q1, self.q2 = (Question.objects.create(quiz=self.quiz, question_number=n, format=1,
                                                    content="I [am].", answer_key="am") for n in (1, 2))
        self.ann = User.objects.create_user("ann", password="x")
        self.client = APIClient()
        self.client.force_authenticate(self.ann)

    def attempt(self, answers, status="completed", user="ann"):
        """answers: (question, error_flag) in order."""
        attempt = QuizAttempt.objects.create(quiz=self.quiz, user_name=user, completion_status=status)
        for question, error in answers:
            QuestionAttempt.objects.create(quiz_attempt=attempt, question=question, error_flag=error, completed=True)
        return attempt

    def results(self):
        return self.client.get(f"/api/categories/{self.category.id}/quiz_results/").json()["results"]

    def test_nothing_completed_no_star(self):
        self.attempt([(self.q1, False)], status="uncompleted")
        self.assertEqual(self.results(), {})

    def test_half_right(self):
        self.attempt([(self.q1, False), (self.q2, True)])
        self.assertEqual(self.results(), {str(self.quiz.id): 50})

    def test_right_after_a_redo_counts(self):
        self.attempt([(self.q1, False), (self.q2, True), (self.q2, False)])
        self.assertEqual(self.results(), {str(self.quiz.id): 100})

    def test_latest_attempt_and_own_attempts_only(self):
        self.attempt([(self.q1, False), (self.q2, False)])
        self.attempt([(self.q1, True), (self.q2, True)])
        self.attempt([(self.q1, False), (self.q2, False)], user="bob")
        self.assertEqual(self.results(), {str(self.quiz.id): 0})
