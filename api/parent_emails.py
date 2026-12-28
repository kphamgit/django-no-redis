"""Emails a student's parents the result of an assigned quiz when the student finishes it.

The parents' addresses are Profile.parent_emails (set in the teacher app: Users → Edit). Only a
quiz assigned to the student (an AssignmentStudent row for one of the quiz's assignments) is
emailed, and each attempt once: QuizAttempt.parent_emailed_at is claimed before sending, so a
second "completed" call (the video quiz calls it from several places) sends nothing. A reset clears
it, so a redone quiz is emailed again.

The email is in Vietnamese and goes out through the site's normal mail settings (EMAIL_* in
backend/settings.py: Gmail SMTP). It's sent in a background thread, so a slow or failing mail server
never holds up or breaks the student's quiz; a failure is only logged.
"""
import logging
import threading
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.mail import EmailMessage, get_connection
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone

from .models import AssignmentStudent, Profile, QuizAttempt

logger = logging.getLogger(__name__)

MAX_PARENT_EMAILS = 5
SEPARATE_WITH_COMMAS = "Separate parent emails with commas, e.g. mom@gmail.com, dad@gmail.com"
VIETNAM = ZoneInfo("Asia/Ho_Chi_Minh")


def clean_parent_emails(value):
    """The addresses from a list, or a string of them separated by commas: stripped, without
    duplicates (case ignored), in the given order. Raises ValueError with a message for the teacher
    for a bad address, another separator (a new line, a semicolon, only spaces) or too many."""
    if value is None:
        return []
    if isinstance(value, str):
        parts = value.split(",")
        if "\n" in value or ";" in value or any(len(p.split()) > 1 for p in parts):
            raise ValueError(SEPARATE_WITH_COMMAS)
    elif isinstance(value, (list, tuple)):
        parts = value
    else:
        raise ValueError("Parent emails must be a list of addresses.")
    emails, seen = [], set()
    for part in parts:
        if not isinstance(part, str):
            raise ValueError("Parent emails must be a list of addresses.")
        email = part.strip()
        if not email:
            continue
        try:
            validate_email(email)
        except ValidationError:
            raise ValueError(f"'{email}' is not a valid email address.")
        if email.lower() not in seen:
            seen.add(email.lower())
            emails.append(email)
    if len(emails) > MAX_PARENT_EMAILS:
        raise ValueError(f"A student can have at most {MAX_PARENT_EMAILS} parent emails.")
    return emails


def _student_name(user):
    full = f"{user.last_name} {user.first_name}".strip()  # Vietnamese order: family name first
    return full or user.username


def _results(attempt):
    """(questions answered, question numbers wrong the first time) for the attempt. A question's
    first answer is what counts; answering it again in review doesn't change it."""
    first = {}
    rows = (attempt.question_attempts.filter(completed=True)
            .select_related("question").order_by("question_attempt_number", "id"))
    for qa in rows:
        first.setdefault(qa.question_id, qa)
    wrong = sorted(qa.question.question_number for qa in first.values() if qa.error_flag)
    return len(first), wrong


def build_message(attempt, user):
    """(subject, body) of the email for a finished attempt."""
    name = _student_name(user)
    quiz = attempt.quiz.name
    finished = timezone.localtime(attempt.updated_at, VIETNAM)
    answered, wrong = _results(attempt)
    right = answered - len(wrong)

    lines = [
        "Kính gửi Quý phụ huynh,",
        "",
        f"Em {name} vừa hoàn thành bài tập được giao \"{quiz}\" "
        f"lúc {finished:%H:%M} ngày {finished:%d/%m/%Y}.",
        "",
        f"Kết quả: đúng {right}/{answered} câu.",
    ]
    if wrong:
        lines.append("Các câu làm sai lần đầu: " + ", ".join(f"câu {n}" for n in wrong) + ".")
    elif answered:
        lines.append("Em làm đúng tất cả các câu ngay lần đầu.")
    lines += ["", "Trân trọng,", "Tiếng Anh Phú Yên"]
    site = getattr(settings, "PARENT_EMAIL_SITE_URL", "")
    if site:
        lines.append(site)
    lines += ["", "(Đây là email tự động, gửi khi học sinh làm xong bài tập được giao.)"]
    subject = f"Kết quả bài tập: {quiz} – {name}"
    return subject, "\n".join(lines)


def _send(subject, body, recipients, attempt_id):
    """Sends one email to each parent (so parents don't see each other's addresses)."""
    try:
        messages = [EmailMessage(subject, body, settings.DEFAULT_FROM_EMAIL, [to]) for to in recipients]
        get_connection().send_messages(messages)
    except Exception:
        logger.exception("Emailing parents the result of quiz attempt %s failed", attempt_id)


def _in_background(fn, *args):
    """Runs fn in a thread (replaced in tests to run it at once)."""
    threading.Thread(target=fn, args=args, daemon=True).start()


def notify_parents(attempt):
    """Emails the student's parents the result of a just-finished attempt, if the quiz is assigned
    to the student, they have parent emails, and this attempt hasn't been emailed. Never raises:
    the student's quiz must finish whatever happens here. Returns True when the email is on its
    way (the student app then says so), False otherwise."""
    try:
        user = User.objects.filter(username=attempt.user_name).first()
        if user is None:
            return False
        profile = Profile.objects.filter(user=user).first()
        recipients = list(getattr(profile, "parent_emails", None) or [])
        if not recipients:
            return False
        if not AssignmentStudent.objects.filter(user=user, assignment__quiz_id=attempt.quiz_id).exists():
            return False
        # Claim the attempt: only the first "completed" call sends.
        claimed = QuizAttempt.objects.filter(id=attempt.id, parent_emailed_at__isnull=True) \
            .update(parent_emailed_at=timezone.now())
        if not claimed:
            return False
        subject, body = build_message(attempt, user)
        transaction.on_commit(lambda: _in_background(_send, subject, body, recipients, attempt.id))
        return True
    except Exception:
        logger.exception("Preparing the parents' email for quiz attempt %s failed", attempt.id)
        return False
