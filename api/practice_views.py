"""Practices: a Quiz with purpose "practice", taken question by question until each answer is right.

Unlike a quiz, a wrong answer isn't final: the student is told to try again and stays on the
question. The server still does the grading (utils.check_answer, against the question's own
answer key, which the practice page never receives), and counts each question's tries.

  POST /api/practices/<quiz_id>/start/              a new run: its id and the questions
  POST /api/practice_attempts/<id>/check/           {question_id, user_answer} -> {correct, tries}
  POST /api/practice_attempts/<id>/finish/          the run is over: each question's tries
  POST /api/quizzes/<quiz_id>/copy_as_practice/     teacher: a practice copy of a quiz, same unit

Teacher app → Utils → Manage Practice Attempts (teachers only):
  GET  /api/practice_attempts/                      every run, newest first, with its counts
  GET  /api/practice_attempts/<id>/questions/       a run's questions: tries, solved, last answer
  POST /api/practice_attempts/bulk_delete/          {ids} -> the runs and their tries deleted
"""
from django.db import transaction
from django.db.models import Count, Max, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response

from english.serializers import QuestionSerializer

from .models import PracticeAttempt, PracticeQuestionAttempt, Question, Quiz
from .utils import check_answer

# The question types a practice has for now. Left out: speech recognition (7), shadowing (9),
# letter cloze (11, which the student app doesn't show), writing (13), speaking (14) and
# phonics (15): they're recorded or open answers, not "try until right".
PRACTICE_FORMATS = (1, 2, 3, 4, 5, 6, 8, 10, 12, 16)


def _practice_questions(quiz):
    return quiz.questions.filter(format__in=PRACTICE_FORMATS).order_by("question_number", "id")


def _summary(attempt):
    rows = attempt.question_attempts.select_related("question").order_by("question__question_number", "question_id")
    return [{"question_id": r.question_id, "question_number": r.question.question_number,
             "tries": r.tries, "solved": r.solved} for r in rows]


@api_view(["POST"])
def start_practice(request, quiz_id):
    quiz = get_object_or_404(Quiz, id=quiz_id)
    if quiz.purpose != "practice":
        return Response({"error": "This is a quiz, not a practice."}, status=400)
    attempt = PracticeAttempt.objects.create(quiz=quiz, user=request.user)
    questions = QuestionSerializer(_practice_questions(quiz), many=True).data
    for q in questions:
        q.pop("answer_key", None)  # the server checks the answers: the page doesn't need the key
    return Response({
        "practice_attempt_id": attempt.id,
        "name": quiz.name,
        "questions": questions,
        "skipped": quiz.questions.exclude(format__in=PRACTICE_FORMATS).count(),
    })


def _own_attempt(request, pk):
    return get_object_or_404(PracticeAttempt, id=pk, user=request.user)


@api_view(["POST"])
def check_practice_answer(request, pk):
    attempt = _own_attempt(request, pk)
    question = get_object_or_404(Question, id=request.data.get("question_id"), quiz_id=attempt.quiz_id,
                                 format__in=PRACTICE_FORMATS)
    user_answer = str(request.data.get("user_answer") or "")
    with transaction.atomic():
        row, _ = PracticeQuestionAttempt.objects.select_for_update().get_or_create(
            practice_attempt=attempt, question=question)
        if row.solved:  # already right (a double click): don't count another try
            return Response({"correct": True, "tries": row.tries})
        try:
            results = check_answer(question.format, user_answer, question.answer_key)
            correct = results.get("error_flag", True) is False
        except Exception:  # an answer the grader can't read (e.g. a blank missing) is wrong
            correct = False
        row.tries += 1
        row.solved = correct
        row.last_answer = user_answer[:1000]
        row.save()
    return Response({"correct": correct, "tries": row.tries})


@api_view(["POST"])
def finish_practice(request, pk):
    attempt = _own_attempt(request, pk)
    if attempt.completed_at is None:
        attempt.completed_at = timezone.now()
        attempt.save(update_fields=["completed_at"])
    return Response({"questions": _summary(attempt)})


@api_view(["POST"])
@permission_classes([IsAdminUser])
def copy_quiz_as_practice(request, quiz_id):
    """A new practice after the quiz's unit's last quiz, with copies of the quiz's questions of the
    types a practice has (numbered 1, 2, ...). The video and reading aren't copied: practices are
    questions only for now. Audio is shared, not copied."""
    quiz = get_object_or_404(Quiz, id=quiz_id)
    sources = list(quiz.questions.filter(format__in=PRACTICE_FORMATS)
                   .order_by("video_segment__segment_number", "question_number", "id"))
    with transaction.atomic():
        last = Quiz.objects.filter(unit_id=quiz.unit_id).aggregate(m=Max("quiz_number"))["m"] or 0
        practice = Quiz.objects.create(
            unit_id=quiz.unit_id, name=f"{quiz.name} (practice)", quiz_number=last + 1,
            quiz_type="questions_only", purpose="practice", description=quiz.description,
        )
        for number, q in enumerate(sources, start=1):
            q.pk = None
            q.id = None
            q._state.adding = True
            q.quiz = practice
            q.video_segment = None
            q.question_number = number
            q.save()
    return Response({
        "id": practice.id, "name": practice.name, "quiz_number": practice.quiz_number,
        "purpose": practice.purpose, "description": practice.description,
        "copied": len(sources), "skipped": quiz.questions.exclude(format__in=PRACTICE_FORMATS).count(),
    }, status=201)


@api_view(["GET"])
@permission_classes([IsAdminUser])
def list_practice_attempts(request):
    """Every practice run, newest first. `questions` is how many questions the practice has now;
    `checked` how many the student answered at least once."""
    attempts = (PracticeAttempt.objects.select_related("quiz", "user").prefetch_related("question_attempts")
                .order_by("-created_at", "-id"))
    sizes = dict(Quiz.objects.filter(purpose="practice")
                 .annotate(n=Count("questions", filter=Q(questions__format__in=PRACTICE_FORMATS)))
                 .values_list("id", "n"))
    rows = []
    for a in attempts:
        qas = list(a.question_attempts.all())
        rows.append({
            "id": a.id, "quiz_id": a.quiz_id, "quiz_name": a.quiz.name, "user_name": a.user.username,
            "created_at": a.created_at, "completed_at": a.completed_at,
            "questions": sizes.get(a.quiz_id, 0),
            "checked": sum(1 for r in qas if r.tries > 0),
            "solved": sum(1 for r in qas if r.solved),
            "first_try": sum(1 for r in qas if r.solved and r.tries == 1),
            "total_tries": sum(r.tries for r in qas),
        })
    return Response(rows)


@api_view(["GET"])
@permission_classes([IsAdminUser])
def practice_attempt_questions(request, pk):
    attempt = get_object_or_404(PracticeAttempt, id=pk)
    rows = attempt.question_attempts.select_related("question").order_by("question__question_number", "question_id")
    return Response([{
        "id": r.id, "question_id": r.question_id, "question_number": r.question.question_number,
        "format": r.question.format, "content": r.question.content,
        "tries": r.tries, "solved": r.solved, "last_answer": r.last_answer, "updated_at": r.updated_at,
    } for r in rows])


@api_view(["POST"])
@permission_classes([IsAdminUser])
def delete_practice_attempts(request):
    ids = [i for i in (request.data.get("ids") or []) if str(i).isdigit()]
    deleted = list(PracticeAttempt.objects.filter(id__in=ids).values_list("id", flat=True))
    PracticeAttempt.objects.filter(id__in=deleted).delete()
    return Response({"deleted": deleted})
