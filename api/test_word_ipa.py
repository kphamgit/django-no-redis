"""POST /api/ipa/words/: the words' IPA from VietDictionary (the conversion itself is tested there)."""
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from api import word_ipa
from english.vietdict import VietDictUnavailable


class WordIpaEndpointTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_user("ann", password="x"))

    def post(self, words):
        return self.client.post("/api/ipa/words/", {"words": words}, format="json")

    def test_passes_the_words_on_in_one_request(self):
        answer = [{"word": "I", "pos": None, "ipa": ["aɪ"]}, {"word": "love", "pos": None, "ipa": ["l", "ʌ", "v"]},
                  {"word": "cats.", "pos": None, "ipa": ["k", "æ", "t", "s"]}]
        with patch.object(word_ipa, "lookup", return_value=answer) as lookup:
            response = self.post(["I", "love", "cats."])
        lookup.assert_called_once_with([("I", None), ("love", None), ("cats.", None)], ["ipa"])
        self.assertEqual(response.json(), {
            "ipa": ["aɪ", "lʌv", "kæts"],
            "phonemes": [["aɪ"], ["l", "ʌ", "v"], ["k", "æ", "t", "s"]],
        })

    def test_blank_when_vietdictionary_is_down(self):
        with patch.object(word_ipa, "lookup", side_effect=VietDictUnavailable("down")):
            response = self.post(["I", "love"])
        self.assertEqual(response.json(), {"ipa": ["", ""], "phonemes": [[], []]})

    def test_bad_input(self):
        self.assertEqual(self.client.post("/api/ipa/words/", {"words": "cats"}, format="json").status_code, 400)
