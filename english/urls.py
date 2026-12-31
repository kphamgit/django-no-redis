from django.urls import path
from . import audio_views, group_views, views
from django.http import JsonResponse

urlpatterns = [

    # LIST views
   
    path("users/list", views.UserListView.as_view(), name="user-list"),
    path("users/create/", views.UserCreateView.as_view(), name="user-create"),
    path("users/bulk_delete/", views.user_bulk_delete, name="user-bulk-delete"),
    path("users/<int:user_id>/detail/", views.get_user_detail, name="user-detail"),
    path("users/<int:user_id>/update/", views.update_user, name="user-update"),
    path("groups/", group_views.groups, name="groups"),
    path("groups/<int:pk>/", group_views.group_detail, name="group-detail"),
    path("levels/list", views.LevelListView.as_view(), name="level-list"),
    path("levels/<int:pk>/categories/", views.CategoryListView.as_view(), name="category-list"),
    path("categories/<int:pk>/units/", views.UnitListView.as_view(), name="unit-list"),
    path("units/<int:pk>/quizzes", views.QuizListView.as_view(), name="quiz-list"),
    path("quizzes/<int:pk>/questions", views.QuestionListView.as_view(), name="question-list"),
    # retrieve questions in a quiz starting from a specific question number
    path("quizzes/<int:pk>/questions/<int:starting_question_number>", views.QuestionPartialListView.as_view(), name="question-list"),
    path("quizzes/<int:pk>/questions/<int:starting_question_number>/<int:number_of_questions>/", views.QuestionRangeListView.as_view(), name="question-range-list"),
    path("quizzes/<int:pk>/video_segments/", views.VideoSegmentListView.as_view(), name="video-segment-list"),
    # for video segments list, pk is quiz_id of the quiz that the video segments belong to
    
    # end LIST views
    path("quizzes/retrieve/<int:pk>/", views.QuizRetrieveView.as_view(), name="quiz-retrieve"),
    
    # CREATE views
    path("levels/", views.LevelCreateView.as_view(), name="level-create"),
    path("categories/", views.CategoryCreateView.as_view(), name="category-create"),
    path("units/", views.UnitCreateView.as_view(), name="unit-create"),
    path("quizzes/", views.QuizCreateView.as_view(), name="quiz-create"),
    path("questions/", views.QuestionCreateView.as_view(), name="question-create"),
    path("video_segments/", views.VideoSegmentCreateView.as_view(), name="video-segment-create"),
    
    # END CREATE views
    
    path("quizzes/<int:pk>/move/", views.move_quiz),
    path("categories/<int:pk>/move/", views.move_category),  # a category and its units to another level
    path("units/<int:pk>/move/", views.move_unit),  # a unit and its quizzes to another category  # for moving quiz to different category/unit/level
     path("quizzes/<int:pk>/assign/", views.assign_quiz),
     
    # RETRIEVE views
    path("quizzes/<int:pk>/video_segments/retrieve_by_segment_number/<int:segment_number>/", views.VideoSegmentRetrieveByNumberView.as_view(), name="video-segment-retrieve-by-number"),
    path("video_segments/retrieve/<int:pk>/", views.VideoSegmentRetrieveView.as_view(), name="video-segment-retrieve"),
    
    # only retrieve level info, such as level name and number, without categories 
    path("levels/<int:pk>/", views.LevelRetrieveView.as_view(), name="level-retrieve"),
    path("categories/<int:pk>/", views.CategoryRetrieveView.as_view(), name="category-retrieve"),
    path("units/<int:pk>/", views.UnitRetrieveView.as_view(), name="unit-retrieve"),
    
    # clone views
    path("questions/<int:pk>/clone", views.QuestionCloneView.as_view(), name="question-clone"),
    path("quizzes/<int:pk>/clone", views.clone_quiz, name="quiz-clone"),
    
    # EDIT views
    path("levels/<int:pk>/edit", views.LevelEditView.as_view(), name="level-edit"),
    path("categories/<int:pk>/edit", views.CategoryEditView.as_view(), name="category-edit"),
    path("questions/<int:pk>/", views.QuestionEditView.as_view(), name="question-edit"),
    path("quizzes/<int:pk>/", views.QuizEditView.as_view(), name="quiz-edit"),
    path("units/<int:pk>/edit", views.UnitEditView.as_view(), name="unit-edit"),
    path("video_segments/<int:pk>/", views.VideoSegmentEditView.as_view(), name="video-segment-edit"),
    # end EDIT views
    
    path("quiz_attempts/", views.quiz_attempt_list),
    path("quiz_attempts/bulk_delete/", views.quiz_attempt_bulk_delete),
    path("quiz_attempts/<int:pk>/question_attempts/", views.quiz_attempt_get_question_attempts),

    path("items/delete/<int:pk>/", views.ItemDeleteView.as_view(), name="item-delete"),
    # item can be : level, category, sub_category, unit, quiz, question
    # utilities
    path("category/renumber", views.CategoryRenumberView.as_view(), name="categories-renumber"),
    path("level/renumber", views.LevelRenumberView.as_view(), name="levels-renumber"),
    path("unit/renumber", views.UnitRenumberView.as_view(), name="units-renumber"),
    path("quiz/renumber", views.QuizRenumberView.as_view(), name="quizzes-renumber"),
    path("question/renumber", views.QuestionRenumberView.as_view(), name="question-renumber"),
    path("video_segment/renumber", views.VideoSegmentRenumberView.as_view(), name="question-renumber"),
    path("quizzes/<int:quiz_id>/location/", views.quiz_location, name="quiz-location"),

    path("get_recordings_from_s3/", views.get_s3_recordings, name="get-recordings"),
    path("download-recording/", views.download_recording, name="download-recording"),
    path("delete-audio/", views.delete_audio, name="delete-audio"),
    path("batch-delete-files/", views.batch_delete_files, name="batch-delete-files"),
    
    #populate-viet-dictionary
    path("populate-viet-dictionary/", views.populate_viet_dictionary, name="populate-viet-dictionary"),
    path("read-dictionary/", views.read_dictionary, name="read-dictionary"),
    path("viet-dictionary/words/", views.list_viet_dictionary_words, name="viet-dictionary-words"),
    path("tokenize-text/", views.tokenize_text, name="tokenize-text"),
    path("google_tts/", views.google_tts, name="google-tts"),
    path("audios/", audio_views.audios, name="audios"),
    path("audios/phonics/", audio_views.audios_phonics, name="audios-phonics"),
    path("audios/check/", audio_views.audios_check, name="audios-check"),
    path("audios/build_sentence/", audio_views.audios_build_sentence, name="audios-build-sentence"),
    path("audios/save_built_sentence/", audio_views.audios_save_built_sentence, name="audios-save-built-sentence"),
    path("audios/stray/", audio_views.audio_stray_file, name="audio-stray-file"),
    path("word_audio/", audio_views.create_word_audio_view, name="word-audio"),
    path("word_audio/check/", audio_views.word_audio_check, name="word-audio-check"),
    path("audios/<int:pk>/", audio_views.audio_detail, name="audio-detail"),
    path("audios/<int:pk>/file/", audio_views.audio_file, name="audio-file"),
    # populate-longman-dictionary
    path("delete-dictionary-entry/", views.delete_dictionary_entry, name="delete-dictionary-entry"),
    path("populate-longman-dictionary/", views.populate_longman_dictionary, name="populate-longman-dictionary"),
    # update-sense
    path("update-dictionary-sense/<int:pk>/", views.sense_detail, name="update-dictionary-sense"),
    path("update-part-of-speech/<int:pk>/", views.update_part_of_speech, name="update-part-of-speech"),
    path("ipa-codes/", views.ipa_codes, name="ipa-codes"),
    path("longman-ipa/", views.longman_ipa, name="longman-ipa"),
    path("sound-spellings/", views.sound_spellings, name="sound-spellings"),
    path("sound-spellings/preview/", views.preview_sound_spellings, name="sound-spellings-preview"),
    path("examples/", views.create_example, name="example-create"),
    path("examples/<int:pk>/", views.update_example, name="example-update"),

    # path("nlp-test/", views.nlp_test, name="nlp-test"),
]

