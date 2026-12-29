"""IPA Cloze questions (format 16, api/ipa_cloze.py): shorthand from the teacher app's phoneme list,
the answer key made in plain IPA on save, grading. The list is the one migration 0076 starts with."""

import importlib

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from api import ipa_cloze
from api.ipa_cloze import ShorthandError, answer_key, answer_to_ipa, check_ipa_cloze, content_problem, to_ipa
from api.models import Category, Level, PhonemeForm, Question, Quiz, Unit
from api.utils import check_answer


class ShorthandTests(TestCase):
    def test_shorthand_to_ipa(self):
        self.assertEqual(to_ipa("pees"), "piːs")
        self.assertEqual(to_ipa("sheep"), "ʃiːp")  # sh, not s + h
        self.assertEqual(to_ipa("sɪng"), "sɪŋ")    # ng, not n + g
        self.assertEqual(to_ipa("'hapee"), "ˈhæpiː")
        self.assertEqual(to_ipa("gat"), "ɡæt")
        self.assertEqual(to_ipa("jhoy"), "dʒɔɪ")
        self.assertEqual(to_ipa("THɪs"), "ðɪs")    # a capital form as written
        self.assertEqual(to_ipa("Pees"), "piːs")   # lower-case forms and letters in any case
        self.assertEqual(to_ipa("rehd"), "ɹɛd")    # r is ɹ
        self.assertEqual(answer_to_ipa(" /p ees/ "), "/piːs/")

    def test_every_sounds_symbol_is_typed_as_is(self):
        self.assertEqual(to_ipa("sɪt"), "sɪt")
        self.assertEqual(to_ipa("piːs"), "piːs")
        self.assertEqual(to_ipa("ʃɪp"), "ʃɪp")

    def test_buttons_are_sounds_not_typed_as_one_letter(self):
        buttons = ipa_cloze.symbol_buttons()
        self.assertIn({"ipa": "ɪ", "text": "ɪ"}, buttons)
        self.assertIn({"ipa": "ʃ", "text": "sh"}, buttons)
        self.assertIn({"ipa": "iː", "text": "ee"}, buttons)
        texts = [b["text"] for b in buttons]
        for letter in ("a", "o", "p", "r", "y"):  # a = æ, o = ɑː, r = ɹ, y = j: typed with one key
            self.assertNotIn(letter, texts)

    def test_only_the_list_and_consonant_letters(self):
        for bad in ("pes", "cat", "pees2", "pxs"):
            with self.assertRaises(ShorthandError, msg=bad):
                to_ipa(bad)
        for bad in ("pees", "/pees", "//"):
            with self.assertRaises(ShorthandError, msg=bad):
                answer_to_ipa(bad)

    def test_a_renamed_form_follows_the_list(self):
        PhonemeForm.objects.filter(ipa="iː").update(label="iy", shorthands=[])
        self.assertEqual(to_ipa("piys"), "piːs")
        with self.assertRaises(ShorthandError):
            to_ipa("pees")
        self.assertEqual(ipa_cloze.display_form("/piːs/"), "/piys/")


class IpaClozeGradingTests(TestCase):
    def grade(self, answers, key):
        return [(r["score"], r["error_flag"]) for r in check_ipa_cloze(answers, key)["cloze_question_results"]]

    def test_answers_are_compared_with_the_ipa_key(self):
        result = check_answer(16, "/pees/|/sheep/", "/piːs/|/ʃiːp/")
        self.assertEqual((result["score"], result["error_flag"]), (10, False))
        self.assertEqual(self.grade("/p ee s/", "/piːs/"), [(5, False)])  # spaces don't matter
        self.assertEqual(self.grade("/piːs/", "/piːs/"), [(5, False)])   # the IPA itself
        self.assertEqual(self.grade("/pɪs/", "/piːs/"), [(0, True)])     # ɪ isn't iː

    def test_slashes_are_required_and_bad_shorthand_is_wrong(self):
        self.assertEqual(self.grade("pees|/sheep/", "/piːs/|/ʃiːp/"), [(0, True), (5, False)])
        self.assertEqual(self.grade("/pxs/", "/piːs/"), [(0, True)])

    def test_stress_marks_must_match_the_key(self):
        self.assertEqual(self.grade("/'hapee/", "/ˈhæpiː/"), [(5, False)])  # ' is ˈ
        self.assertEqual(self.grade("/hapee/", "/ˈhæpiː/"), [(0, True)])
        self.assertEqual(self.grade("/'kat/", "/kæt/"), [(0, True)])

    def test_alternatives_and_empty_blanks(self):
        self.assertEqual(self.grade("/pɪs/", "/piːs/*/pɪs/"), [(5, False)])
        result = check_ipa_cloze("/pees/", "/piːs/|/ʃiːp/")  # the second blank left empty
        self.assertEqual([r["user_answer"] for r in result["cloze_question_results"]], ["/pees/", ""])
        self.assertEqual(result["score"], 5)

    def test_the_right_answers_shown_in_todays_forms(self):
        results = check_ipa_cloze("/pɪs/", "/piːs/*/piːz/")["cloze_question_results"]
        self.assertEqual(results[0]["answer_key"], "/pees/")
        self.assertEqual(results[0]["answers"], ["/pees/", "/peez/"])
        self.assertEqual(ipa_cloze.display_form("/ˈmɪs/"), "/ˈmɪs/")  # no label: the symbol

    def test_a_blank_with_its_word(self):
        content = "I [miss | /mɪs/] my family; a [ piece|/pees/*/pɪs/ ] of cake."
        self.assertIsNone(content_problem(content))
        self.assertEqual(answer_key(content), "/mɪs/|/piːs/*/pɪs/")
        self.assertEqual(ipa_cloze.blank_words(content), ["miss", "piece"])
        self.assertIn('"|"', content_problem("A [/pees/] of cake."))  # no word
        self.assertEqual(check_ipa_cloze("/mɪs/|/pɪs/", answer_key(content))["score"], 10)

    def test_answer_key_and_content_problems(self):
        self.assertEqual(answer_key("A [w | /pees/] of cake; a [ w | /sheep/ ]."), "/piːs/|/ʃiːp/")
        self.assertIsNone(content_problem("A [w | /pees/*/pɪs/] of cake."))
        self.assertIn("square brackets", content_problem("A /pees/ of cake."))
        self.assertIn("empty", content_problem("A [w | ] of cake."))
        self.assertIn("empty", content_problem("A [w | /pees/*] of cake."))
        self.assertIn('one "|"', content_problem("A [piece | /pees/ | /pɪs/] of cake."))
        self.assertIn("English word", content_problem("A [ | /pees/] of cake."))
        self.assertIn("square brackets", content_problem("A piece of cake."))
        self.assertIn("start and end with /", content_problem("A [piece | pees] of cake."))
        self.assertIn('"x" isn\'t in the shorthand list', content_problem("A [w | /pxs/] of cake."))


class IpaClozeSaveTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_user("t", password="x", is_staff=True))
        category = Category.objects.create(
            name="c", category_number=1, level=Level.objects.create(name="l", level_number=1))
        unit = Unit.objects.create(name="u", unit_number=1, category=category)
        self.quiz = Quiz.objects.create(name="q", quiz_number=1, unit=unit)

    def create(self, content, answer_key="typed by hand", **extra):
        return self.client.post("/english/questions/", {
            "quiz_id": self.quiz.id, "question_number": 1, "format": 16, "content": content,
            "answer_key": answer_key, "instructions": "", "timeout": 30000, **extra}, format="json")

    def test_the_answer_key_is_made_from_the_content_in_ipa(self):
        res = self.create("A [w | /pees/] of cake, a [w | /sheep/].")
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(Question.objects.get().answer_key, "/piːs/|/ʃiːp/")

    def test_a_saved_key_outlives_a_renamed_form(self):
        self.create("A [w | /pees/] of cake.")
        PhonemeForm.objects.filter(ipa="iː").update(label="iy", shorthands=[])
        key = Question.objects.get().answer_key
        self.assertEqual(check_ipa_cloze("/piys/", key)["score"], 5)

    def test_editing_the_content_remakes_the_key(self):
        question_id = self.create("A [w | /pees/] of cake.").json()["id"]
        res = self.client.patch(f"/english/questions/{question_id}/", {"content": "A [w | /sheep/]."}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(Question.objects.get().answer_key, "/ʃiːp/")

    def test_a_hand_typed_key_is_replaced(self):
        question_id = self.create("A [w | /pees/] of cake.").json()["id"]
        res = self.client.patch(f"/english/questions/{question_id}/", {"answer_key": "/wrong/"}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(Question.objects.get().answer_key, "/piːs/")

    def test_bad_content_is_refused(self):
        for content, why in (("A /pees/ of cake.", "square brackets"), ("A [w | /pxs/] of cake.", "shorthand list")):
            res = self.create(content)
            self.assertEqual(res.status_code, 400)
            self.assertIn(why, res.content.decode())
        self.assertFalse(Question.objects.exists())

    def test_the_chosen_student_buttons_are_kept_by_sound(self):
        res = self.create("A [w | /sɪt/].", scoring_options={"ipa_buttons": ["ʃ", "ɪ", "ʃ", "sh", "ɹ", 3]})
        self.assertEqual(res.status_code, 201, res.content)
        # "sh" is a text, not a sound; ɹ is typed as the letter r
        self.assertEqual(Question.objects.get().scoring_options, {"ipa_buttons": ["ʃ", "ɪ"]})

    def test_preview_for_the_teacher_form(self):
        res = self.client.get("/api/ipa_cloze/preview/", {"content": "A [w | /pees/*/pɪs/] of cake."})
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertIsNone(body["problem"])
        self.assertEqual(body["answer_key"], "/piːs/*/pɪs/")
        self.assertEqual(body["blanks"], [{"word": "w", "shorthand": "/pees/*/pɪs/", "ipa": ["/piːs/", "/pɪs/"]}])
        self.assertEqual(body["aliases"]["ee"], "iː")
        self.assertNotIn("ɪ", body["aliases"])  # the forms, not the symbols typed as is
        self.assertIn({"ipa": "ʃ", "text": "sh"}, body["buttons"])
        symbols = self.client.get("/api/ipa_cloze/symbols/").json()
        self.assertEqual(symbols["buttons"], body["buttons"])
        bad = self.client.get("/api/ipa_cloze/preview/", {"content": "A [w | /pxs/]."}).json()
        self.assertIn("shorthand list", bad["problem"])


class IpaClozeNoteTests(TestCase):
    """Why a wrong answer couldn't be read, shown to the student (check_ipa_cloze's "note")."""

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


class OldQuestionsMigrationTests(TestCase):
    """Migration 0077: saved questions' shorthand keys and button texts, read with the old list."""

    def test_old_keys_and_buttons_become_ipa(self):
        migration = importlib.import_module("api.migrations.0077_ipa_cloze_keys_in_ipa")
        self.assertEqual(migration.old_to_ipa("/hɪz/"), "/hɪz/")
        self.assertEqual(migration.old_to_ipa("/'red/"), None)  # e wasn't in the old list
        self.assertEqual(migration.old_to_ipa("/'reed/"), "/ˈɹiːd/")
        self.assertEqual(migration.old_to_ipa("/kat/"), "/kæt/")
        self.assertIsNone(migration.old_to_ipa("kat"))
