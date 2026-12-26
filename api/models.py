# Create your models here.
from django.conf import settings
from django.db import models
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator
from django.contrib.postgres.fields import ArrayField


class Group(models.Model):
    """A group of students (a class), managed in the teacher app's Groups tab. Each user's
    profile points to at most one group. Not Django's auth Group (permissions)."""
    name = models.CharField(max_length=100)
    group_number = models.IntegerField()

    class Meta:
        ordering = ["group_number", "id"]

    def __str__(self):
        return self.name

    @classmethod
    def default(cls):
        """The group a new student goes into when nobody chose one (they registered themselves):
        the one with the lowest number. Made if there are no groups at all."""
        return cls.objects.first() or cls.objects.create(name="Group 1", group_number=1)


class Profile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    # The user's group. Every student is in one (STUDENT_NEEDS_GROUP is the error when not); only
    # staff can have none, so null stays allowed here.
    group = models.ForeignKey(Group, on_delete=models.SET_NULL, null=True, blank=True, related_name="profiles")
    # A student who also has some staff/helper privileges (distinct from Django's is_staff).
    student_staff = models.BooleanField(default=False)
    # The user's level, a whole number set by the teacher (teacher app: Users); null when not set.
    level = models.PositiveIntegerField(null=True, blank=True)
    # The student's parents' email addresses (teacher app: Users → Edit). Each gets the result of an
    # assigned quiz when the student finishes it (api/parent_emails.py). [] = none.
    parent_emails = models.JSONField(default=list, blank=True)

    def __str__(self):
        return f'{self.user.username} Profile'

    STUDENT_NEEDS_GROUP = "A student must be in a group. Choose one."

    def clean(self):
        # Django admin's checks (the teacher app's are in update_user): a student is always in a
        # group, and no moves during a live quiz.
        from .live_groups import move_refused
        if self.group is None and not self.user.is_staff:
            raise ValidationError({"group": self.STUDENT_NEEDS_GROUP})
        old = Profile.objects.select_related("group").filter(pk=self.pk).first() if self.pk else None
        refused = move_refused(self.user.username, old.group, self.group) if old else None
        if refused:
            raise ValidationError({"group": refused})

class Level(models.Model):
    name = models.CharField(max_length=100)
    level_number = models.IntegerField()
    # What the level covers, shown in the teacher app's Levels table; "" when none.
    description = models.TextField(blank=True, default="")
    
    def __str__(self):
        return self.name
        
class Category(models.Model):
    name = models.CharField(max_length=100)
    category_number = models.IntegerField()
    # What the category covers (teacher app → Categories); "" when none.
    description = models.TextField(blank=True, default="")
    level = models.ForeignKey(Level, on_delete=models.CASCADE, related_name="categories", default=None, null=True)
    
    def __str__(self):
        return self.name
        
class Unit(models.Model):
    name = models.CharField(max_length=100)
    unit_number = models.IntegerField()
    # What the unit covers (teacher app → Units); "" when none.
    description = models.TextField(blank=True, default="")
    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name="units", default=1)
    
    def __str__(self):
        return self.name
    
class Quiz(models.Model):
    QUIZ_TYPE_CHOICES = [
        ("video", "Video"),
        ("reading", "Reading"),
        ("questions_only", "Questions only"),
    ]
    name = models.CharField(max_length=100)
    quiz_number = models.IntegerField()
    unit = models.ForeignKey(Unit, on_delete=models.CASCADE, related_name="quizzes")
    video_url = models.CharField(null=True, blank=True)
    reading = models.TextField(null=True, blank=True)  # rich-text/HTML: paragraphs and/or <img> pictures
    quiz_type = models.CharField(max_length=20, choices=QUIZ_TYPE_CHOICES, default="questions_only")
    # A practice is taken question by question until the answer is right (api/practice_views.py);
    # a quiz is answered once per question and scored. Practices are questions only for now.
    PURPOSE_CHOICES = [
        ("quiz", "Quiz"),
        ("practice", "Practice"),
    ]
    purpose = models.CharField(max_length=20, choices=PURPOSE_CHOICES, default="quiz")
    description = models.TextField(null=True, blank=True)

    def __str__(self):
        return self.name
    
class VideoSegment(models.Model):
    quiz = models.ForeignKey(Quiz, on_delete=models.CASCADE, related_name="video_segments")
    segment_number = models.IntegerField(default=0)
    start_time = models.CharField(max_length=50, default="")  # in seconds
    end_time = models.CharField(max_length=50, default="")    # in seconds

    def __str__(self):
        return f"Segment from {self.start_time} to {self.end_time}"
    
class Audio(models.Model):
    """One generated voice: an MP3 in S3 at s3_key, never overwritten, plus what it says and how it
    was made. Same design as the Audio table of the p2p-voice-chat server (its prisma/schema.prisma):
    the file is public at audios/library/<uuid>.mp3 (dev/audios/library/<uuid>.mp3 from a local
    server), the library that questions and the live Shadowing exercise draw audio from. Questions
    point to audios by id and may share one. An audio is kept for good once `kept` is set; one that
    isn't kept and that no question uses (e.g. a discarded take) is deleted after a day (row, then file)."""
    s3_key = models.CharField(max_length=255, unique=True)
    text = models.TextField()  # what the voice says, markup removed, as students see it
    tts_text = models.TextField(blank=True, default="")  # the SSML / tagged text it was made from, "" if same as text
    provider = models.CharField(max_length=30)  # TTS provider, e.g. "google", "elevenlabs"
    voice = models.CharField(max_length=120)    # the provider's voice id
    speed = models.FloatField(null=True, blank=True)
    kept = models.BooleanField(default=False)  # chosen to keep for reuse: listed in searches, never deleted automatically
    keywords = ArrayField(models.CharField(max_length=50), default=list, blank=True)  # lower-case
    # What it was made for: the screen that generated or saved it. The library is shared; this
    # only lets each screen list its own kind first.
    MADE_FOR_CHOICES = [("question", "Question"), ("shadowing", "Shadowing")]
    made_for = models.CharField(max_length=20, choices=MADE_FOR_CHOICES, default="question")
    # The Shadowing panel's scoring options when it was saved there (as shadowing_send takes them);
    # {} for the others.
    shadowing_options = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="audios")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["kept", "created_at"], name="api_audio_kept_created_idx")]

    @property
    def url(self):
        """The MP3's public URL (the bucket policy makes audios/library/* readable)."""
        return (f"https://{settings.AWS_STORAGE_BUCKET_NAME}.s3.{settings.AWS_S3_REGION_NAME}"
                f".amazonaws.com/{self.s3_key}")

    def __str__(self):
        return self.text[:60]


class Question(models.Model):
    question_number = models.IntegerField(default=0)
    format = models.PositiveSmallIntegerField(
        validators=[MaxValueValidator(255)], # Restrict range to 0-255
        default=0
    )
    # The question's audio (its voice), or none. Several questions may share one; an audio a
    # question uses can't be deleted (PROTECT), so the cleanup only removes unused ones.
    audio = models.ForeignKey("Audio", on_delete=models.PROTECT, null=True, blank=True,
                              related_name="questions")
    instructions = models.TextField(max_length=500000, blank=True,null=True, default="")
    prompt = models.TextField(max_length=5000, blank=True,null=True, default="")
    content = models.TextField(max_length=5000, default="")
    content_language = models.CharField(max_length=10, blank=True, null=True, default="en")  # e.g., "en" for English, "vi" for Vietnamese
    quiz = models.ForeignKey(Quiz, on_delete=models.CASCADE, related_name="questions")
    video_segment = models.ForeignKey(VideoSegment, on_delete=models.CASCADE, related_name="video_segment_questions", blank=True, null=True)
    answer_key = models.TextField(max_length=10000, default="")
    score = models.IntegerField(default=0, null=True)
    timeout = models.IntegerField(default=0, null=True)  # in miliseconds
    button_cloze_options=models.TextField(max_length=200, blank=True, null=True, default="")
    explanation = models.TextField(max_length=1000, blank=True, null=True, default="")
    hint = models.CharField(max_length=500, blank=True, null=True, default="")
    # Shadowing (format 9) only: the student repeats the sentence (content) after the question's
    # audio. hide_text keeps the sentence hidden until their first try; scoring_options is how the
    # recording is scored, in the Shadowing panel's shape (see shadowing_views._options_from).
    hide_text = models.BooleanField(default=False)
    scoring_options = models.JSONField(null=True, blank=True)
    def __str__(self):
        return f"{self.question_number}"
    
class QuizAttempt(models.Model):
    #user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="quiz_attempts")
    quiz = models.ForeignKey(Quiz, on_delete=models.CASCADE, related_name="quiz_attempts")
    #user_id = models.IntegerField(default=0)
    #quiz_id = models.IntegerField(default=0)
    user_name = models.CharField(max_length=50, default="")
    score = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completion_status = models.CharField(max_length=50, default="uncompleted")  # e.g., "completed", "uncompleted"
    errorneous_questions = models.CharField(max_length=200, blank=True, default="")  # e.g., "1,3,5"
    review_state = models.BooleanField(default=False, null=False)
    # When the parents were emailed this attempt's result (api/parent_emails.py); None = not
    # emailed. Set once, so the result is emailed once; a reset clears it.
    parent_emailed_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.user.username} - {self.quiz.name} - {self.score}"
    
class QuestionAttempt(models.Model):
    quiz_attempt = models.ForeignKey(QuizAttempt, on_delete=models.CASCADE, related_name="question_attempts")
    #question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="question_attempts")
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="question_attempts", default=1)
    question_attempt_number = models.IntegerField(default=0)
    error_flag = models.BooleanField(default=None, null=True)
    completed = models.BooleanField(default=False)
    score = models.IntegerField(default=0)
    completed = models.BooleanField(default=False)
    corrected = models.BooleanField(default=None, null=True)
    review_state = models.BooleanField(default=False, null=False)
    stale = models.BooleanField(default=False)
    # when the users makes several wrong attempts for the same question,
    # we only keep track of the last question attempt for that question which is wrong,
    # and we set "stale" to True for the previous attempts.
    answer = models.CharField(max_length=1000, blank=True, null=True, default="")

    def __str__(self):
        return f"Quesion Attempt for id {self.id} with question attempt number: {self.question.question_number}"


class PracticeAttempt(models.Model):
    """One run of a practice (a Quiz with purpose "practice") by a student, start to finish.
    Kept apart from QuizAttempt: practices aren't scored and never count in quiz results."""
    quiz = models.ForeignKey(Quiz, on_delete=models.CASCADE, related_name="practice_attempts")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="practice_attempts")
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)  # set when the student finishes

    def __str__(self):
        return f"Practice {self.quiz_id} by {self.user.username} ({self.created_at:%Y-%m-%d})"


class PracticeQuestionAttempt(models.Model):
    """A question of a practice run: how many tries the student needed to get it right."""
    practice_attempt = models.ForeignKey(PracticeAttempt, on_delete=models.CASCADE, related_name="question_attempts")
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="practice_question_attempts")
    tries = models.PositiveIntegerField(default=0)  # every checked answer, the right one included
    solved = models.BooleanField(default=False)
    last_answer = models.CharField(max_length=1000, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["practice_attempt", "question"], name="one_row_per_practice_question"),
        ]

class Card(models.Model):
    # Shared global card content (front = text, back = definition). One row per word,
    # reused by all users. Per-user spaced-repetition scheduling lives in CardReview.
    text = models.CharField(max_length=200)
    definition = models.TextField(blank=True, default="")  # back of the card
    part_of_speech = models.CharField(max_length=50, blank=True, default="")  # e.g. "verb", "noun"
    difficulty = models.SmallIntegerField(default=0)
    # The dictionary sense this card was created from, if any. Cards made outside the dictionary
    # flow (e.g. NewCard) leave this null. Used to detect "a card already exists for this sense"
    # in lookups — robust to definition edits (unlike matching on definition text).
    sense = models.ForeignKey('Sense', on_delete=models.SET_NULL, null=True, blank=True, related_name="cards")

    def __str__(self):
        return self.text


class CardReview(models.Model):
    # Per-user SM-2 scheduling state for a card. Created on the user's first review of the card.
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="card_reviews")
    card = models.ForeignKey(Card, on_delete=models.CASCADE, related_name="reviews")
    easiness = models.FloatField(default=2.5)
    interval = models.IntegerField(default=0)
    repetitions = models.IntegerField(default=0)
    next_review_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = [("user", "card")]

    def __str__(self):
        return f"{self.user.username} - {self.card.text} (next: {self.next_review_at})"


class ReviewLog(models.Model):
    # One row per answer in the vocabulary review: a multiple-choice answer (answer_card,
    # including practice repeats of missed cards) or a self-rating (review_card, result
    # "self_rated", latency and time limits 0). Shown to staff in the admin app.
    RESULT_CHOICES = [
        ("correct", "Correct"),
        ("wrong", "Wrong"),
        ("dont_know", "I don't know"),
        ("timeout", "Timed out"),
        ("self_rated", "Self-rated"),  # review_card: the student rated their own recall (quality)
    ]
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="review_logs")
    card = models.ForeignKey(Card, on_delete=models.CASCADE, related_name="review_logs")
    answered_at = models.DateTimeField(auto_now_add=True)
    result = models.CharField(max_length=20, choices=RESULT_CHOICES)
    chosen_definition = models.TextField(blank=True, default="")  # the wrong option picked, if any
    latency_ms = models.IntegerField()           # options shown -> answer (client-measured)
    quality = models.SmallIntegerField()         # SM-2 grade 0..5
    graded = models.BooleanField()               # False = practice (card already graded that day)
    # The card's schedule right after this answer (unchanged by a practice answer).
    interval_days = models.IntegerField()
    easiness = models.FloatField()
    # The time limits in force when answering, so old rows stay readable if they're retuned.
    time_limit_ms = models.IntegerField()
    fast_answer_ms = models.IntegerField()

    class Meta:
        indexes = [models.Index(fields=["user", "-answered_at"])]

    def __str__(self):
        return f"{self.user.username} - {self.card.text}: {self.result} q{self.quality} ({self.answered_at})"


class Assignment(models.Model):
    quiz = models.ForeignKey(Quiz, on_delete=models.CASCADE, related_name="assignments")
    category_id = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Assignment {self.id} - Quiz: {self.quiz.name}"


class AssignmentStudent(models.Model):
    assignment = models.ForeignKey(Assignment, on_delete=models.CASCADE, related_name="student_assignments")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="student_assignments")
    status = models.CharField(max_length=50, default="pending")
    assigned_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user.username} - Assignment {self.assignment.id} - {self.status}"

class DictEntry(models.Model):
    head_word = models.CharField(max_length=100)
    hyphenated = models.CharField(max_length=100, blank=True, default="")  # e.g., "dic-tion-ary"
    source = models.CharField(max_length=60, blank=True, null=True)  # e.g., "longman", "ho-ngoc-duc-stardict"
    # The ElevenLabs voice folders (e.g. ["matilda"]) the head word has audio in, normal and slow:
    # "elevenlabs/<voice>/<word>.mp3" in Azure's "tts-audio" container. See english/word_audio.py.
    audio_voices = models.JSONField(default=list, blank=True)

    class Meta:
        unique_together = [("head_word", "source")]

    def __str__(self):
        # return head_word and source
        return self.head_word + " (" + self.source + ")"
    
class PartOfSpeech(models.Model):
    dict_entry = models.ForeignKey(DictEntry, on_delete=models.CASCADE, related_name="part_of_speeches")    
    name = models.CharField(max_length=50)
    pron_code = models.CharField(max_length=50, blank=True, null=True)  # british pronunciation code
    amevar_pron = models.CharField(max_length=50, blank=True, null=True)  # american variant pronunciation code
    viet_pron_code = models.CharField(max_length=255, blank=True, null=True)  # Vietnamese pronunciation (JSON array); the American/flapped form (T -> đ)
    viet_pron_code_standard = models.CharField(max_length=255, blank=True, null=True)  # Vietnamese pronunciation (JSON array); the STANDARD/non-flapped form (keeps t)
    viet_pron_regional_variant = models.CharField(max_length=255, blank=True, default="")  # regional variant note; filled in manually after populate
    frequency = models.CharField(max_length=20, blank=True, null=True)
    grammar = models.CharField(max_length=100, blank=True, null=True)
    video_url = models.TextField(blank=True, null=True)
    # Blob name (without ".mp3") of this POS's pronunciation audio in the "tts-audio" container.
    # Set by create_azure_audio when audio is generated; empty means "no audio yet".
    audio_blob = models.CharField(max_length=255, blank=True, default="")

    def __str__(self):
        return self.name

class Sense(models.Model):
    pos = models.ForeignKey(PartOfSpeech, on_delete=models.CASCADE, related_name="senses")
    sense_number = models.SmallIntegerField(default=0)
    definition = models.TextField(max_length=1000, blank=True, null=True)
    def_translation = models.TextField(max_length=1000, blank=True, null=True)
    cross_reference = models.CharField(max_length=400, blank=True, null=True)  # e.g., "title/head_word"
    # cross_reference example:  be rewarded (with something)/be-rewarded-with-something
    grammar = models.CharField(max_length=80, blank=True, null=True)
    related_words = models.CharField(max_length=200, blank=True, null=True)  # e.g., "run, running, ran"

    def __str__(self):
        return f"{self.pos.name} - Sense {self.sense_number}"
    
class Idiom(models.Model):
    pos = models.ForeignKey(PartOfSpeech, on_delete=models.CASCADE, related_name="idioms")
    phrase = models.TextField(max_length=700, blank=True, null=True)
    translation = models.TextField(max_length=1000, blank=True, null=True)

    def __str__(self):
        return f"{self.pos.name} - Idiom {self.phrase}"
    
class Example(models.Model):
    sense = models.ForeignKey(Sense, on_delete=models.CASCADE, related_name="examples")
    example_number = models.SmallIntegerField(default=0)
    difficulty_level = models.SmallIntegerField(default=0)  # e.g., 0 for easy, 1 for medium..5 for hard
    sentence = models.TextField(max_length=1000, blank=True, null=True)
    translation = models.TextField(max_length=1200, blank=True, null=True)
    grammar_point = models.CharField(max_length=100, blank=True, null=True)  # e.g., "be rewarded (with something)"

    def __str__(self):
        return f"{self.sense.lcode_entry.head_word} - Example {self.example_number}"
    
    

class StudentShadowing(models.Model):
    """One shadowing or Normal Speaking take by a student (see mode): the result the teacher
    receives, kept for good (Redis keeps it only while the exercise lasts). The recording is in S3 at recording_s3_key
    (audios/live_students_shadowing_recordings/<shadowing_id>/<user>_attempt<n>.wav)."""
    student = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name="shadowing_takes")
    user_name = models.CharField(max_length=150)  # kept if the account is deleted
    shadowing_id = models.CharField(max_length=64, db_index=True)  # the exercise the teacher sent
    sentence = models.TextField()
    # How the teacher sent the exercise: "shadowing" (Send For Shadowing, the students hear the
    # reference) or "speaking" (Send For Speaking, Speaking → Normal Speaking: no reference to hear).
    # Both keep their recordings in the same S3 folder. "" on takes saved before 2026-12-25 (unknown).
    mode = models.CharField(max_length=16, blank=True, default="")
    # 1, 2, 3... per student and exercise: tells apart the takes of the same sentence.
    attempt = models.PositiveIntegerField()
    recording_s3_key = models.CharField(max_length=255, blank=True, default="")  # "" if the upload failed
    # The reference the student shadowed (the exercise's audio, audios/shadowing_reference_sentences/<shadowing_id>.mp3).
    # That folder is cleared by an S3 rule after 30 days (as the students' recordings), so the file may be gone later.
    reference_s3_key = models.CharField(max_length=255, blank=True, default="")
    # The main scores, for listing and sorting (null when not measured); the rest is in evaluation.
    overall_score_pct = models.FloatField(null=True, blank=True)
    pronunciation_score_pct = models.FloatField(null=True, blank=True)
    stress_match_pct = models.FloatField(null=True, blank=True)       # sentence stress
    word_stress_score_pct = models.FloatField(null=True, blank=True)  # Word Syllables Stress Check
    melody_score_pct = models.FloatField(null=True, blank=True)       # its melody part
    # The linking (connected speech) result as text: VoiceAnalyzer's summary, then one line per
    # targeted pair, e.g. "1 / 2 targeted links linked\nmake_it: linked\nturn_it: not linked
    # (Pause detected ...)". "" when linking wasn't checked.
    words_link_assessment = models.TextField(blank=True, default="")
    # The student page's own transcription of the take (OpenAI, /api/speech-to-text/), sent with
    # Submit; "" when it failed or wasn't sent (older pages).
    openai_transcription = models.TextField(blank=True, default="")
    options = models.JSONField(default=dict, blank=True)     # the teacher's scoring options
    evaluation = models.JSONField(default=dict, blank=True)  # VoiceAnalyzer_Claude's full reply
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "students_shadowing"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["user_name", "shadowing_id", "attempt"],
                                    name="students_shadowing_unique_attempt"),
        ]

    def __str__(self):
        return f"{self.user_name} #{self.attempt}: {self.sentence[:40]}"
