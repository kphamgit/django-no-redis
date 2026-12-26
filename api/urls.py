from django.urls import path
from . import views
from . import phonics_views
from . import slow_speaking_views
from . import ipa_views
from . import shadowing_views
from . import playground_views
from . import practice_views
from . import azure_pronunciation_views
from django.http import JsonResponse
from english import views as english_views


#/api/quizzes/${quizId}/questions/${questionNumber}/`)

urlpatterns = [
    
    path('send-notification/', views.send_notification, name='send_notification'),
    path("me/", views.current_user, name="current-user"),
    path("me/group_members/", views.my_group_members, name="my-group-members"),
    path("logout/", views.logout_user, name="logout"),
    path("force-logout/", views.force_logout_user, name="force-logout"),

    # spaCy lemmatization
    path("lemmatize/", views.lemmatize, name="lemmatize"),

    # lemminflect word inflection
    path("inflect/", views.inflect, name="inflect"),

    # Forgot / reset password — DEV ONLY (no token, insecure; localhost use)
    path("account/lookup/", views.lookup_account, name="account-lookup"),
    path("account/reset-password/", views.reset_password, name="reset-password"),

    # Forgot / reset password — SECURE token-based flow (production-ready shape)
    path("account/request-reset/", views.request_password_reset, name="request-password-reset"),
    path("account/confirm-reset/", views.confirm_password_reset, name="confirm-password-reset"),
    
    path("levels/", views.level_list, name="level-list"),
    path("categories/<int:category_id>/units/", views.UnitListView.as_view(), name="unit-list"),
    path("quizzes/<int:pk>/", views.QuizDetailView.as_view(), name="quiz-detail"),  # pk is quiz_id
    #TextToSpeechView
    
    #path("text_to_speech_openai/", views.speak, name="text-to-speech"),
    path("text_to_speech_openai/", views.speak_realtime, name="text-to-speech"),
    #path("text_to_speech_azure/", views.generate_azure_audio, name="text-to-speech-azure"),
    path("speech-to-text/", views.openai_transcription, name="speech-to-text"),
    path("translate/", views.translate_auto, name="translate"),
    path("grammar-check/", views.grammar_check, name="grammar-check"),
    path("grammar-fix/", views.grammar_fix, name="grammar-fix"),
    # Save audio to S3 AND transcribe it in one request
    path("transcribe-and-save/", views.transcribe_and_save, name="transcribe-and-save"),
    # Save a teacher's pasted image to S3 (fixed per-teacher key)
    path("upload-image/", views.upload_image, name="upload-image"),

    #Amazon S3
   
    path("create_eleven_lab_audio/", views.generate_eleven_lab_audio_and_save_to_azure, name='generate_save_eleven_lab_audio_to_azure'),
    # ElevenLabs audio returned directly (not saved), e.g. the teacher's Shadowing reference
    path("eleven_lab_voices/", views.eleven_lab_voices, name="eleven-lab-voices"),
    path("eleven_lab_tts/", views.eleven_lab_tts, name="eleven-lab-tts"),
    # Amazon Polly (neural) audio returned directly, for the teacher's Shadowing reference
    path("polly_tts/", views.polly_tts, name="polly-tts"),
    # Shadowing: teacher sends a reference, students' recordings are scored by VoiceAnalyzer_Claude
    path("shadowing/send/", shadowing_views.shadowing_send, name="shadowing-send"),
    path("shadowing/assess/", shadowing_views.shadowing_assess, name="shadowing-assess"),
    path("shadowing/submit/", shadowing_views.shadowing_submit, name="shadowing-submit"),
    path("shadowing/assess_question/", shadowing_views.shadowing_assess_question, name="shadowing-assess-question"),
    path("shadowing/question_viet/<int:question_id>/", shadowing_views.shadowing_question_viet, name="shadowing-question-viet"),
    path("shadowing/analyze_reference/", shadowing_views.shadowing_analyze_reference, name="shadowing-analyze-reference"),
    path("shadowing/results/", shadowing_views.shadowing_results, name="shadowing-results"),
    path("shadowing/save_sentence/", shadowing_views.shadowing_save_sentence, name="shadowing-save-sentence"),
    path("shadowing/word_stress/", shadowing_views.shadowing_word_stress, name="shadowing-word-stress"),
    path("shadowing/student_recordings/", shadowing_views.shadowing_student_recordings, name="shadowing-student-recordings"),
    path("shadowing/take_recording/<int:take_id>/", shadowing_views.shadowing_take_recording, name="shadowing-take-recording"),
    path("shadowing/student_recordings/<int:pk>/", shadowing_views.shadowing_take_detail, name="shadowing-take-detail"),
    path("shadowing/delete_takes/", shadowing_views.shadowing_delete_takes, name="shadowing-delete-takes"),
    path("shadowing/judge_take/", shadowing_views.shadowing_judge_take, name="shadowing-judge-take"),
    path("shadowing/question_takes/", shadowing_views.shadowing_question_takes, name="shadowing-question-takes"),
    path("shadowing/judge_question_take/", shadowing_views.shadowing_judge_question_take, name="shadowing-judge-question-take"),
    path("shadowing/delete_question_takes/", shadowing_views.shadowing_delete_question_takes, name="shadowing-delete-question-takes"),

    # PhonicsAnalyser: isolated phonics & voiceless training pipeline via VoiceAnalyzer (/api/v1/phonics/*)
    path("phonics/attempt/", phonics_views.phonics_attempt, name="phonics-attempt"),
    path("phonics/pronounce/", phonics_views.phonics_pronounce, name="phonics-pronounce"),
    path("phonics/phonemes/", phonics_views.phonics_phonemes, name="phonics-phonemes"),
    path("phonics/videos/", phonics_views.phonics_videos, name="phonics-videos"),
    path("phonics/health/", phonics_views.phonics_health, name="phonics-health"),
    path("phonics/send/", phonics_views.phonics_send, name="phonics-send"),
    path("phonics/submit/", phonics_views.phonics_submit, name="phonics-submit"),
    path("phonics/results/", phonics_views.phonics_results, name="phonics-results"),
    path("phonics/recording/", phonics_views.phonics_recording, name="phonics-recording"),
    path("phonics/question_sounds/", phonics_views.phonics_question_sounds, name="phonics-question-sounds"),
    path("phonics/assess_question/", phonics_views.phonics_assess_question, name="phonics-assess-question"),
    path("phonics/question_takes/", phonics_views.phonics_question_takes, name="phonics-question-takes"),
    path("phonics/judge_take/", phonics_views.phonics_judge_take, name="phonics-judge-take"),
    path("phonics/delete_question_takes/", phonics_views.phonics_delete_question_takes, name="phonics-delete-question-takes"),
    path("phonics/live_takes/", phonics_views.phonics_live_takes, name="phonics-live-takes"),
    path("phonics/judge_live_take/", phonics_views.phonics_judge_live_take, name="phonics-judge-live-take"),
    path("phonics/delete_live_takes/", phonics_views.phonics_delete_live_takes, name="phonics-delete-live-takes"),
    # Slow Speaking (the teacher's Speaking → Slow Speaking tab): VoiceAnalyzer's /api/v1/slow-speaking/*
    path("slow_speaking/sounds/", slow_speaking_views.slow_speaking_sounds, name="slow-speaking-sounds"),
    path("slow_speaking/send/", slow_speaking_views.slow_speaking_send, name="slow-speaking-send"),
    path("slow_speaking/attempt/", slow_speaking_views.slow_speaking_attempt, name="slow-speaking-attempt"),
    path("slow_speaking/submit/", slow_speaking_views.slow_speaking_submit, name="slow-speaking-submit"),
    path("slow_speaking/results/", slow_speaking_views.slow_speaking_results, name="slow-speaking-results"),
    path("slow_speaking/recording/", slow_speaking_views.slow_speaking_recording, name="slow-speaking-recording"),
    path("slow_speaking/assess_question/", slow_speaking_views.slow_speaking_assess_question, name="slow-speaking-assess-question"),
    path("slow_speaking/question_takes/", slow_speaking_views.slow_speaking_question_takes, name="slow-speaking-question-takes"),
    path("slow_speaking/judge_question_take/", slow_speaking_views.slow_speaking_judge_question_take, name="slow-speaking-judge-question-take"),
    path("slow_speaking/delete_question_takes/", slow_speaking_views.slow_speaking_delete_question_takes, name="slow-speaking-delete-question-takes"),
    path("slow_speaking/live_takes/", slow_speaking_views.slow_speaking_live_takes, name="slow-speaking-live-takes"),
    path("slow_speaking/judge_live_take/", slow_speaking_views.slow_speaking_judge_live_take, name="slow-speaking-judge-live-take"),
    path("slow_speaking/delete_live_takes/", slow_speaking_views.slow_speaking_delete_live_takes, name="slow-speaking-delete-live-takes"),

    # Isolated IPA Training pipeline (/api/v1/phonics/ipa/*)
    path("ipa/config/", ipa_views.ipa_config, name="ipa-config"),
    path("ipa/preview/", ipa_views.ipa_preview, name="ipa-preview"),
    path("ipa_cloze/preview/", ipa_views.ipa_cloze_preview, name="ipa-cloze-preview"),
    path("ipa_cloze/symbols/", ipa_views.ipa_cloze_symbols, name="ipa-cloze-symbols"),
    path("ipa/pronounce/", ipa_views.ipa_pronounce, name="ipa-pronounce"),
    path("ipa/attempt/", ipa_views.ipa_attempt, name="ipa-attempt"),
    path("ipa/send/", ipa_views.ipa_send, name="ipa-send"),
    # Playground: a student's recording, passed to the teacher (api/playground_views.py)
    path("playground/voice/", playground_views.playground_voice, name="playground-voice"),
    path("playground/voices/", playground_views.list_playground_voices, name="playground-voices"),
    path("playground/voice/delete/", playground_views.delete_playground_voices, name="playground-voice-delete"),
    path("ipa/submit/", ipa_views.ipa_submit, name="ipa-submit"),
    path("ipa/results/", ipa_views.ipa_results, name="ipa-results"),
    path("ipa/recording/", ipa_views.ipa_recording, name="ipa-recording"),
    path("ipa/live_takes/", ipa_views.ipa_live_takes, name="ipa-live-takes"),
    path("ipa/judge_live_take/", ipa_views.ipa_judge_live_take, name="ipa-judge-live-take"),
    path("ipa/delete_live_takes/", ipa_views.ipa_delete_live_takes, name="ipa-delete-live-takes"),

    # Azure Speech Pronunciation Assessment (teacher evaluation tab)
    path("azure-pronunciation/status/", azure_pronunciation_views.azure_pronunciation_status, name="azure-pronunciation-status"),
    path("azure-pronunciation/assess/", azure_pronunciation_views.azure_pronunciation_assess, name="azure-pronunciation-assess"),
    path("azure-pronunciation/send/", azure_pronunciation_views.azure_pronunciation_send, name="azure-pronunciation-send"),
    path("azure-pronunciation/submit/", azure_pronunciation_views.azure_pronunciation_submit, name="azure-pronunciation-submit"),
    path("azure-pronunciation/results/", azure_pronunciation_views.azure_pronunciation_results, name="azure-pronunciation-results"),
    path("azure-pronunciation/recording/", azure_pronunciation_views.azure_pronunciation_recording, name="azure-pronunciation-recording"),
  
    #Microsoft Azure Text-to-Speech
    path("create-azure-audio/", views.create_azure_audio, name="create-azure-audio"),
    
    #mark_completed
    path("video_quiz_attempts/create/", views.create_video_quiz_attempt),     # pk is quiz_id
    
    path("video_segments/<int:pk>/get_questions/", views.get_video_segment_questions),     # pk is quiz_id
    path("video_segments/<int:pk>/next_question/", views.get_next_segment_question, name="next-segment-question"),  # pk is video_segment_id
    
    # path("/<int:pk>/questions/<int:starting_question_number>/<int:number_of_questions>/", views.QuestionRangeListView.as_view(), name="question-range-list"),
    
    
    path("quiz_attempts/get_or_create/<int:pk>/", views.get_or_create_quiz_attempt),     # pk is quiz_id
    path("quiz_attempts/get_or_create_react_native/<int:pk>/", views.get_or_create_quiz_attempt_react_native),   
    # path("quiz_attempts/<int:pk>/create_next_question_attempt/", views.create_question_attempt),  # pk is quiz_attempt_id
    path("quiz_attempts/<int:pk>/create_question_attempt/", views.create_question_attempt),  # pk is quiz_attempt_id
    path("quiz_attempts/<int:pk>/create_next_question_attempt/", views.create_next_question_attempt), 
    path("quiz_attempts/<int:pk>/reset/", views.reset_quiz_attempt),  # pk is quiz_attempt_id
    path("quiz_attempts/<int:pk>/mark_completed/", views.mark_quiz_attempt_completed),  # pk is quiz_attempt_id
    path("quiz_attempts/<int:pk>/set_review_mode/", views.set_review_mode),  # pk is quiz_attempt_id
    # api.get(`/api/quiz_attempts/${quizAttempt?.id}/incorrect_questions/`) //replenish_incorrect_questions
    path("quiz_attempts/<int:pk>/get_incorrect_question_attempt/", views.get_next_incorrect_question_attempt),  # pk is quiz_attempt_id
    path("quiz_attempts/<int:pk>/incorrect_count/", views.get_incorrect_count, name="incorrect-count"),  # pk is quiz_attempt_id
    path("quiz_attempts/<int:pk>/incorrect_questions/", views.get_incorrect_questions),  # pk is quiz_attempt_id
    path("quiz_attempts/<int:pk>/replenish_incorrect_questions/", views.replenish_incorrect_questions),  # pk is quiz_attempt_id
    path("quiz_attempts/<int:pk>/replenish_incorrect_questions_react_native/", views.replenish_incorrect_questions_react_native),  # pk is quiz_attempt_id
    
    path("quiz_attempts/<int:pk>/continue/", views.continue_quiz_attempt),  # pk is quiz_attempt_id   
  
    path("video_question_attempts/<int:pk>/process/", views.process_video_question_attempt),  # pk is quiz_attempt_id
    path("question_attempts/<int:pk>/process/", views.process_question_attempt),  # pk is quiz_attempt_id
    path("question_attempts/<int:pk>/process_timeout/", views.process_timeout),  # pk is quiz_attempt_id
    path("process_live_question_attempt/", views.process_live_question_attempt),  # pk is quiz_attempt_id
    # Practices: answered until right, each question's tries counted (api/practice_views.py)
    path("practices/<int:quiz_id>/start/", practice_views.start_practice),
    path("practice_attempts/<int:pk>/check/", practice_views.check_practice_answer),
    path("practice_attempts/<int:pk>/finish/", practice_views.finish_practice),
    path("practice_attempts/", practice_views.list_practice_attempts),
    path("practice_attempts/<int:pk>/questions/", practice_views.practice_attempt_questions),
    path("practice_attempts/bulk_delete/", practice_views.delete_practice_attempts),
    path("quizzes/<int:quiz_id>/copy_as_practice/", practice_views.copy_quiz_as_practice),
    path("start_live_quiz/<int:pk>/", views.start_live_quiz),  # pk is live quiz_id
    path("send_live_question_number/<int:pk>/", views.send_live_question_number),  # pk is live question number
    path("quizzes/<int:quiz_id>/questions/<int:question_number>/", views.get_question_by_number),
    path("quizzes/<int:quiz_id>/questions/<int:question_number>/live/", views.get_question_by_number_live),
    path("assignments/pending/", views.get_pending_assignments, name="pending-assignments"),
    path("users/<int:user_id>/assignments/", views.get_user_assignments, name="user-assignments"),
    path("assignment_students/<int:assignment_student_id>/", views.delete_assignment_student, name="delete-assignment-student"),
  
    path("cards/", english_views.CardCreateView.as_view(), name="card-create"),
    path("quizzes/<int:quiz_id>/cards/", views.get_quiz_cards, name="quiz-cards"),
    path("cards/<int:card_id>/delete/", views.delete_card, name="delete-card"),
    path("cards/remove-from-review/", views.remove_cards_from_review, name="remove-cards-from-review"),
    path("quizzes/<int:quiz_id>/cards/due/", views.get_due_cards, name="due-cards"),
    path("cards/due/", views.get_all_due_cards, name="all-due-cards"),
    path("cards/all/", views.get_all_cards_for_user, name="all-cards"),
    path("cards/<int:card_id>/question/", views.get_card_question, name="card-question"),
    path("cards/<int:card_id>/answer/", views.answer_card, name="answer-card"),
    path("cards/<int:card_id>/review/", views.review_card, name="review-card"),
    path("cards/review-log/", views.get_review_log, name="card-review-log"),
    path("cards/<int:card_id>/add-to-review/", views.add_card_to_review, name="add-card-to-review"),
    path("cards/from-sense/<int:sense_id>/add-to-review/", views.add_sense_card_to_review, name="sense-card-add-to-review"),
    path("cards/check-senses/", views.check_cards_for_senses, name="check-cards-for-senses"),
    path("audio/check-words/", views.check_words_audio, name="check-words-audio"),
    path("quizzes/<int:quiz_id>/cards/reset/", views.reset_card_progress, name="reset-card-progress"),

    # use only by tienganhbabbel
    path("question_attempts/<int:pk>/update/", views.update_question_attempt),  # pk is quiz_attempt_id
    
    #/api/video_question_attempts/261/process/
    #live_question_number
] 
   #process_live_question_att
   #process_live_question_attempt