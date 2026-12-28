"""An assigned quiz finishes only when every wrong answer has been redone right
(api.assignments, mark_quiz_attempt_completed)."""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from api.models import (Assignment, AssignmentStudent, Category, Level, Question, QuestionAttempt, Quiz,
                        QuizAttempt, Unit)


class AssignedRedoTests(TestCase):
    def setUp(self):
        level = Level.objects.create(name="Level 1", level_number=1)
        category = Category.objects.create(name="Grammar", category_number=1, level=level)
        unit = Unit.objects.create(name="Be", unit_number=1, category=category)
        self.quiz = Quiz.objects.create(name="Q1", quiz_number=1, unit=unit)
        self.question = Question.objects.create(quiz=self.quiz, question_number=1, format=1,
                                                content="I [am] here.", answer_key="am")
        self.ann = User.objects.create_user("ann", password="x")
        self.client = APIClient()
        self.client.force_authenticate(self.ann)
        self.attempt = QuizAttempt.objects.create(quiz=self.quiz, user_name="ann")

    def assign(self):
        assignment = Assignment.objects.create(quiz=self.quiz)
        AssignmentStudent.objects.create(assignment=assignment, user=self.ann)

    def answer(self, user_answer, review=False):
        qa = QuestionAttempt.objects.create(quiz_attempt=self.attempt, question=self.question,
                                            review_state=review)
        self.client.post(f"/api/question_attempts/{qa.id}/process/",
                         {"format": 1, "user_answer": user_answer, "answer_key": "am"}, format="json")

    def finish(self):
        return self.client.post(f"/api/quiz_attempts/{self.attempt.id}/mark_completed/")

    def test_assigned_quiz_waits_for_the_redo(self):
        self.assign()
        self.answer("is")
        response = self.finish()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["incorrect_count"], 1)
        self.attempt.refresh_from_db()
        self.assertEqual(self.attempt.completion_status, "uncompleted")
        self.assertEqual(AssignmentStudent.objects.get().status, "pending")

        # the review step: the wrong one is asked again and answered right
        self.client.get(f"/api/quiz_attempts/{self.attempt.id}/set_review_mode/")
        redo = self.client.get(f"/api/quiz_attempts/{self.attempt.id}/get_incorrect_question_attempt/").json()
        self.client.post(f"/api/question_attempts/{redo['question_attempt_id']}/process/",
                         {"format": 1, "user_answer": "am", "answer_key": "am"}, format="json")
        response = self.finish()
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["parents_notified"])  # ann has no parent emails
        self.assertEqual(AssignmentStudent.objects.get().status, "completed")

    def test_a_quiz_that_is_not_assigned_finishes_with_wrong_answers(self):
        self.answer("is")
        self.assertEqual(self.finish().status_code, 200)

    def test_the_app_is_told_the_quiz_is_assigned(self):
        url = f"/api/quiz_attempts/get_or_create/{self.quiz.id}/"
        self.assertFalse(self.client.post(url, {"user_name": "ann"}, format="json").json()["quiz_attempt"]["assigned"])
        self.assign()
        self.assertTrue(self.client.post(url, {"user_name": "ann"}, format="json").json()["quiz_attempt"]["assigned"])

    def test_parents_notified_when_the_email_goes_out(self):
        self.assign()
        self.ann.profile.parent_emails = ["mom@example.com"]
        self.ann.profile.save()
        self.answer("am")
        with self.captureOnCommitCallbacks(execute=False):
            self.assertTrue(self.finish().json()["parents_notified"])
