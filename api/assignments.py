"""An assigned quiz must be finished with every question right: wrong answers are redone (the
student app's review step) until none is left, and only then is the attempt completed."""
from django.contrib.auth.models import User

from .models import AssignmentStudent, QuestionAttempt


def attempt_is_assigned(attempt):
    """Whether the attempt's quiz is assigned to its student (in any assignment, done or not).
    The attempt's user_name may not match a real User (e.g. a guest)."""
    user = User.objects.filter(username=attempt.user_name).first()
    return bool(user) and AssignmentStudent.objects.filter(
        user=user, assignment__quiz_id=attempt.quiz_id).exists()


def wrong_answers_left(attempt):
    """Wrong answers not yet put right by a redo (the ones the review step still asks again)."""
    return QuestionAttempt.objects.filter(
        quiz_attempt=attempt, error_flag=True, corrected=False, stale=False).count()
