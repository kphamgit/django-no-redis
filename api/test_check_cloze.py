"""Cloze (format 1) and Button Cloze Select (format 2) grading, api/utils.check_cloze: "/"-joined answers
against the "/"-joined key, blank by blank; "*" separates other right answers."""

from django.test import SimpleTestCase

from api.utils import check_answer


class CheckClozeTests(SimpleTestCase):
    def test_digits_hyphens_and_alternatives(self):
        for fmt in (1, 2):
            result = check_answer(fmt, "3/well-known/that", "3/well-known/who*that")
            self.assertFalse(result["error_flag"])
            self.assertEqual(result["score"], 15)

    def test_wrong_blank(self):
        result = check_answer(1, "is/go", "is/goes")
        self.assertTrue(result["error_flag"])
        self.assertEqual(result["score"], 5)
        self.assertEqual([r["error_flag"] for r in result["cloze_question_results"]], [False, True])

    def test_key_shorter_than_the_blanks_is_wrong_not_a_crash(self):
        # "She is [well-known] and [rich]." with the older Get Answer Key: the key was just "rich".
        for fmt in (1, 2):
            result = check_answer(fmt, "well-known/rich", "rich")
            self.assertTrue(result["error_flag"])
            self.assertEqual(result["score"], 0)
            self.assertEqual(result["cloze_question_results"], [
                {"user_answer": "well-known", "answer_key": "rich", "error_flag": True, "score": 0},
                {"user_answer": "rich", "answer_key": "", "error_flag": True, "score": 0},
            ])

    def test_key_longer_than_the_blanks_is_wrong(self):
        result = check_answer(2, "is", "is/goes")
        self.assertTrue(result["error_flag"])
        self.assertEqual(result["score"], 0)
        self.assertEqual(len(result["cloze_question_results"]), 1)
