"""English words -> IPA from the CMU dictionary (api.word_ipa)."""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from api.word_ipa import arpabet_to_ipa, arpabet_to_phonemes, word_ipa, word_phonemes


class WordIpaTests(TestCase):
    def test_one_syllable_has_no_stress_mark(self):
        self.assertEqual(word_ipa("cats."), "kæts")

    def test_stress_goes_before_the_syllables_onset(self):
        self.assertEqual(arpabet_to_ipa(["P", "R", "AA1", "B", "L", "AH0", "M"]), "ˈpɹɑbləm")
        self.assertEqual(word_ipa("understand"), "ˌʌndɚˈstænd")
        self.assertEqual(word_ipa("computer"), "kəmˈpjutɚ")

    def test_sounds_one_by_one(self):
        # t + ʃ across syllables stays two sounds; the stress mark goes with the syllable's first
        self.assertEqual(arpabet_to_phonemes(["K", "AO1", "R", "T", "SH", "IH2", "P"]),
                         ["ˈk", "ɔ", "ɹ", "t", "ˌʃ", "ɪ", "p"])
        self.assertEqual(word_phonemes("cats"), ["k", "æ", "t", "s"])

    def test_curly_apostrophe_and_capitals(self):
        self.assertEqual(word_ipa("Don’t"), word_ipa("don't"))
        self.assertTrue(word_ipa("Don’t"))

    def test_unknown_word_is_blank(self):
        self.assertEqual(word_ipa("xyzzyq"), "")

    def test_endpoint(self):
        client = APIClient()
        client.force_authenticate(User.objects.create_user("ann", password="x"))
        response = client.post("/api/ipa/words/", {"words": ["I", "love", "cats."]}, format="json")
        self.assertEqual(response.json(), {
            "ipa": ["aɪ", "lʌv", "kæts"],
            "phonemes": [["aɪ"], ["l", "ʌ", "v"], ["k", "æ", "t", "s"]],
        })
        self.assertEqual(client.post("/api/ipa/words/", {"words": "cats"}, format="json").status_code, 400)
