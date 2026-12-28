"""Emailing parents the result of an assigned quiz (api/parent_emails.py). Mail goes to Django's
test outbox, and the background thread is replaced so the email is sent at once."""
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase
from rest_framework.test import APIClient

from api import parent_emails
from api.models import (Assignment, AssignmentStudent, Category, Group, Level, Profile, Question,
                        QuestionAttempt, Quiz, QuizAttempt, Unit)


def run_now(fn, *args):
    fn(*args)


@mock.patch.object(parent_emails, "_in_background", run_now)
class ParentEmailTests(TestCase):
    def setUp(self):
        group = Group.objects.create(name="Group 1", group_number=1)
        level = Level.objects.create(name="Level 1", level_number=1)
        category = Category.objects.create(name="Grammar", category_number=1, level=level)
        unit = Unit.objects.create(name="Be", unit_number=1, category=category)
        self.quiz = Quiz.objects.create(name="Động từ to be", quiz_number=1, unit=unit)
        self.questions = [Question.objects.create(quiz=self.quiz, question_number=n) for n in (1, 2, 3)]
        self.student = User.objects.create_user("stu", password="x", first_name="An", last_name="Nguyễn")
        Profile.objects.filter(user=self.student).update(
            group=group, parent_emails=["me@example.com", "dad@example.com"])
        assignment = Assignment.objects.create(quiz=self.quiz)
        AssignmentStudent.objects.create(assignment=assignment, user=self.student)
        self.attempt = QuizAttempt.objects.create(quiz=self.quiz, user_name="stu")
        # question 2 wrong at first, then right in review: it still counts as wrong
        for number, (question, error) in enumerate(
                [(self.questions[0], False), (self.questions[1], True), (self.questions[2], False),
                 (self.questions[1], False)], start=1):
            QuestionAttempt.objects.create(quiz_attempt=self.attempt, question=question,
                                           question_attempt_number=number, error_flag=error, completed=True)
        self.client = APIClient()
        self.client.force_authenticate(self.student)

    def finish(self):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(f"/api/quiz_attempts/{self.attempt.id}/mark_completed/")

    def test_each_parent_gets_the_result_once(self):
        self.assertEqual(self.finish().status_code, 200)
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ["dad@example.com", "me@example.com"])
        message = mail.outbox[0]
        self.assertEqual(message.subject, "Kết quả bài tập: Động từ to be – Nguyễn An")
        self.assertIn("Em Nguyễn An vừa hoàn thành bài tập được giao \"Động từ to be\"", message.body)
        self.assertIn("Kết quả: đúng 2/3 câu.", message.body)
        self.assertIn("Các câu làm sai lần đầu: câu 2.", message.body)
        self.finish()  # finishing again (the video quiz calls it several times) sends nothing
        self.assertEqual(len(mail.outbox), 2)

    def test_a_reset_quiz_is_emailed_again(self):
        self.finish()
        self.assertEqual(self.client.get(f"/api/quiz_attempts/{self.attempt.id}/reset/").status_code, 200)
        self.assertIsNone(QuizAttempt.objects.get(id=self.attempt.id).parent_emailed_at)
        QuestionAttempt.objects.filter(quiz_attempt=self.attempt).update(completed=True, error_flag=False)
        self.finish()
        self.assertEqual(len(mail.outbox), 4)
        self.assertIn("Em làm đúng tất cả các câu ngay lần đầu.", mail.outbox[-1].body)

    def test_quiz_not_assigned_to_the_student_sends_nothing(self):
        AssignmentStudent.objects.all().delete()
        self.finish()
        self.assertEqual(mail.outbox, [])
        self.assertIsNone(QuizAttempt.objects.get(id=self.attempt.id).parent_emailed_at)

    def test_no_parent_emails_sends_nothing(self):
        Profile.objects.filter(user=self.student).update(parent_emails=[])
        self.finish()
        self.assertEqual(mail.outbox, [])

    def test_a_failing_mail_server_still_finishes_the_quiz(self):
        with mock.patch("api.parent_emails.get_connection", side_effect=OSError("no server")), \
                self.assertLogs("api.parent_emails", level="ERROR"):
            response = self.finish()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(QuizAttempt.objects.get(id=self.attempt.id).completion_status, "completed")


class ParentEmailFieldTests(TestCase):
    def setUp(self):
        group = Group.objects.create(name="Group 1", group_number=1)
        self.teacher = User.objects.create_user("teacher", password="x", is_staff=True)
        self.student = User.objects.create_user("stu", password="x")
        Profile.objects.filter(user=self.student).update(group=group)
        self.client = APIClient()
        self.client.force_authenticate(self.teacher)

    def update(self, value):
        return self.client.patch(f"/english/users/{self.student.id}/update/",
                                 {"parent_emails": value, "first_name": "Changed"}, format="json")

    def test_saved_tidied_and_returned(self):
        response = self.update(" mom@example.com,Dad@example.com, dad@EXAMPLE.com , ")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["parent_emails"], ["mom@example.com", "Dad@example.com"])
        detail = self.client.get(f"/english/users/{self.student.id}/detail/").json()
        self.assertEqual(detail["parent_emails"], ["mom@example.com", "Dad@example.com"])
        self.assertEqual(self.update([]).json()["parent_emails"], [])

    def test_only_commas_separate_addresses(self):
        for typed in ("mom@example.com\ndad@example.com", "mom@example.com; dad@example.com",
                      "mom@example.com dad@example.com"):
            response = self.update(typed)
            self.assertEqual(response.status_code, 400, typed)
            self.assertIn("Separate parent emails with commas", response.json()["error"])
        self.assertEqual(Profile.objects.get(user=self.student).parent_emails, [])

    def test_a_bad_address_saves_nothing(self):
        response = self.update(["mom@example.com", "not an email"])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "'not an email' is not a valid email address.")
        self.student.refresh_from_db()
        self.assertEqual(self.student.first_name, "")
        self.assertEqual(Profile.objects.get(user=self.student).parent_emails, [])

    def test_too_many(self):
        response = self.update([f"p{n}@example.com" for n in range(6)])
        self.assertEqual(response.status_code, 400)
