"""IPA Cloze questions (format 16, api/ipa_cloze.py): shorthand, the answer key made on save, grading."""

from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from api import ipa_cloze
from api.ipa_cloze import ShorthandError, answer_key, answer_to_ipa, check_ipa_cloze, content_problem, to_ipa
from api.models import Category, Level, Question, Quiz, Unit
from api.utils import check_answer

REAL_ALIASES = ipa_cloze.aliases
ALIASES = {"ɪ": "ɪ", "ee": "iː", "ay": "eɪ", "ng": "ŋ", "sh": "ʃ", "a": "æ", "o": "ɑː", "i": "ɪ", "u": "ʌ", "ờ": "ə"}


class ShorthandTestCase(TestCase):
    def setUp(self):
        p = patch.object(ipa_cloze, "aliases", return_value=ALIASES)
        p.start()
        self.addCleanup(p.stop)


class ShorthandTests(ShorthandTestCase):
    def test_shorthand_to_ipa(self):
        self.assertEqual(to_ipa("pees"), "piːs")
        self.assertEqual(to_ipa("sheep"), "ʃiːp")  # sh, not s + h
        self.assertEqual(to_ipa("sing"), "sɪŋ")    # ng, not n + g
        self.assertEqual(to_ipa("'hapee"), "ˈhæpiː")
        self.assertEqual(to_ipa("gat"), "ɡæt")
        self.assertEqual(answer_to_ipa(" /p ees/ "), "/piːs/")

    def test_a_symbol_listed_as_itself_is_typed_as_is(self):
        self.assertEqual(to_ipa("sɪt"), "sɪt")
        self.assertEqual(ipa_cloze.symbol_buttons(), ["ɪ", "ee", "ay", "ng", "sh"])  # not a, o, i, u, ờ

    def test_only_the_list_and_consonant_letters(self):
        for bad in ("piːs", "pes", "cat", "Pees", "pees2"):
            with self.assertRaises(ShorthandError, msg=bad):
                to_ipa(bad)
        for bad in ("pees", "/pees", "//"):
            with self.assertRaises(ShorthandError, msg=bad):
                answer_to_ipa(bad)

    def test_the_real_list_loads(self):
        ipa_cloze._aliases_cache = None
        table = REAL_ALIASES()  # api/ipa_aliases.json, not the test list
        self.assertEqual(table["ee"], "iː")
        self.assertFalse(any(k.startswith("_") for k in table))


class IpaClozeGradingTests(ShorthandTestCase):
    def grade(self, answers, key):
        return [(r["score"], r["error_flag"]) for r in check_ipa_cloze(answers, key)["cloze_question_results"]]

    def test_answers_are_compared_as_ipa(self):
        result = check_answer(16, "/pees/|/sheep/", "/pees/|/sheep/")
        self.assertEqual((result["score"], result["error_flag"]), (10, False))
        self.assertEqual(self.grade("/p ee s/", "/pees/"), [(5, False)])  # spaces don't matter
        self.assertEqual(self.grade("/pis/", "/pees/"), [(0, True)])      # ɪ isn't iː

    def test_slashes_are_required_and_bad_shorthand_is_wrong(self):
        self.assertEqual(self.grade("pees|/sheep/", "/pees/|/sheep/"), [(0, True), (5, False)])
        self.assertEqual(self.grade("/piːs/", "/pees/"), [(0, True)])  # real IPA isn't the shorthand

    def test_stress_marks_must_match_the_key(self):
        self.assertEqual(self.grade("/'hapee/", "/ˈhapee/"), [(5, False)])  # ' is ˈ
        self.assertEqual(self.grade("/hapee/", "/'hapee/"), [(0, True)])
        self.assertEqual(self.grade("/'kat/", "/kat/"), [(0, True)])

    def test_alternatives_and_empty_blanks(self):
        self.assertEqual(self.grade("/pis/", "/pees/*/pis/"), [(5, False)])
        result = check_ipa_cloze("/pees/", "/pees/|/sheep/")  # the second blank left empty
        self.assertEqual([r["user_answer"] for r in result["cloze_question_results"]], ["/pees/", ""])
        self.assertEqual(result["score"], 5)
        self.assertEqual(result["cloze_question_results"][0]["answer_key"], "/pees/")

    def test_a_blank_with_its_word(self):
        content = "I [miss | /mɪs/] my family; a [ piece|/pees/*/pis/ ] of cake."
        self.assertIsNone(content_problem(content))
        self.assertEqual(answer_key(content), "/mɪs/|/pees/*/pis/")
        self.assertEqual(ipa_cloze.blank_words(content), ["miss", "piece"])
        self.assertIn('"|"', content_problem("A [/pees/] of cake."))  # no word
        self.assertEqual(check_ipa_cloze("/mɪs/|/pis/", answer_key(content))["score"], 10)

    def test_answer_key_and_content_problems(self):
        self.assertEqual(answer_key("A [w | /pees/] of cake; a [ w | /sheep/ ]."), "/pees/|/sheep/")
        self.assertIsNone(content_problem("A [w | /pees/*/pis/] of cake."))
        self.assertIn("square brackets", content_problem("A /pees/ of cake."))
        self.assertIn("empty", content_problem("A [w | ] of cake."))
        self.assertIn("empty", content_problem("A [w | /pees/*] of cake."))
        self.assertIn('one "|"', content_problem("A [piece | /pees/ | /pis/] of cake."))
        self.assertIn("English word", content_problem("A [ | /pees/] of cake."))
        self.assertIn("square brackets", content_problem("A piece of cake."))
        self.assertIn("start and end with /", content_problem("A [piece | pees] of cake."))
        self.assertIn('"ː" isn\'t in the shorthand list', content_problem("A [w | /piːs/] of cake."))


class IpaClozeSaveTests(ShorthandTestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_user("t", password="x", is_staff=True))
        category = Category.objects.create(
            name="c", category_number=1, level=Level.objects.create(name="l", level_number=1))
        unit = Unit.objects.create(name="u", unit_number=1, category=category)
        self.quiz = Quiz.objects.create(name="q", quiz_number=1, unit=unit)

    def create(self, content, answer_key="typed by hand"):
        return self.client.post("/english/questions/", {
            "quiz_id": self.quiz.id, "question_number": 1, "format": 16, "content": content,
            "answer_key": answer_key, "instructions": "", "timeout": 30000}, format="json")

    def test_the_answer_key_is_made_from_the_content(self):
        res = self.create("A [w | /pees/] of cake, a [w | /sheep/].")
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(Question.objects.get().answer_key, "/pees/|/sheep/")

    def test_editing_the_content_remakes_the_key(self):
        question_id = self.create("A [w | /pees/] of cake.").json()["id"]
        res = self.client.patch(f"/english/questions/{question_id}/", {"content": "A [w | /sheep/]."}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(Question.objects.get().answer_key, "/sheep/")

    def test_a_hand_typed_key_is_replaced(self):
        question_id = self.create("A [w | /pees/] of cake.").json()["id"]
        res = self.client.patch(f"/english/questions/{question_id}/", {"answer_key": "/wrong/"}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(Question.objects.get().answer_key, "/pees/")

    def test_bad_content_is_refused(self):
        for content, why in (("A /pees/ of cake.", "square brackets"), ("A [w | /piːs/] of cake.", "shorthand list")):
            res = self.create(content)
            self.assertEqual(res.status_code, 400)
            self.assertIn(why, res.content.decode())
        self.assertFalse(Question.objects.exists())

    def test_the_chosen_student_buttons_are_kept_if_typeable(self):
        res = self.client.post("/english/questions/", {
            "quiz_id": self.quiz.id, "question_number": 1, "format": 16, "content": "A [w | /sɪt/].",
            "answer_key": "/sɪt/", "instructions": "", "timeout": 30000,
            "scoring_options": {"ipa_buttons": ["sh", "ɪ", "ʃ", "ɪ", "a", 3]}}, format="json")
        self.assertEqual(res.status_code, 201, res.content)
        # ʃ isn't typeable, a is a single letter
        self.assertEqual(Question.objects.get().scoring_options, {"ipa_buttons": ["sh", "ɪ"]})

    def test_preview_for_the_teacher_form(self):
        res = self.client.get("/api/ipa_cloze/preview/", {"content": "A [w | /pees/*/pis/] of cake."})
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertIsNone(body["problem"])
        self.assertEqual(body["answer_key"], "/pees/*/pis/")
        self.assertEqual(body["blanks"], [{"word": "w", "shorthand": "/pees/*/pis/", "ipa": ["/piːs/", "/pɪs/"]}])
        with_word = self.client.get("/api/ipa_cloze/preview/", {"content": "I [miss | /mɪs/] my family."}).json()
        self.assertEqual(with_word["blanks"], [{"word": "miss", "shorthand": "/mɪs/", "ipa": ["/mɪs/"]}])
        self.assertEqual(body["aliases"]["ee"], "iː")
        self.assertEqual(body["buttons"], ["ɪ", "ee", "ay", "ng", "sh"])
        symbols = self.client.get("/api/ipa_cloze/symbols/").json()
        self.assertEqual(symbols["buttons"], ["ɪ", "ee", "ay", "ng", "sh"])
        self.assertEqual(symbols["ipa"]["sh"], "ʃ")
        bad = self.client.get("/api/ipa_cloze/preview/", {"content": "A [w | /piːs/]."}).json()
        self.assertIn("shorthand list", bad["problem"])


class IpaClozeNoteTests(TestCase):
    """Why a wrong answer couldn't be read, shown to the student (check_ipa_cloze's "note")."""

    def setUp(self):
        patcher = patch("api.ipa_cloze.aliases", return_value={"ee": "iː", "ɪ": "ɪ"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def note(self, answer, key="/mɪs/"):
        return check_ipa_cloze(answer, key)["cloze_question_results"][0]["note"]

    def test_a_plain_i_points_to_the_ipa_symbol(self):
        self.assertEqual(self.note("/mis/"), '"i" isn\'t allowed: use the IPA symbol ɪ instead.')

    def test_other_characters_are_named(self):
        self.assertEqual(self.note("/mxs/"), '"x" isn\'t allowed in an answer.')

    def test_missing_slashes(self):
        self.assertEqual(self.note("mɪs"), "Put your answer between slashes, e.g. /.../.")

    def test_no_note_when_readable_or_right_or_empty(self):
        self.assertIsNone(self.note("/mɪs/"))
        self.assertIsNone(self.note("/mees/"))   # readable, just the wrong sound
        self.assertIsNone(self.note(""))
