from django.contrib.auth.models import User
from rest_framework import serializers
from .assignments import attempt_is_assigned
from .models import Category, Level, Unit, Quiz, QuestionAttempt, QuizAttempt, Assignment, AssignmentStudent, Card
from english.serializers import QuizSerializer, VideoSegmentSerializer, UnitSerializer

class UserSerializer(serializers.ModelSerializer):
    # Required so every new signup has an address for password reset, etc.
    # EmailField also validates the format.
    email = serializers.EmailField(required=True)

    class Meta:
        model = User
        fields = ["id", "username", "email", "password"]
        extra_kwargs = {"password": {"write_only": True}}

    def validate_email(self, value):
        # Keep emails unique so password reset maps to a single account.
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("A user with that email already exists.")
        return value

    def create(self, validated_data):
        user = User.objects.create_user(**validated_data)
        return user

class QuizDetailSerializer(serializers.ModelSerializer):
    video_segments = VideoSegmentSerializer(many=True)
    class Meta:
        model = Quiz
        fields = ["id", "name", "quiz_number", "video_url", "reading", "quiz_type", "description", "video_segments",]
        #extra_kwargs = {
        #    "questions": {"required": False}  # Make the "questions" field optional
        # }


    
    
    # Add any other fields you need for the assignment
class QuizAttemptSerializer(serializers.ModelSerializer):
    class Meta:
        model = QuizAttempt
        fields = ["id", "quiz_id", "user_name",  "score", "created_at", "updated_at", "completion_status", "errorneous_questions", "review_state", "assigned"]

    # True when the quiz is assigned to the student: they must then redo their wrong answers
    # until all are right before the quiz counts as finished (see mark_quiz_attempt_completed).
    assigned = serializers.SerializerMethodField()

    def get_assigned(self, attempt):
        return attempt_is_assigned(attempt)
        
class QuestionAttemptSerializer(serializers.ModelSerializer):
    class Meta:
        model = QuestionAttempt
        fields = ["id", "question_id", "quiz_attempt_id", "question_attempt_number",  "error_flag" , "corrected", "review_state", "score", "stale" ,  "completed", "question_id"]

  #question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="question_attempts")
 
class UnitWithQuizzesSerializer(serializers.ModelSerializer):
    # quizzes = QuizSerializer(many=True, read_only=True)
    quizzes = serializers.SerializerMethodField()  # Use a method field to get quizzes in the desired order
    class Meta:
        model = Unit
        fields = ["id", "category_id", "name", "unit_number", "description", "quizzes"]
        #extra_kwargs = {
        #    "quizzes": {"required": False}  # Make the "questions" field optional
        #}
    def get_quizzes(self, obj):
        ordered_quizzes = obj.quizzes.all().order_by("quiz_number")  # Order quizzes by quiz_number
        return QuizSerializer(ordered_quizzes, many=True).data
             
class CategoryWithUnitsSerializer(serializers.ModelSerializer):
    units = UnitWithQuizzesSerializer(many=True, read_only=True)
    class Meta:
        model = Category
        fields = ["id", "level_id", "name", "category_number", "description", "units"]
        extra_kwargs = {
            "units": {"required": False}  # Make the "questions" field optional
        }
        
class CategoryWithUnitsSerializer1(serializers.ModelSerializer):
    units = UnitSerializer(many=True, read_only=True)
    class Meta:
        model = Category
        fields = ["id", "level_id", "name", "category_number", "description", "units"]
        extra_kwargs = {
            "units": {"required": False}  # Make the "questions" field optional
        }
        
class CategoryWithoutUnitsSerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["id", "level_id", "name", "category_number", "description"]

class LevelWithCategoriesSerializer(serializers.ModelSerializer):
    categories = CategoryWithoutUnitsSerializer(many=True, read_only=True)
    class Meta:
        model = Level
        fields = ["id", "name", "level_number", "description", "categories"]
        #extra_kwargs = {"author": {"read_only": True}}
        extra_kwargs = {
            "categories": {"required": False}  # Make the "questions" field optional
        }


class AssignmentStudentSerializer(serializers.ModelSerializer):
    class Meta:
        model = AssignmentStudent
        fields = ["id", "assignment", "user", "status", "assigned_at"]
        extra_kwargs = {
            "status": {"required": False},
        }


class AssignmentSerializer(serializers.ModelSerializer):
    student_assignments = AssignmentStudentSerializer(many=True, read_only=True)

    class Meta:
        model = Assignment
        fields = ["id", "quiz", "category_id",  "created_at", "student_assignments"]


class CardSerializer(serializers.ModelSerializer):
    class Meta:
        model = Card
        fields = ["id", "text", "definition", "part_of_speech", "difficulty"]
