from rest_framework import serializers
#from .models import Note
from api.models import Audio, Unit, Quiz, Question, Card, Category, Level, VideoSegment
from django.contrib.auth.models import User

# The question formats (see the teacher app's questionFormats.ts); 9 is the older Shadowing.
QUESTION_FORMATS = set(range(1, 18))

class AudioSerializer(serializers.ModelSerializer):
    """An audio as the API returns it: the p2p-voice-chat server's shape, plus made_for,
    shadowing_options, created_by (user name) and question_count (how many questions use it)."""
    created_by = serializers.SerializerMethodField()
    question_count = serializers.SerializerMethodField()

    class Meta:
        model = Audio
        fields = ["id", "url", "text", "tts_text", "provider", "voice", "speed", "kept",
                  "keywords", "made_for", "shadowing_options", "created_by", "created_at", "question_count"]

    def get_created_by(self, audio):
        return audio.created_by.username if audio.created_by else None

    def get_question_count(self, audio):
        count = getattr(audio, "question_count", None)  # annotated by search_kept
        return audio.questions.count() if count is None else count


class QuestionSerializer(serializers.ModelSerializer):
    # Read: the question's audio as an object (null if none). Write: its id as audio_id (null for none).
    audio = AudioSerializer(read_only=True)
    audio_id = serializers.PrimaryKeyRelatedField(source="audio", queryset=Audio.objects.all(),
                                                  allow_null=True, required=False, write_only=True)
    #video_segment = serializers.PrimaryKeyRelatedField(queryset=VideoSegment.objects.all(), required=False, allow_null=False)
    class Meta:
        model = Question
        fields = ["id", "quiz_id", "video_segment_id", "question_number", "content", "content_language", "format", "answer_key", "instructions", 
        "prompt", "audio", "audio_id", "score", "button_cloze_options", "timeout", "hint", "explanation",
        "hide_text", "scoring_options"]
        #fields = '__all__'

    def validate(self, attrs):
        # A Phonics question (15) is scored by its content, so it must be readable ("z, z, is").
        from api.phonics_views import PHONICS_QUESTION_FORMAT, question_target, target_sound_list
        format = attrs.get("format", getattr(self.instance, "format", None))
        if "format" in attrs and attrs["format"] not in QUESTION_FORMATS:
            raise serializers.ValidationError({"error": f"There is no question format {attrs['format']}."})
        # A question changed to another format (the Edit view's Change): the old format's scoring
        # options and Hide the text don't apply to the new one, unless they're sent with it.
        if self.instance is not None and "format" in attrs and attrs["format"] != self.instance.format:
            attrs.setdefault("scoring_options", None)
            attrs.setdefault("hide_text", False)
        # Its target sound(s), tidied up: "s, z" is saved as "s,z"; at most two.
        if format == PHONICS_QUESTION_FORMAT and isinstance(attrs.get("scoring_options"), dict) \
                and "target_sound" in attrs["scoring_options"]:
            try:
                sounds = target_sound_list(attrs["scoring_options"]["target_sound"])
            except ValueError as e:
                raise serializers.ValidationError({"error": str(e)})
            attrs["scoring_options"] = {**attrs["scoring_options"], "target_sound": ",".join(sounds)}
        if format == PHONICS_QUESTION_FORMAT and ("content" in attrs or self.instance is None):
            try:
                question_target(attrs.get("content"))
            except ValueError as e:
                raise serializers.ValidationError({"error": str(e)})
            # The target sound was chosen from the old items: changing only the items (the questions
            # table) could leave a question that can't be scored.
            old = self.instance
            if (old and "scoring_options" not in attrs and attrs.get("content") != old.content
                    and (old.scoring_options or {}).get("target_sound")):
                raise serializers.ValidationError({"error": "This question has a target sound: "
                                                   "change its content with the Edit button."})
        # A Slow Speaking question (17): its target sound(s) tidied up ("s, sh" is saved as "s,ʃ"), and
        # its answer key is its sentence. That a word ends with each sound is checked by the teacher
        # app (VoiceAnalyzer, /api/slow_speaking/sounds/) and again when a take is scored. Its target
        # breaks (the pairs to say apart) must be pairs of the sentence; none saved: every pair.
        from api.slow_speaking_views import (
            SLOW_SPEAKING_QUESTION_FORMAT, question_target_breaks, question_target_sounds)
        if format == SLOW_SPEAKING_QUESTION_FORMAT and isinstance(attrs.get("scoring_options"), dict):
            options = attrs["scoring_options"]
            content = attrs.get("content", getattr(self.instance, "content", ""))
            try:
                sounds = question_target_sounds(options.get("target_sound"))
                breaks = question_target_breaks(options.get("target_breaks"), content)
            except ValueError as e:
                raise serializers.ValidationError({"error": str(e)})
            options = {k: v for k, v in options.items() if k != "target_breaks"}
            attrs["scoring_options"] = {**options, "target_sound": sounds,
                                        **({"target_breaks": breaks} if breaks is not None else {})}
        if format == SLOW_SPEAKING_QUESTION_FORMAT and "content" in attrs:
            attrs["answer_key"] = (attrs.get("content") or "").strip()
        # An IPA Cloze (16): the answer key is always made from the content's brackets, whoever saves it,
        # in plain IPA (so renaming a form in the phoneme list later doesn't change it).
        from api import ipa_cloze
        if format == ipa_cloze.IPA_CLOZE_FORMAT and ({"content", "answer_key", "format"} & attrs.keys() or self.instance is None):
            content = attrs.get("content", getattr(self.instance, "content", ""))
            problem = ipa_cloze.content_problem(content)
            if problem:
                raise serializers.ValidationError({"error": problem})
            attrs["answer_key"] = ipa_cloze.answer_key(content)
        if format == ipa_cloze.IPA_CLOZE_FORMAT and "scoring_options" in attrs:
            # The buttons students see, by sound (IPA): only sounds that can be buttons.
            attrs["scoring_options"] = ipa_cloze.clean_options(attrs["scoring_options"])
        return attrs

class StudentQuestionSerializer(QuestionSerializer):
    """A question as students get it (api/views.py): if its quiz has a timeout (Quiz.timeout, not
    null or 0), that is its timeout. The teacher app gets each question's own (QuestionSerializer)."""

    def to_representation(self, instance):
        data = super().to_representation(instance)
        # One query per quiz, not per question, when a quiz's questions are serialized together.
        cache = self.root.__dict__.setdefault("_quiz_timeouts", {})
        if instance.quiz_id not in cache:
            cache[instance.quiz_id] = Quiz.objects.filter(id=instance.quiz_id).values_list("timeout", flat=True).first()
        if cache[instance.quiz_id]:
            data["timeout"] = cache[instance.quiz_id]
        return data

class UnitSerializer(serializers.ModelSerializer):
    #quizzes = QuizSerializer(many=True, read_only=True)
    class Meta:
        model = Unit
        fields = ["id", "category_id", "name", "unit_number", "description"]
        #extra_kwargs = {
        #    "units": {"required": False}  # Make the "questions" field optional
        #}

class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["id", "level_id", "name", "category_number", "description"]
        
class LevelSerializer(serializers.ModelSerializer):
    class Meta:
        model = Level
        fields = ["id", "name", "level_number", "description", "categories"]
        extra_kwargs = {"categories": {"read_only": True}}
        
class UserSerializer(serializers.ModelSerializer):
    student_staff = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ["id", "username", "is_staff", "is_superuser", "student_staff", "group", "group_name", "level"]
        extra_kwargs = {"is_staff": {"read_only": True}, "is_superuser": {"read_only": True}}

    group = serializers.SerializerMethodField()       # the group's id, or None
    group_name = serializers.SerializerMethodField()  # the group's name, or ""
    level = serializers.SerializerMethodField()       # the profile's level, or None

    def get_student_staff(self, obj):
        profile = getattr(obj, 'profile', None)
        return bool(getattr(profile, 'student_staff', False))

    def get_group(self, obj):
        profile = getattr(obj, 'profile', None)
        return getattr(profile, 'group_id', None)

    def get_level(self, obj):
        profile = getattr(obj, 'profile', None)
        return getattr(profile, 'level', None)

    def get_group_name(self, obj):
        profile = getattr(obj, 'profile', None)
        group = getattr(profile, 'group', None)
        return group.name if group else ""
        
class VideoSegmentSerializer(serializers.ModelSerializer):
    # define a custom field for question_ids (there's no field with this name in the model)
    question_ids = serializers.SerializerMethodField()
    class Meta:
        model = VideoSegment
        fields = ["id", "quiz_id", "segment_number", "start_time", "end_time", "listening_tip", "question_ids"]

    def get_question_ids(self, obj):     # will be automatically called to get the value for question_ids
        # Generate the question_ids string
        question_ids = ', '.join(
            str(question.id)
            for question in obj.video_segment_questions.order_by('question_number')
        )
        return question_ids
        
class QuizSerializer(serializers.ModelSerializer):
    video_segments = VideoSegmentSerializer(many=True, read_only=True)  # Use the nested serializer
    class Meta:
        model = Quiz
        #fields = ["id", "unit_id", "name", "quiz_number", "video_url", "questions"]
        fields = ["id", "unit_id", "name", "quiz_number", "video_url", "reading", "quiz_type", "description", "timeout", "transcript", "questions", "video_segments"]
        
        extra_kwargs = {
           "questions": {"required": False},  # Make the "questions" field optional
           "video_segments": {"required": False}  # Make the "video_segments" field optional
        }

class CardSerializer(serializers.ModelSerializer):
    class Meta:
        model = Card
        fields = ["id", "text", "definition", "part_of_speech", "difficulty"]
    

class VideoSegmentIdSerializer(serializers.ModelSerializer):
    class Meta:
        model = VideoSegment
        fields = ['id']  # Only include the 'id' field
    
    