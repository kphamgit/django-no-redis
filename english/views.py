# Create your views here.
from django.shortcuts import render
from api.models import Question, Quiz, Unit, Level, Category, QuizAttempt, QuestionAttempt, VideoSegment, Assignment, AssignmentStudent, Card
from .serializers import CategorySerializer, UnitSerializer, QuizSerializer, QuestionSerializer, CardSerializer, \
    LevelSerializer, VideoSegmentSerializer, VideoSegmentIdSerializer
from api.serializers import QuizAttemptSerializer, QuestionAttemptSerializer, CategoryWithUnitsSerializer, \
    LevelWithCategoriesSerializer, UnitWithQuizzesSerializer
from .serializers import UserSerializer
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import F, Max
from rest_framework import generics
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated, AllowAny, IsAdminUser

from .utils import synthesize_azure_audio, get_s3_audio_url
from .vietdict import TIMEOUT, VietDictUnavailable, call, unavailable


import boto3
from botocore.config import Config # ⬅️ Import this

from django.conf import settings

from django.views.decorators.csrf import csrf_exempt

import os
import json

# Create your views here.
   
#  VIEWS

from django.http import JsonResponse, StreamingHttpResponse, HttpResponse
from django.views.decorators.csrf import get_token

class CategoryCreateView(generics.CreateAPIView):
    serializer_class = CategorySerializer
    permission_classes = [IsAuthenticated]
    queryset = Category.objects.all()  # Add this line
    def perform_create(self, serializer):
        if serializer.is_valid():
            serializer.save(
                category_number=self.request.data.get('category_number'),
                name=self.request.data.get('name')
            )
        else:
            print(serializer.errors)

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def create_example(request):
    """{sense_id, sentence}: adds an example to a sense (VietDictionary)."""
    return _pass("POST", "/v1/examples", _body(request))


class LevelListView(generics.ListAPIView):
    serializer_class = LevelSerializer  # Use the serializer with sub_categories by default
    permission_classes = [IsAuthenticated]
    
    def get_queryset(self):
        # Fetch all categories, prefetching sub_categories for optimization
        return Level.objects.order_by('level_number')
    
class UserListView(generics.ListAPIView):
    serializer_class = UserSerializer  # Use the serializer with sub_categories by default
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        # Fetch all categories, prefetching sub_categories for optimization
        return User.objects.select_related('profile__group').order_by('id')


def _level_from(value):
    """(the level: a whole number from 0, or None for null/"", and an error message or None)."""
    if value in (None, ""):
        return None, None
    try:
        level = int(str(value).strip())
    except (TypeError, ValueError):
        return None, "Level must be a whole number."
    if level < 0:
        return None, "Level can't be negative."
    return level, None


def _group_from(value):
    """(the Group with this id, or None for null/"", and an error message or None)."""
    from api.models import Group
    if value in (None, ""):
        return None, None
    try:
        return Group.objects.get(pk=int(value)), None
    except (TypeError, ValueError, Group.DoesNotExist):
        return None, "That group doesn't exist (it may have been deleted)."


class UserCreateView(generics.CreateAPIView):
    serializer_class = UserSerializer
    permission_classes = [IsAdminUser]

    def create(self, request, *args, **kwargs):
        # The frontend sends the username as "name".
        username = (request.data.get('name') or request.data.get('username') or '').strip()
        password = request.data.get('password') or ''
        if not username or not password:
            return Response({"error": "name and password are required."}, status=400)
        if User.objects.filter(username=username).exists():
            return Response({"error": f"User '{username}' already exists."}, status=400)
        group, error = _group_from(request.data.get('group'))
        if error:
            return Response({"error": error}, status=400)
        if group is None:
            return Response({"error": "Choose a group for the new user."}, status=400)
        level, error = _level_from(request.data.get('level'))
        if error:
            return Response({"error": error}, status=400)
        user = User(username=User.normalize_username(username))
        user.set_password(password)  # hashes it (never store it in plain text)
        user.initial_group = group   # for the profile that api/signals.py makes
        user.save()
        if level is not None:
            profile = _profile_of(user)
            profile.level = level
            profile.save(update_fields=["level"])
        return Response(UserSerializer(user).data, status=201)



class CategoryListView(generics.ListAPIView):
    serializer_class = CategorySerializer  # Use the serializer with sub_categories by default
    permission_classes = [IsAuthenticated]
    def get_queryset(self):
        # Fetch all categories, prefetching sub_categories for optimization, filter by pk
        pk = self.kwargs.get('pk')
        return Category.objects.filter(level_id=pk).order_by('category_number')

class UnitListView(generics.ListAPIView):
    serializer_class = UnitSerializer  # Use the serializer with sub_categories by default
    permission_classes = [IsAuthenticated]
    def get_queryset(self):
        pk = self.kwargs.get('pk')
        # Fetch all categories, prefetching sub_categories for optimization
        return Unit.objects.filter(category_id=pk).order_by('unit_number')
    
class QuizListView(generics.ListAPIView):
    serializer_class = QuizSerializer  # Use the serializer with sub_categories by default
    permission_classes = [IsAuthenticated]
    def get_queryset(self):
        # Fetch all categories, prefetching sub_categories for optimization
        pk = self.kwargs.get('pk')
        return Quiz.objects.filter(unit_id=pk).order_by('quiz_number')


class VideoSegmentListView(generics.ListAPIView):
    serializer_class = VideoSegmentSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        pk = self.kwargs.get('pk')
        query_set = VideoSegment.objects.filter(quiz_id=pk).prefetch_related('video_segment_questions').order_by('segment_number')
        return query_set

class QuestionListView(generics.ListAPIView):
    serializer_class = QuestionSerializer
    permission_classes = [IsAuthenticated]
    #permission_classes = [AllowAny]

    def get_queryset(self):
        pk = self.kwargs.get('pk')
        queryset = Question.objects.filter(quiz_id=pk).select_related('audio').order_by('question_number')
        return queryset

class QuestionPartialListView(generics.GenericAPIView):
    serializer_class = QuestionSerializer
    permission_classes = [IsAuthenticated]

    
    def post(self, request, *args, **kwargs):
        pk = self.kwargs.get('pk')
        # starting_question_number = self.kwargs.get('starting_question_number')
        
        data = json.loads(request.body)
        quiz_attempt_id = data.get('quiz_attempt_id', 'default_id')
        
        questions = Question.objects.filter(
            quiz_id=pk,
            question_number__gte=starting_question_number
        ).select_related('audio').order_by('question_number')[:3]
        
        has_more = Question.objects.filter(
            quiz_id=pk,
            question_number__gt=starting_question_number + 2
        ).exists() if questions else False
        
        # if no more questions, retrieve quiz attempt
        if not has_more:
            try:
                quiz_attempt = QuizAttempt.objects.get(id=quiz_attempt_id)
                # retrieve errorneous question attempts for this quiz attempt
                erroneous_question_attempts = quiz_attempt.errorneous_questions.split(",") if quiz_attempt.errorneous_questions else []
                
                
            except QuizAttempt.DoesNotExist:
                print(f"QuestionPartialListView Quiz attempt with ID {quiz_attempt_id} not found.")
                
        return Response({
            "questions": QuestionSerializer(questions, many=True).data,
            "has_more": has_more,
        })
        
class QuestionRangeListView(generics.GenericAPIView):
    serializer_class = QuestionSerializer
    permission_classes = [IsAuthenticated]

    
    def post(self, request, *args, **kwargs):
        pk = self.kwargs.get('pk')
        starting_question_number = self.kwargs.get('starting_question_number')
        number_of_questions = self.kwargs.get('number_of_questions')
        
        #data = json.loads(request.body)
        #quiz_attempt_id = data.get('quiz_attempt_id', 'default_id')
        
        questions = Question.objects.filter(
            quiz_id=pk,
            question_number__gte=starting_question_number
        ).select_related('audio').order_by('question_number')[:number_of_questions]
        
        if questions.exists():
            return Response({
            "questions": QuestionSerializer(questions, many=True).data,
        })
        else:
            return Response({"questions": None})

        

      
class QuestionCreateView(generics.ListCreateAPIView):
    serializer_class = QuestionSerializer
    permission_classes = [IsAuthenticated]
    
    def perform_create(self, serializer):
        if serializer.is_valid():
            #serializer.save()
            #kpham: NO NEED for explicit fields since all are included in serializer
            # "Insert after": make room for the new question by shifting every question in
            # this quiz whose number is >= the requested number up by 1, so there are no
            # duplicate question_numbers. (For an append, the requested number is beyond all
            # existing questions, so nothing is shifted.)
            quiz_id = self.request.data.get('quiz_id')
            question_number = self.request.data.get('question_number')
            if quiz_id is not None and question_number is not None:
                Question.objects.filter(
                    quiz_id=quiz_id,
                    question_number__gte=int(question_number),
                ).update(question_number=F('question_number') + 1)
            serializer.save(
                question_number=self.request.data.get('question_number'),
                format=self.request.data.get('format'),
                content=self.request.data.get('content'),
                content_language=self.request.data.get('content_language', 'en'),
                quiz_id=self.request.data.get('quiz_id'),
                # As validated: an IPA Cloze's (16) key is made from its content (QuestionSerializer.validate).
                answer_key=serializer.validated_data.get('answer_key', self.request.data.get('answer_key')),
                instructions=self.request.data.get('instructions'),
                prompt=self.request.data.get('prompt'),
                button_cloze_options=self.request.data.get('button_cloze_options', None),
                video_segment_id=self.request.data.get('video_segment_id', None),
            )
            # Word Scramble (6) chips get word audio; Button Select (3) buttons don't (they play no sound).
            if self.request.data.get('format') == '6':
                if self.request.data.get('content_language') in ['en', 'fr']:
                    scrambled_words = self.request.data.get('content').split("/")
                    for word in scrambled_words:
                        make_word_audio(word, self.request.data.get('content_language', 'en'))
                    
            if self.request.data.get('format') == '2':   # button_select or button_select_cloze
                if (self.request.data.get('content_language') in ['en', 'fr']):
                    cloze_options = self.request.data.get('button_cloze_options', None)
                    if cloze_options:
                        cloze_options_list = cloze_options.split("/")
                        for option in cloze_options_list:
                            make_word_audio(option, self.request.data.get('content_language', 'en'))
                        
        else:
            print(serializer.errors)

    #fields = ["id", "unit_id", "name", "quiz_number", "questions"]
class QuizCreateView(generics.ListCreateAPIView):
    serializer_class = QuizSerializer
    permission_classes = [IsAuthenticated]

    def perform_create(self, serializer):
        if serializer.is_valid():
            serializer.save(
                unit_id=self.request.data.get('unit_id'),
                name=self.request.data.get('name'),
                video_url=self.request.data.get('video_url'),
                quiz_number=self.request.data.get('quiz_number'),
            )
        else:
            print(serializer.errors)
            
class CardCreateView(generics.ListCreateAPIView):
    # Cards are global: GET lists every card, POST creates one.
    queryset = Card.objects.all().order_by('id')
    serializer_class = CardSerializer
    permission_classes = [IsAuthenticated]

    def create(self, request, *args, **kwargs):
        # A card can be created from a dictionary sense (sense_id given) or standalone (NewCard).
        # When a sense_id is given, the card is idempotent ON THE SENSE: one card per sense, so
        # re-posting returns the existing row and definition edits don't create duplicates.
        # Without a sense_id, fall back to idempotency on (text, definition).
        text = (request.data.get("text") or "").strip()
        definition = (request.data.get("definition") or "").strip()
        part_of_speech = (request.data.get("part_of_speech") or "").strip()
        sense_id = request.data.get("sense_id") or None
        if not text:
            return Response({"error": "text is required"}, status=400)

        defaults = {
            "text": text,
            "definition": definition,
            "part_of_speech": part_of_speech,
            "difficulty": request.data.get("difficulty", 0),
        }
        if sense_id:
            card, created = Card.objects.get_or_create(
                sense_id=sense_id,
                defaults=defaults,
            )
        else:
            card, created = Card.objects.get_or_create(
                text=text,
                definition=definition,
                sense_id__isnull=True,
                defaults=defaults,
            )
        return Response(CardSerializer(card).data, status=201 if created else 200)

class VideoSegmentCreateView(generics.ListCreateAPIView):
    from .serializers import VideoSegmentSerializer
    serializer_class = VideoSegmentSerializer
    permission_classes = [IsAuthenticated]

    def perform_create(self, serializer):
        if serializer.is_valid():
            serializer.save(
                quiz_id=self.request.data.get('quiz_id'),
                start_time=self.request.data.get('start_time'),
                end_time=self.request.data.get('end_time'),
               
            )
        else:
            print(serializer.errors)

    
class UnitCreateView(generics.ListCreateAPIView):
    serializer_class = UnitSerializer
    permission_classes = [IsAuthenticated]

    def perform_create(self, serializer):

        if serializer.is_valid():
            serializer.save(
                category_id=self.request.data.get('category_id'),
                unit_number=self.request.data.get('unit_number'),
                name=self.request.data.get('name')
            )
        else:
            print(serializer.errors)
  
           
@api_view(["GET"])
@permission_classes([IsAdminUser])  # teacher app → Utils → Manage Quiz Attempts
def quiz_attempt_get_question_attempts(request, pk):
    """
    List all question attempts for a quiz attempt
    """
    try:
        quiz_attempt = QuizAttempt.objects.get(id=pk)
        question_attempts = QuestionAttempt.objects.filter(quiz_attempt_id=quiz_attempt.id).order_by('id')
         # Serialize the question attempts
        serializer = QuestionAttemptSerializer(question_attempts, many=True)
        return Response(serializer.data)
    except QuizAttempt.DoesNotExist:
        return Response({"error": "Quiz attempt not found."}, status=404)
    
    
@api_view(["GET"])
@permission_classes([IsAdminUser])  # teacher app → Utils → Manage Quiz Attempts
def quiz_attempt_list(request):
    """
    List all quiz attempts, newest first.
    """
    quiz_attempts = QuizAttempt.objects.order_by("-created_at", "-id")
    serializer = QuizAttemptSerializer(quiz_attempts, many=True)
    return Response(serializer.data)

@api_view(["DELETE"])
@permission_classes([IsAdminUser])
def quiz_attempt_delete(request, pk):
    try:
        quiz_attempt = QuizAttempt.objects.get(id=pk)
        quiz_attempt.delete()
        return Response({"message": "Quiz attempt deleted successfully."})
    except QuizAttempt.DoesNotExist:
        return Response({"error": "Quiz attempt not found."}, status=404)
    
@api_view(["POST"])
@permission_classes([IsAdminUser])  # teacher app → Utils → Manage Quiz Attempts
def quiz_attempt_bulk_delete(request):
   
    # request data : {'ids': ['18']}
    ids = request.data.get('ids')
    deleted_count = 0
    for quiz_attempt_id in ids:
        try:
            quiz_attempt = QuizAttempt.objects.get(id=quiz_attempt_id)
            quiz_attempt.delete()
            deleted_count += 1
        except QuizAttempt.DoesNotExist:
            print(f"Quiz_attempt_bulk_delete. Quiz attempt with ID {quiz_attempt_id} not found.")
    return Response({"message": f"{deleted_count} quiz attempts deleted successfully."})


@api_view(["POST"])
@permission_classes([IsAdminUser])
def user_bulk_delete(request):
    # request data: {'ids': ['3', '7', ...]}
    ids = request.data.get('ids', [])
    deleted_ids = []
    skipped_ids = []
    for user_id in ids:
        try:
            user = User.objects.get(id=user_id)
        except User.DoesNotExist:
            print(f"user_bulk_delete. User with ID {user_id} not found.")
            continue
        # Never delete the currently-logged-in user or a superuser.
        if user.pk == request.user.pk or user.is_superuser:
            skipped_ids.append(str(user_id))
            continue
        user.delete()
        deleted_ids.append(str(user_id))
    message = f"{len(deleted_ids)} user(s) deleted."
    if skipped_ids:
        message += f" {len(skipped_ids)} skipped (current user or superuser)."
    return Response({"message": message, "deleted_ids": deleted_ids, "skipped_ids": skipped_ids})


def _profile_of(user):
    """The user's Profile, made if missing. user.profile itself (not a second copy), as the User
    post_save signal has already loaded and cached it: changes to a copy wouldn't show in
    _user_detail_payload."""
    from api.models import Profile
    try:
        return user.profile
    except Profile.DoesNotExist:
        profile = Profile.objects.create(user=user)
        user.profile = profile
        return profile


def _user_detail_payload(user):
    profile = getattr(user, 'profile', None)
    return {
        "id": user.id,
        "username": user.username,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "email": user.email,
        "is_staff": user.is_staff,
        "student_staff": bool(getattr(profile, 'student_staff', False)),
        "group": getattr(profile, 'group_id', None),  # the user's Group id, or None
        "level": getattr(profile, 'level', None),      # a whole number, or None (not set)
        # The parents' addresses, emailed assigned quiz results (api/parent_emails.py); [] = none.
        "parent_emails": list(getattr(profile, 'parent_emails', None) or []),
    }


@api_view(["GET"])
@permission_classes([IsAdminUser])
def get_user_detail(request, user_id):
    """Editable profile fields for a single user (admin only)."""
    try:
        user = User.objects.get(id=user_id)
    except User.DoesNotExist:
        return Response({"error": "User not found."}, status=404)
    return Response(_user_detail_payload(user))


@api_view(["PATCH", "POST"])
@permission_classes([IsAdminUser])
def update_user(request, user_id):
    """Update a user's username, first_name, last_name, email, is_staff, student_staff, group
    (a Group id, or null for none: staff only, as every student is in a group), level (a whole
    number from 0, or null for none) and parent_emails (a list of addresses, or a string of them
    one per line or comma separated; [] for none) (admin only)."""
    try:
        user = User.objects.get(id=user_id)
    except User.DoesNotExist:
        return Response({"error": "User not found."}, status=404)

    data = request.data
    # Checked first, so a bad level or group saves nothing.
    level_given = "level" in data
    new_level, error = _level_from(data.get("level")) if level_given else (None, None)
    if error:
        return Response({"error": error}, status=400)
    parent_emails_given = "parent_emails" in data
    if parent_emails_given:
        from api.parent_emails import clean_parent_emails
        try:
            new_parent_emails = clean_parent_emails(data.get("parent_emails"))
        except ValueError as e:
            return Response({"error": str(e)}, status=400)
    group_given = "group" in data
    old_group = getattr(getattr(user, 'profile', None), 'group', None)
    new_group = old_group
    if group_given:
        new_group, error = _group_from(data.get("group"))
        if error:
            return Response({"error": error}, status=400)
    new_is_staff = data.get("is_staff", user.is_staff)
    if isinstance(new_is_staff, str):
        new_is_staff = new_is_staff.lower() == "true"
    if (group_given or "is_staff" in data) and new_group is None and not new_is_staff:
        from api.models import Profile
        return Response({"error": Profile.STUDENT_NEEDS_GROUP}, status=400)
    if group_given:
        from api.live_groups import move_refused
        refused = move_refused(user.username, old_group, new_group)
        if refused:
            return Response({"error": refused}, status=409)
    if "username" in data:
        new_username = (data.get("username") or "").strip()
        if not new_username:
            return Response({"error": "Username cannot be empty."}, status=400)
        if User.objects.filter(username=new_username).exclude(id=user.id).exists():
            return Response({"error": f"Username '{new_username}' is already taken."}, status=400)
        user.username = new_username
    if "first_name" in data:
        user.first_name = (data.get("first_name") or "").strip()
    if "last_name" in data:
        user.last_name = (data.get("last_name") or "").strip()
    if "email" in data:
        user.email = (data.get("email") or "").strip()
    if "is_staff" in data:
        # Prevent self-lockout: an admin cannot strip their own staff access.
        if user.pk == request.user.pk and not new_is_staff:
            return Response({"error": "You cannot remove your own staff access."}, status=400)
        user.is_staff = bool(new_is_staff)

    user.save()

    if "student_staff" in data:
        new_student_staff = data.get("student_staff")
        if isinstance(new_student_staff, str):
            new_student_staff = new_student_staff.lower() == "true"
        profile = _profile_of(user)
        profile.student_staff = bool(new_student_staff)
        profile.save()

    if level_given:
        profile = _profile_of(user)
        profile.level = new_level
        profile.save(update_fields=["level"])

    if parent_emails_given:
        profile = _profile_of(user)
        profile.parent_emails = new_parent_emails
        profile.save(update_fields=["parent_emails"])

    if group_given:
        profile = _profile_of(user)
        profile.group = new_group
        profile.save(update_fields=["group"])  # if it changed, api/signals.py tells whoever is online
        from api.live_groups import sync_user_groups
        sync_user_groups()  # also when only the username changed: the live-quiz server goes by it

    return Response(_user_detail_payload(user))


        
class CategoryCreateView(generics.ListCreateAPIView):
    serializer_class = CategorySerializer
    permission_classes = [IsAuthenticated]

    def perform_create(self, serializer):
        if serializer.is_valid():
            serializer.save(
                level_id=self.request.data.get('level_id'),
                category_number=self.request.data.get('category_number'),
                name=self.request.data.get('name')
            )
        else:
            print(serializer.errors)

class LevelCreateView(generics.CreateAPIView):
    serializer_class = LevelSerializer
    permission_classes = [IsAuthenticated]

    def perform_create(self, serializer):
        if serializer.is_valid():
            serializer.save(level_number=self.request.data.get('level_number'),
                name=self.request.data.get('name')
            )
        else:
            print(serializer.errors)

# EDIT/UPDATE VIEWS

class QuestionCloneView(generics.CreateAPIView):
    serializer_class = QuestionSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        question_id = self.kwargs.get('pk')
        queryset = Question.objects.filter(id=question_id)
        return queryset
    
    def create(self, request, *args, **kwargs):
        original_question = self.get_queryset().first()
        if original_question:
            # "Insert after": shift every question in this quiz whose number is greater than
            # the original up by 1, so the clone can take original_number + 1 with no duplicates.
            Question.objects.filter(
                quiz_id=original_question.quiz_id,
                question_number__gt=original_question.question_number,
            ).update(question_number=F('question_number') + 1)
            cloned_question = Question.objects.create(
                quiz_id=original_question.quiz_id,
                question_number=original_question.question_number + 1,
                format=original_question.format,
                content=original_question.content,
                answer_key=original_question.answer_key,
                instructions=original_question.instructions,
                prompt=original_question.prompt,
                audio_id=original_question.audio_id,  # the clone shares the audio
                button_cloze_options=original_question.button_cloze_options,
                video_segment_id=original_question.video_segment_id,
                timeout = original_question.timeout,
                # How a Shadowing, Speaking or Phonics question is scored (e.g. its target sound).
                hide_text=original_question.hide_text,
                scoring_options=original_question.scoring_options,
            )
            return Response(QuestionSerializer(cloned_question).data, status=201)
        
        return Response({"error": "Original question not found."}, status=404)

    

@api_view(["POST"])
@permission_classes([IsAdminUser])
def clone_quiz(request, pk):
    """Teacher app → Quizzes → Clone: a copy of the quiz named "<name> (copy)", right after it in its
    unit (the later quizzes move down one), with copies of its video segments and questions (the
    questions keep pointing at the copied segments, and share their audio). Attempts and
    assignments are not copied."""
    try:
        original = Quiz.objects.get(id=pk)
    except Quiz.DoesNotExist:
        return Response({"error": "Quiz not found."}, status=404)
    with transaction.atomic():
        Quiz.objects.filter(unit_id=original.unit_id, quiz_number__gt=original.quiz_number) \
            .update(quiz_number=F("quiz_number") + 1)
        clone = Quiz.objects.get(id=pk)
        clone.pk = None
        clone.name = f"{original.name} (copy)"[:100]
        clone.quiz_number = original.quiz_number + 1
        clone.save()
        segment_ids = {}
        for segment in original.video_segments.order_by("id"):
            old_id = segment.id
            segment.pk = None
            segment.quiz = clone
            segment.save()
            segment_ids[old_id] = segment.id
        for question in original.questions.order_by("question_number", "id"):
            question.pk = None
            question.quiz = clone
            question.video_segment_id = segment_ids.get(question.video_segment_id)
            question.save()
    return Response({
        "id": clone.id,
        "name": clone.name,
        "quiz_number": clone.quiz_number,
        "questions": clone.questions.count(),
    }, status=201)


class QuestionEditView(generics.RetrieveUpdateAPIView):
    serializer_class = QuestionSerializer
    permission_classes = [IsAuthenticated]
    #queryset = Question.objects.filter(question_id=question_id)  # Add this line
    def perform_update(self, serializer):
        if serializer.is_valid():
            # Print the validated data that will be saved to the database
            # Save the validated data to the database
            # kpham: NO NEED for explicit fields since all are included in serializer
            # however, video_segment_id is nullable, so we handle it separately
            # because it is included in validated_data only if not null
            serializer.save(video_segment_id=self.request.data.get('video_segment_id', None),)
            
            # Word Scramble (6) chips get word audio; Button Select (3) buttons don't (they play no sound).
            if self.request.data.get('format') == '6':
                if self.request.data.get('content_language') in ['en', 'fr']:
                    scrambled_words = self.request.data.get('content').split("/")
                    for word in scrambled_words:
                        make_word_audio(word, self.request.data.get('content_language', 'en'))
                    
            if self.request.data.get('format') == '2':   # button_select or button_select_cloze
                if (self.request.data.get('content_language') in ['en', 'fr']):
                    cloze_options = self.request.data.get('button_cloze_options', None)
                    if cloze_options:
                        cloze_options_list = cloze_options.split("/")
                        for option in cloze_options_list:
                            make_word_audio(option, self.request.data.get('content_language', 'en'))
            

        else:
            print("Serializer errors:", serializer.errors)
            
    def get_queryset(self):
        question_id = self.kwargs.get('pk')
        #queryset = Unit.objects.filter(sub_category_id=sub_category_id).prefetch_related('quizzes')
        queryset = Question.objects.filter(id=question_id)
        return queryset
    
class QuizEditView(generics.RetrieveUpdateAPIView):
    serializer_class = QuizSerializer
    permission_classes = [IsAuthenticated]
    #queryset = Question.objects.filter(question_id=question_id)  # Add this line
    def perform_update(self, serializer):
        if serializer.is_valid():
            # Only the fields sent are changed (a PATCH of just the timeout keeps the name).
            serializer.save()
        else:
            print(serializer.errors)
            
    def get_queryset(self):
        quiz_id = self.kwargs.get('pk')
        #queryset = Unit.objects.filter(sub_category_id=sub_category_id).prefetch_related('quizzes')
        queryset = Quiz.objects.filter(id=quiz_id)
        return queryset
    
class QuizRetrieveView(generics.RetrieveAPIView):
    serializer_class = QuizSerializer

    def get_queryset(self):
        quiz_id = self.kwargs.get('pk')
        queryset = Quiz.objects.filter(id=quiz_id)
        return queryset
    
class LevelRetrieveView(generics.RetrieveAPIView):
    # serializer_class = LevelSerializer
    serializer_class = LevelWithCategoriesSerializer   # only return id field
    """
     levels = Level.objects.order_by('level_number')
    serializer = LevelWithCategoriesSerializer(levels, many=True)
    print("******** level_list serializer.data:", serializer.data)
    """

    def get_queryset(self):
        level_id = self.kwargs.get('pk')
        queryset = Level.objects.filter(id=level_id).prefetch_related('categories')
        return queryset
   
class CategoryRetrieveView(generics.RetrieveAPIView):
    # serializer_class = LevelSerializer
    serializer_class = CategoryWithUnitsSerializer   # only return id field
    """
     levels = Level.objects.order_by('level_number')
    serializer = LevelWithCategoriesSerializer(levels, many=True)
    print("******** level_list serializer.data:", serializer.data)
    """

    def get_queryset(self):
        category_id = self.kwargs.get('pk')
        queryset = Category.objects.filter(id=category_id).prefetch_related('units')
        return queryset
   
class UnitRetrieveView(generics.RetrieveAPIView):
    # serializer_class = LevelSerializer
    serializer_class = UnitWithQuizzesSerializer   # only return id field

    def get_queryset(self):
        unit_id = self.kwargs.get('pk')
        queryset = Unit.objects.filter(id=unit_id).prefetch_related('quizzes')
        return queryset
   
   
class VideoSegmentRetrieveView(generics.RetrieveAPIView):
    #serializer_class = VideoSegmentSerializer
    serializer_class = VideoSegmentSerializer   # only return id field
    permission_classes = [IsAuthenticated]
   
    def get_queryset(self):
        pk = self.kwargs.get('pk')
        #("VideoSegmentRetrieveView ****** get_queryset, segment_number:", segment_number)
        queryset = VideoSegment.objects.filter(pk=pk)
        return queryset
    
class VideoSegmentRetrieveByNumberView(generics.RetrieveAPIView):
    serializer_class = VideoSegmentSerializer
    # serializer_class = VideoSegmentIdSerializer   # only return id field
    permission_classes = [IsAuthenticated]
    lookup_field = 'segment_number'

    def get_queryset(self):
        quiz = self.kwargs.get('pk')
        # since segment_number is not unique across all video segments, we filter by quiz_id first, then segment_number
        temp_queryset = VideoSegment.objects.filter(quiz_id=quiz)
        # then we will use lookup_field to filter by segment_number
        queryset = temp_queryset.filter(segment_number=self.kwargs.get('segment_number'))
        #segment_number = self.kwargs.get('segment_number')
        #("VideoSegmentRetrieveView ****** get_queryset, segment_number:", segment_number)
        #queryset = VideoSegment.objects.filter(segment_number=segment_number)
        return queryset
    
class VideoSegmentEditView(generics.RetrieveUpdateAPIView):
    serializer_class = VideoSegmentSerializer
    permission_classes = [IsAuthenticated]

    def perform_update(self, serializer):
        if serializer.is_valid():
            serializer.save(
                start_time=self.request.data.get('start_time'),
                end_time=self.request.data.get('end_time'),
           
            )
        else:
            print(serializer.errors)
            
    def get_queryset(self):
        video_segment_id = self.kwargs.get('pk')
        #queryset = Unit.objects.filter(sub_category_id=sub_category_id).prefetch_related('quizzes')
        queryset = VideoSegment.objects.filter(id=video_segment_id)
        return queryset
    
class UnitEditView(generics.RetrieveUpdateAPIView):
    serializer_class = UnitSerializer
    permission_classes = [IsAuthenticated]
    #queryset = Question.objects.filter(question_id=question_id)  # Add this line
    def perform_update(self, serializer):
        if serializer.is_valid():
            serializer.save(
                name=self.request.data.get('name'),
            )
        else:
            print(serializer.errors)
            
    def get_queryset(self):
        unit_id = self.kwargs.get('pk')
        #queryset = Unit.objects.filter(sub_category_id=sub_category_id).prefetch_related('quizzes')
        queryset = Unit.objects.filter(id=unit_id)
        return queryset


class CategoryEditView(generics.RetrieveUpdateAPIView):
   
    serializer_class = CategorySerializer
    permission_classes = [IsAuthenticated]
    def perform_update(self, serializer):
        if serializer.is_valid():
            serializer.save(
                name=self.request.data.get('name'),
            )
        else:
            print(serializer.errors)
            
    def get_queryset(self):
        category_id = self.kwargs.get('pk')
        queryset = Category.objects.filter(id=category_id)
        return queryset

class LevelEditView(generics.RetrieveUpdateAPIView):
    serializer_class = LevelSerializer
    permission_classes = [IsAuthenticated]
    def perform_update(self, serializer):
        if serializer.is_valid():
            serializer.save(
                name=self.request.data.get('name'),
            )
        else:
            print(serializer.errors)
            
    def get_queryset(self):
        level_id = self.kwargs.get('pk')
        #queryset = Unit.objects.filter(sub_category_id=sub_category_id).prefetch_related('quizzes')
        queryset = Level.objects.filter(id=level_id)
        return queryset
    
from rest_framework.response import Response
from rest_framework.views import APIView

# renumber views
class LevelRenumberView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        id_numbers = self.request.data.get('id_number_pairs')
        # Convert the JSON string representation of the list to an actual list
        import ast
        id_numbers = ast.literal_eval(id_numbers)
        
        for index, level_id in enumerate(id_numbers, start=1):  # Start numbering from 1
            try:
                level = Level.objects.get(id=level_id)
                level.level_number = index  # Use the index as the new number
                level.save()
            except Level.DoesNotExist:
                print(f"Level with ID {level_id} does not exist.")
                
        return Response({"message": "Level renumbered successfully."})

class CategoryRenumberView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        id_numbers = self.request.data.get('id_number_pairs')
        # Convert the JSON string representation of the list to an actual list
        import ast
        id_numbers = ast.literal_eval(id_numbers)
        
        for index, category_id in enumerate(id_numbers, start=1):  # Start numbering from 1
            try:
                category = Category.objects.get(id=category_id)
                category.category_number = index  # Use the index as the new number
                category.save()
            except Category.DoesNotExist:
                print(f"Category with ID {category_id} does not exist.")
                
        return Response({"message": "Category renumbered successfully."})
            
class UnitRenumberView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        id_numbers = self.request.data.get('id_number_pairs')
        # Convert the JSON string representation of the list to an actual list
        import ast
        id_numbers = ast.literal_eval(id_numbers)
        
        for index, unit_id in enumerate(id_numbers, start=1):  # Start numbering from 1
           
            try:
                unit = Unit.objects.get(id=unit_id)
                unit.unit_number = index  # Use the index as the new number
                unit.save()
            except Unit.DoesNotExist:
                print(f"Unit with ID {unit_id} does not exist.")
                
        return Response({"message": "Units renumbered successfully."})
            

class QuizRenumberView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        id_numbers = self.request.data.get('id_number_pairs')
        # Convert the JSON string representation of the list to an actual list
        import ast
        id_numbers = ast.literal_eval(id_numbers)
        
        for index, quiz_id in enumerate(id_numbers, start=1):  # Start numbering from 1
        
            try:
                quiz = Quiz.objects.get(id=quiz_id)
                quiz.quiz_number = index  # Use the index as the new number
                quiz.save()
            except Quiz.DoesNotExist:
                print(f"Quiz with ID {quiz_id} does not exist.")
                
        return Response({"message": "Questions renumbered successfully."})
            
class VideoSegmentRenumberView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        #request data: {'data_type': 'question', 'id_number_pairs': '[10,4,5,6]'}
        id_numbers = self.request.data.get('id_number_pairs')
        # Convert the string representation of the list to an actual list
        import ast
        id_numbers = ast.literal_eval(id_numbers)
      
        for index, video_segment_id in enumerate(id_numbers, start=1):  # Start numbering from 1
            #question_id = question_id
            try:
                video_segment = VideoSegment.objects.get(id=video_segment_id)
                video_segment.segment_number = index  # Use the index as the new number
                video_segment.save()
            except VideoSegment.DoesNotExist:
                print(f"Video Segment with ID {video_segment_id} does not exist.")
                
        return Response({"message": "VideoSegments renumbered successfully."})
    
class QuestionRenumberView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        #request data: {'data_type': 'question', 'id_number_pairs': '[10,4,5,6]'}
        id_numbers = self.request.data.get('id_number_pairs')
        # Convert the string representation of the list to an actual list
        import ast
        id_numbers = ast.literal_eval(id_numbers)
      
        for index, question_id in enumerate(id_numbers, start=1):  # Start numbering from 1
            #question_id = question_id
            try:
                question = Question.objects.get(id=question_id)
                question.question_number = index  # Use the index as the new number
                question.save()
            except Question.DoesNotExist:
                print(f"Question with ID {question_id} does not exist.")
                
        return Response({"message": "Questions renumbered successfully."})
            
#from django.apps import apps
    
class ItemDeleteView(generics.DestroyAPIView):
    serializer_class = QuizSerializer
    permission_classes = [IsAuthenticated]
    
    def get_queryset(self):
        id = self.kwargs.get('pk')
        # retrieve data_type from query parameters
        
        data_type = self.request.query_params.get('data_type', 'question').lower() # Default to 'question' if not provided
        #data_type = self.request.data.get('data_type', 'Question') # Default to 'Question' if not provided
        queryset = None
        if data_type == 'question':
            queryset = Question.objects.filter(id=id) 
        elif data_type == 'quiz':
            queryset = Quiz.objects.filter(id=id)
        elif data_type == 'unit':
            queryset = Unit.objects.filter(id=id)
        elif data_type == 'level':
            queryset = Level.objects.filter(id=id)
        elif data_type == 'category':
            queryset = Category.objects.filter(id=id)
        elif data_type == 'video_segment':
            queryset = VideoSegment.objects.filter(id=id)
            
        

        return queryset

    def perform_destroy(self, instance):
        data_type = self.request.query_params.get('data_type', 'question').lower()
        if data_type == 'question':
            # Capture before deleting, then close the gap: shift every later question in this
            # quiz down by 1 so question numbers stay sequential (mirrors the insert/clone shift).
            quiz_id = instance.quiz_id
            deleted_number = instance.question_number
            instance.delete()
            Question.objects.filter(
                quiz_id=quiz_id,
                question_number__gt=deleted_number,
            ).update(question_number=F('question_number') - 1)
        else:
            instance.delete()

@api_view(["POST"])
@permission_classes([IsAdminUser])
def move_quiz(request, pk):
    """Teacher app → Quizzes → Move: the quiz, with its questions, goes to another unit, after that
    unit's last quiz. Its assignments get the new unit's category (the student app opens an
    assignment at /categories/<category_id>/...)."""
    try:
        quiz = Quiz.objects.get(id=pk)
    except Quiz.DoesNotExist:
        return Response({"error": "Quiz not found."}, status=404)
    try:
        unit = Unit.objects.select_related("category").get(id=request.data.get("new_unit_id"))
    except (Unit.DoesNotExist, ValueError, TypeError):
        return Response({"error": "Choose the unit to move the quiz to."}, status=400)
    if unit.id == quiz.unit_id:
        return Response({"error": "The quiz is already in that unit."}, status=400)
    with transaction.atomic():
        last = Quiz.objects.filter(unit=unit).aggregate(m=Max("quiz_number"))["m"] or 0
        quiz.unit = unit
        quiz.quiz_number = last + 1
        quiz.save(update_fields=["unit", "quiz_number"])
        Assignment.objects.filter(quiz=quiz).update(category_id=unit.category_id)
    return Response({
        "message": f"Quiz {quiz.name} moved to {unit.name}.",
        "quiz_number": quiz.quiz_number,
    })


@api_view(["POST"])
@permission_classes([IsAdminUser])
def move_unit(request, pk):
    """Teacher app → Units → Move: the unit, with all its quizzes, goes to another category, after
    that category's last unit. The quizzes' assignments get the new category too (the student app
    opens an assignment at /categories/<category_id>/...)."""
    try:
        unit = Unit.objects.get(id=pk)
    except Unit.DoesNotExist:
        return Response({"error": "Unit not found."}, status=404)
    try:
        category = Category.objects.get(id=request.data.get("new_category_id"))
    except (Category.DoesNotExist, ValueError, TypeError):
        return Response({"error": "Choose the category to move the unit to."}, status=400)
    if category.id == unit.category_id:
        return Response({"error": "The unit is already in that category."}, status=400)
    with transaction.atomic():
        last = Unit.objects.filter(category=category).aggregate(m=Max("unit_number"))["m"] or 0
        unit.category = category
        unit.unit_number = last + 1
        unit.save(update_fields=["category", "unit_number"])
        Assignment.objects.filter(quiz__unit=unit).update(category_id=category.id)
    return Response({
        "message": f"Unit {unit.name} moved to {category.name}.",
        "quizzes": unit.quizzes.count(),
        "unit_number": unit.unit_number,
    })


@api_view(["POST"])
@permission_classes([IsAdminUser])
def move_category(request, pk):
    """Teacher app → Categories → Move: the category, with all its units (and their quizzes), goes
    to another level, after that level's last category. Assignments keep their category_id, which
    doesn't change."""
    try:
        category = Category.objects.get(id=pk)
    except Category.DoesNotExist:
        return Response({"error": "Category not found."}, status=404)
    try:
        level = Level.objects.get(id=request.data.get("new_level_id"))
    except (Level.DoesNotExist, ValueError, TypeError):
        return Response({"error": "Choose the level to move the category to."}, status=400)
    if level.id == category.level_id:
        return Response({"error": "The category is already in that level."}, status=400)
    with transaction.atomic():
        last = Category.objects.filter(level=level).aggregate(m=Max("category_number"))["m"] or 0
        category.level = level
        category.category_number = last + 1
        category.save(update_fields=["level", "category_number"])
    return Response({
        "message": f"Category {category.name} moved to {level.name}.",
        "units": category.units.count(),
        "category_number": category.category_number,
    })


def _notify_assignment_added(usernames, quiz):
    """Tells the students who were just given the quiz, if they're online: the WebSocket server
    (ws-server) passes "assignment_added" on to those users only, and their app shows it at once
    (it also checks every minute, so a student who's offline now sees it later). Never raises."""
    try:
        settings.R_CONN.publish("notifications", json.dumps({
            "message_type": "assignment_added",
            "user_name": "",
            "content": {"users": usernames, "quiz_id": quiz.id, "quiz_name": quiz.name,
                        "unit_name": quiz.unit.name},
        }))
    except Exception as e:
        print("Telling the students about a new assignment failed:", e)


@api_view(["GET", "POST"])
def assign_quiz(request, pk):
    """GET: {"assigned_user_ids": [...], "completed_user_ids": [...]}: the users who have the quiz
    still to do, and those who have done it (and haven't been given it again).
    POST: assigns the quiz to {"user_ids": [...]} (the teacher app's checkbox list) or, as before,
    {"studentNames": "ann, bob"}. Users who still have the quiz to do are skipped, so nobody has
    it twice at once; a user who has completed it gets it again (a new row: the completed one
    stays as history). No new assignment is made when nobody is left. Returns how many were
    assigned."""
    try:
        quiz = Quiz.objects.select_related("unit__category").get(id=pk)
    except Quiz.DoesNotExist:
        return Response({"error": "Quiz not found for the given quiz_id."}, status=404)
    rows = AssignmentStudent.objects.filter(assignment__quiz=quiz)
    already = set(rows.exclude(status="completed").values_list("user_id", flat=True))  # still to do
    if request.method == "GET":
        done = set(rows.filter(status="completed").values_list("user_id", flat=True)) - already
        return Response({"assigned_user_ids": sorted(already), "completed_user_ids": sorted(done)})

    if "user_ids" in request.data:
        ids = request.data.get("user_ids")
        if not isinstance(ids, list) or not all(isinstance(i, int) or (isinstance(i, str) and i.isdigit()) for i in ids):
            return Response({"error": "user_ids must be a list of user ids."}, status=400)
        users = list(User.objects.filter(id__in={int(i) for i in ids}))
    else:
        names = [n.strip() for n in (request.data.get('studentNames') or '').split(',') if n.strip()]
        users = list(User.objects.filter(username__in=names))
    new_users = [u for u in users if u.id not in already]
    if new_users:
        assignment = Assignment.objects.create(quiz=quiz, category_id=quiz.unit.category_id)
        AssignmentStudent.objects.bulk_create(
            [AssignmentStudent(assignment=assignment, user=u) for u in new_users])
        names = [u.username for u in new_users]
        transaction.on_commit(lambda: _notify_assignment_added(names, quiz))
    skipped = len(users) - len(new_users)
    message = f"Assigned to {len(new_users)} student(s)."
    if skipped:
        message += f" {skipped} already had this quiz to do."
    return Response({"message": message, "assigned": len(new_users), "already_assigned": skipped})


@csrf_exempt
def get_s3_recordings(request):
    # List objects in the S3 bucket under the "audios/recordings/" prefix
    s3_client = boto3.client(
        's3',
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
        region_name=settings.AWS_S3_REGION_NAME
    )
    bucket_name = settings.AWS_STORAGE_BUCKET_NAME
    prefix = "audios/recordings/"
    response = s3_client.list_objects_v2(Bucket=bucket_name, Prefix=prefix)

    # Optional case-insensitive filter: only return recordings whose file name
    # contains the given student name (e.g. ?student=john).
    student = request.GET.get('student', '').strip().lower()

    recordings = []
    for obj in response.get('Contents', []):
        file_key = obj['Key']
        if student and student not in file_key.lower():
            continue
        url = get_s3_audio_url(file_key)
        recordings.append({
            'file_key': file_key,
            'audio_url': url
        })

    return JsonResponse({'recordings': recordings})


@csrf_exempt
def download_recording(request):
    # Streams an S3 recording back to the client as a file download, so the
    # browser saves it (Content-Disposition: attachment) without needing S3 CORS.
    file_key = request.GET.get('file_key')
    if not file_key:
        return JsonResponse({'error': 'file_key parameter is required'}, status=400)

    s3_client = boto3.client(
        's3',
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
        region_name=settings.AWS_S3_REGION_NAME
    )
    bucket_name = settings.AWS_STORAGE_BUCKET_NAME

    try:
        s3_object = s3_client.get_object(Bucket=bucket_name, Key=file_key)
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=404)

    filename = file_key.split('/')[-1] or 'recording'
    response = StreamingHttpResponse(
        s3_object['Body'].iter_chunks(),
        content_type=s3_object.get('ContentType', 'application/octet-stream'),
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@csrf_exempt
def delete_audio(request):
    try:
        # Check if the request body is JSON
        if request.content_type == 'application/json':
            data = json.loads(request.body)
            file_key = data.get('file_key')
        else:
            # Handle form-data or x-www-form-urlencoded
            file_key = request.POST.get('file_key')


        if not file_key:
            return JsonResponse({'error': 'file_key parameter is required'}, status=400)

        # Initialize S3 client
        s3_client = boto3.client(
            's3',
            aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
            aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
            region_name=settings.AWS_S3_REGION_NAME
        )
        bucket_name = settings.AWS_STORAGE_BUCKET_NAME

        # Delete the object from S3
        s3_client.delete_object(Bucket=bucket_name, Key=file_key)

        return JsonResponse({'status': f'Audio file with key {file_key} deleted successfully'})

    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)


@csrf_exempt
def batch_delete_files(request):
    try:
        # Parse the JSON payload
        file_keys = json.loads(request.body).get('file_keys', [])

        if not file_keys:
            return JsonResponse({'error': 'No file keys provided'}, status=400)

        # Initialize the S3 client
        s3_client = boto3.client(
            's3',
            aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
            aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
            region_name=settings.AWS_S3_REGION_NAME
        )

        # Specify the bucket name
        bucket_name = settings.AWS_STORAGE_BUCKET_NAME

        # Prepare the list of objects to delete
        objects_to_delete = [{'Key': key} for key in file_keys]

        # Perform the batch delete
        response = s3_client.delete_objects(
            Bucket=bucket_name,
            Delete={
                'Objects': objects_to_delete,
                'Quiet': True  # Set to False to get detailed info about deleted objects
            }
        )

        # Wrap the response in a JsonResponse
        return JsonResponse({'status': 'Batch delete completed', 'response': response})

    except Exception as e:
        # Handle any exceptions and return an error response
        return JsonResponse({'error': str(e)}, status=500)

def _body(request):
    """The request's data as a plain dict (JSON, or a form's fields)."""
    data = request.data
    return data.dict() if hasattr(data, "dict") else dict(data or {})


def _pass(method, path, body=None, query=None, timeout=TIMEOUT):
    """Passes a dictionary request on to VietDictionary (english/vietdict.py) and answers with its
    status and body as they are: since stage 2 (2026-12-30) the dictionary is there, and its
    answers are what this app's own views answered before. 503 when it can't be reached."""
    try:
        status, data = call(method, path, body, query, timeout)
    except VietDictUnavailable as e:
        return unavailable(e)
    return JsonResponse(data, status=status, safe=False)


@api_view(["POST"])
@permission_classes([IsAdminUser])
def delete_dictionary_entry(request):
    return _pass("POST", "/v1/entries/delete", {"word": request.data.get('word'), "source": request.data.get('source')})


def make_word_audio(word, language="en"):
    """Audio for a word students click in a question: the ElevenLabs default voice (Matilda) for
    English (english/word_audio.py), the Azure French voice ("fr_<word>.mp3") for French. A failure
    is printed, not raised, so the question is still saved."""
    try:
        if language == "fr":
            synthesize_azure_audio(word, language="fr")
        else:
            from .word_audio import create_word_audio
            create_word_audio(word)
    except Exception as e:
        print(f"make_word_audio failed for {word!r}:", e)


def _can_add_dictionary_entry(user):
    """Only staff (teachers/admins) or users whose profile has student_staff=True may add
    entries to the dictionary. Everyone else can search/read only."""
    if not user or not user.is_authenticated:
        return False
    if user.is_staff:
        return True
    profile = getattr(user, 'profile', None)
    return bool(getattr(profile, 'student_staff', False))


def _word_of(request):
    if request.content_type == 'application/json':
        return json.loads(request.body).get('word')
    return request.POST.get('word')


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def populate_viet_dictionary(request):
    """Adds the word from the Hồ Ngọc Đức dictionary (VietDictionary; a dummy entry when it isn't
    there). Teachers and student staff only."""
    if not _can_add_dictionary_entry(request.user):
        return JsonResponse({'error': 'You do not have permission to add dictionary entries.'}, status=403)
    try:
        word = _word_of(request)
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)
    return _pass("POST", "/v1/entries/stardict", {"word": word}, timeout=60)


def _add_cards(entries, user_name):
    """Adds each sense's card_id (the global Card made from it, or None) and in_review (the
    student user_name already has that card in review), from this app's own tables. The
    student's "+ Review" button and the teacher's "Card Available" state use them."""
    senses = [s for e in entries for p in e.get('part_of_speeches', []) for s in p.get('senses', [])]
    card_by_sense = {c.sense_id: c.id for c in Card.objects.filter(sense_id__in=[s['id'] for s in senses])}
    in_review_card_ids = set()
    if user_name and card_by_sense:
        from api.models import CardReview
        in_review_card_ids = set(
            CardReview.objects.filter(user__username=user_name, card_id__in=card_by_sense.values())
            .values_list('card_id', flat=True))
    for sense in senses:
        sense['card_id'] = card_by_sense.get(sense['id'])
        sense['in_review'] = sense['card_id'] in in_review_card_ids


@csrf_exempt
def read_dictionary(request):
    """{word, source, user_name?}: the word's entries from that source (VietDictionary, with the
    pronunciation pipeline for the teacher), each sense with its card (_add_cards)."""
    try:
        if request.content_type == 'application/json':
            data = json.loads(request.body)
        else:
            data = request.POST
        word, source, user_name = data.get('word'), data.get('source', None), data.get('user_name')
        if not source:
            return JsonResponse({'error': 'Source dictionary is required when searching for a dictionary entry.'}, status=400)
        try:
            status, entries = call("GET", "/v1/entries", query={"word": word, "source": source})
        except VietDictUnavailable as e:
            return unavailable(e)
        if status != 200:
            return JsonResponse(entries, status=status, safe=False)
        _add_cards(entries, user_name)
        return JsonResponse(entries, safe=False)
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)


VIET_DICT_SOURCE = "ho-ngoc-duc-stardict"


@csrf_exempt
def list_viet_dictionary_words(request):
    """Every head word of the Hồ Ngọc Đức dictionary, A to Z: {"count", "words"}."""
    return _pass("GET", "/v1/entries/words", query={"source": VIET_DICT_SOURCE})


@csrf_exempt
def tokenize_text(request):
    """Split text into clean word tokens with spaCy for the teacher's 'convert to buttons'
    feature. Runs the FULL pipeline so each token carries context-sensitive POS + lemma
    (e.g. "record" the verb vs. "record" the noun are distinguished by context). Punctuation
    and whitespace tokens are dropped.

    Returns {'tokens': [{'index', 'text', 'pos', 'lemma'}, ...]}, where `index` is the
    position in the returned (filtered) list — so the teacher's Nth button maps to token N,
    letting each occurrence of a repeated word be marked independently."""
    try:
        if request.content_type == 'application/json':
            text = json.loads(request.body).get('text', '')
        else:
            text = request.POST.get('text', '')
        text = (text or '').strip()
        if not text:
            return JsonResponse({'tokens': []})

        from api.nlp import get_nlp
        # Full pipeline: the tagger/lemmatizer run, giving per-token POS + lemma from context.
        doc = get_nlp()(text)
        words = [t for t in doc if not t.is_punct and not t.is_space]
        # `start` is the token's character offset in the text, so the student can locate each
        # marked occurrence in the exact text and turn just that span into a button.
        tokens = [
            {'index': i, 'text': t.text, 'pos': t.pos_, 'lemma': t.lemma_, 'start': t.idx}
            for i, t in enumerate(words)
        ]
        return JsonResponse({'tokens': tokens})
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def populate_longman_dictionary(request):
    """Adds the word from Longman's website (VietDictionary). Teachers and student staff only."""
    if not _can_add_dictionary_entry(request.user):
        return JsonResponse({'error': 'You do not have permission to add dictionary entries.'}, status=403)
    try:
        word = _word_of(request)
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)
    return _pass("POST", "/v1/entries/longman", {"word": word}, timeout=90)


@api_view(["GET", "PUT", "PATCH"])
@permission_classes([IsAuthenticated])
def sense_detail(request, pk):
    """A sense, or {definition}: changes its definition (VietDictionary)."""
    if request.method == "GET":
        return _pass("GET", f"/v1/senses/{pk}")
    return _pass(request.method, f"/v1/senses/{pk}", _body(request))


@api_view(["PATCH"])
@permission_classes([IsAuthenticated])
def update_part_of_speech(request, pk):
    """Changes a part of speech's name, video_url, pron_code, amevar_pron, checked IPA or Vietnamese
    codes (VietDictionary)."""
    return _pass("PATCH", f"/v1/parts-of-speech/{pk}", _body(request))


@api_view(["POST"])
@permission_classes([IsAdminUser])
def ipa_codes(request):
    """{word, pos, ipa}: the Vietnamese codes an American IPA gives, for the teacher to look at before
    saving (VietDictionary)."""
    return _pass("POST", "/v1/ipa-codes", _body(request))


@api_view(["POST"])
@permission_classes([IsAdminUser])
def longman_ipa(request):
    """{word}: only the word's IPA from Longman's website, for the teacher to check; saves nothing
    (VietDictionary)."""
    return _pass("POST", "/v1/longman-ipa", _body(request), timeout=90)


@api_view(["GET", "PUT"])
@permission_classes([IsAdminUser])
def sound_spellings(request):
    """How each sound is spelled in the Vietnamese codes, or {changes}: saves them (VietDictionary)."""
    if request.method == "GET":
        return _pass("GET", "/v1/sound-spellings")
    return _pass("PUT", "/v1/sound-spellings", _body(request))


@api_view(["POST"])
@permission_classes([IsAdminUser])
def preview_sound_spellings(request):
    """{changes, words}: which words' codes the changes would change; saves nothing (VietDictionary)."""
    return _pass("POST", "/v1/sound-spellings/preview", _body(request), timeout=20)


@api_view(["PATCH"])
@permission_classes([IsAuthenticated])
def update_example(request, pk):
    """Changes an example's sentence (VietDictionary)."""
    return _pass("PATCH", f"/v1/examples/{pk}", _body(request))


@api_view(['GET'])
def quiz_location(request, quiz_id):
    try:
        quiz = Quiz.objects.select_related('unit__category__level').get(pk=quiz_id)
        unit = quiz.unit
        category = unit.category
        level = category.level
        location = f"Level: {level.name} > Category: {category.name} > Unit: {unit.name} > Quiz: {quiz.name}"
        return Response({"location": location})
    except Quiz.DoesNotExist:
        return Response({"error": f"Quiz with id {quiz_id} not found."}, status=404)

# Default voice for the TTS test endpoint. Neural2 voices are deterministic
# (same input -> same audio, unlike the generative Chirp 3 HD voices), which is
# what we want for consistent, cacheable pronunciation. Speed is controlled via
# the AudioConfig speaking_rate (0.25-4.0, 1.0 = normal).
GOOGLE_TTS_DEFAULT_VOICE = "en-US-Neural2-D"


def _google_tts_client():
    """Build a Text-to-Speech client. On Heroku there's no credentials FILE, so if
    GOOGLE_TTS_CREDENTIALS_JSON (the service-account JSON contents) is set, build
    from that; otherwise fall back to Application Default Credentials, i.e. the
    GOOGLE_APPLICATION_CREDENTIALS file path used locally."""
    from google.cloud import texttospeech
    creds_json = os.getenv("GOOGLE_TTS_CREDENTIALS_JSON")
    if creds_json:
        from google.oauth2 import service_account
        info = json.loads(creds_json)
        creds = service_account.Credentials.from_service_account_info(info)
        return texttospeech.TextToSpeechClient(credentials=creds)
    return texttospeech.TextToSpeechClient()


@csrf_exempt
def google_tts(request):
    """Test endpoint for Google Cloud Text-to-Speech using a (deterministic)
    Neural2 voice. Synthesizes `text` to MP3 and returns the audio
    (Content-Type: audio/mpeg). Params (query string or JSON/form body):
      text  -- what to speak (defaults to "average"). If it starts with "<speak"
               it is sent as SSML (so you can use <prosody>, <break>, <phoneme>,
               <emphasis>, ...); otherwise it is sent as plain text.
      rate  -- speaking rate 0.25-4.0, 1.0 = normal (speed control)
      voice -- a Google voice name (defaults to GOOGLE_TTS_DEFAULT_VOICE)
    Returns JSON {error: ...} with HTTP 502 on failure."""
    if request.content_type == "application/json":
        try:
            body = json.loads(request.body or "{}")
        except ValueError:
            body = {}
    else:
        body = request.POST

    def _param(name, default=""):
        return (body.get(name) or request.GET.get(name) or default)

    text = (_param("text", "average")).strip()
    voice_name = (_param("voice", GOOGLE_TTS_DEFAULT_VOICE)).strip() or GOOGLE_TTS_DEFAULT_VOICE
    try:
        rate = float(_param("rate", "1.0"))
    except (TypeError, ValueError):
        rate = 1.0
    rate = max(0.25, min(4.0, rate))   # clamp to Google's allowed range

    if not text:
        return JsonResponse({"error": "No text provided."}, status=400)

    # Auto-detect SSML: input beginning with "<speak" is treated as SSML so the
    # markup (prosody/break/phoneme/emphasis) is interpreted, not read aloud.
    is_ssml = text.lstrip().lower().startswith("<speak")

    try:
        from google.cloud import texttospeech
        client = _google_tts_client()
        synthesis_input = (
            texttospeech.SynthesisInput(ssml=text) if is_ssml
            else texttospeech.SynthesisInput(text=text)
        )
        resp = client.synthesize_speech(
            input=synthesis_input,
            voice=texttospeech.VoiceSelectionParams(
                language_code="en-US",
                name=voice_name,
            ),
            audio_config=texttospeech.AudioConfig(
                audio_encoding=texttospeech.AudioEncoding.MP3,
                speaking_rate=rate,
            ),
        )
        return HttpResponse(resp.audio_content, content_type="audio/mpeg")
    except Exception as e:
        print("google_tts failed:", e)
        return JsonResponse({"error": str(e)}, status=502)
