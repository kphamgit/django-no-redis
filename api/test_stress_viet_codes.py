"""Django sends VoiceAnalyzer the stress words' Vietnamese pronunciation codes (it makes none
itself): the teacher's typed code, else Django's own (dictionary first, else made on the fly),
and marks in the reply where each one came from."""

import json
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from api import shadowing_views as views

# What _sentence_viet_words gives for "I record a record of my apology." (one entry per word).
SENTENCE = "I record a record of my apology."
WORDS = [
    {"word": "I", "pos": "PRON", "code": "ai", "from": "generated"},
    {"word": "record", "pos": "VERB", "code": "rờ-kố(r)đ", "from": "dictionary"},
    {"word": "a", "pos": "DET", "code": "ờ", "from": "dictionary"},
    {"word": "record", "pos": "NOUN", "code": "rớ-kồ(r)đ", "from": "dictionary"},
    {"word": "of", "pos": "ADP", "code": "ờ-v", "from": "generated"},
    {"word": "my", "pos": "PRON", "code": "mai", "from": "generated"},
    {"word": "apology", "pos": "NOUN", "code": "ơ-pá-lơ-ji", "from": "generated"},
]


class StressVietCodesTests(SimpleTestCase):
    def setUp(self):
        p = patch.object(views, "_sentence_viet_words", return_value=WORDS)
        self.viet_words = p.start()
        self.addCleanup(p.stop)

    def test_only_the_stress_words_with_where_each_came_from(self):
        text, sources = views._stress_viet_codes(SENTENCE, "record, apology", "")
        self.assertEqual(json.loads(text), {"record": "rờ-kố(r)đ", "apology": "ơ-pá-lơ-ji"})
        self.assertEqual(sources, {"record": "dictionary", "apology": "generated"})

    def test_the_teachers_typed_code_wins(self):
        typed = json.dumps({"Apology": "ơ-pô-lơ-di"}, ensure_ascii=False)
        text, sources = views._stress_viet_codes(SENTENCE, "record, apology", typed)
        self.assertEqual(json.loads(text), {"record": "rờ-kố(r)đ", "apology": "ơ-pô-lơ-di"})
        self.assertEqual(sources, {"record": "dictionary", "apology": "teacher"})

    def test_older_typed_pairs_are_read_too(self):
        text, sources = views._stress_viet_codes(SENTENCE, "apology", "apology: ơ-pô-lơ-di")
        self.assertEqual(json.loads(text), {"apology": "ơ-pô-lơ-di"})
        self.assertEqual(sources, {"apology": "teacher"})
        self.viet_words.assert_not_called()  # every stress word typed: nothing to look up

    def test_no_stress_words_no_codes(self):
        self.assertEqual(views._stress_viet_codes(SENTENCE, "", ""), ("", {}))
        self.viet_words.assert_not_called()

    def test_a_word_without_a_code_is_left_out(self):
        text, sources = views._stress_viet_codes(SENTENCE, "photography", "")
        self.assertEqual((text, sources), ("", {}))

    def test_evaluate_sends_the_codes_and_marks_their_source(self):
        reply = {"word_stress_check": {"words": [
            {"word": "record", "syllabified": {"viet": "rờ-kố(r)đ", "viet_source": "client"}},
            {"word": "apology", "syllabified": {"viet": None, "viet_source": None}},
        ]}}
        res = MagicMock(ok=True, status_code=200)
        res.json.return_value = reply
        options = {"targeted_words": "", "strict_connected_speech": False, "fall_match_ratio": 0.75,
                   "rise_match_ratio": 0.5, "stress_words": "record", "stress_words_viet": ""}
        with patch.object(views.requests, "post", return_value=res) as post, \
                patch.object(views, "_add_hyphenation"):
            evaluation, error = views._evaluate(SENTENCE, options, None, "ref.mp3", b"wav")
        self.assertIsNone(error)
        self.assertEqual(json.loads(post.call_args.kwargs["data"]["stress_words_viet"]), {"record": "rờ-kố(r)đ"})
        words = evaluation["word_stress_check"]["words"]
        self.assertEqual(words[0]["syllabified"]["viet_source"], "dictionary")
        self.assertIsNone(words[1]["syllabified"]["viet_source"])  # no code: left alone
