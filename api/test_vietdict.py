"""english/vietdict.py (Django's VietDictionary client) and what each feature does when the service
can't be reached: Shadowing shows no code, a new dictionary entry is saved without one, the
dictionary lookup still answers (without the teacher's pipeline), populate refuses."""
import json
import os
from unittest.mock import MagicMock, patch

import requests
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase

from api import shadowing_views
from api.models import DictEntry, PartOfSpeech
from english import vietdict
from english.serializers import DictEntrySerializer
from english.vietdict import VietDictUnavailable

ENV = {"VIETDICT_URL": "http://vietdict.test/", "VIETDICT_API_KEY": "k"}


def reply(words):
    res = MagicMock()
    res.json.return_value = {"words": words}
    return res


class ClientTests(SimpleTestCase):
    def test_no_url_is_unavailable(self):
        with patch.dict(os.environ, {"VIETDICT_URL": ""}):
            with self.assertRaises(VietDictUnavailable):
                vietdict.lookup([("cat", None)], ["viet"])

    def test_posts_the_words_with_the_key(self):
        with patch.dict(os.environ, ENV), \
                patch.object(vietdict.requests, "post", return_value=reply([{"word": "cat", "pos": "noun", "viet": ["két"]}])) as post:
            self.assertEqual(vietdict.respell_in_vietnamese("cat", "noun"), ["két"])
        self.assertEqual(post.call_args.args[0], "http://vietdict.test/v1/words")
        self.assertEqual(post.call_args.kwargs["json"], {"words": [{"word": "cat", "pos": "noun"}], "include": ["viet"]})
        self.assertEqual(post.call_args.kwargs["headers"], {"X-API-Key": "k"})

    def test_many_words_go_in_batches(self):
        items = [(f"w{i}", None) for i in range(vietdict.BATCH + 5)]
        with patch.dict(os.environ, ENV), patch.object(vietdict.requests, "post", side_effect=lambda url, json, **kw: reply(
                [dict(w, viet=[]) for w in json["words"]])) as post:
            self.assertEqual(len(vietdict.lookup(items, ["viet"])), len(items))
        self.assertEqual(post.call_count, 2)

    def test_errors_and_wrong_answers_are_unavailable(self):
        with patch.dict(os.environ, ENV):
            with patch.object(vietdict.requests, "post", side_effect=requests.ConnectionError("no")), \
                    self.assertRaises(VietDictUnavailable):
                vietdict.lookup([("cat", None)], ["viet"])
            bad = MagicMock()
            bad.raise_for_status.side_effect = requests.HTTPError("401")
            with patch.object(vietdict.requests, "post", return_value=bad), self.assertRaises(VietDictUnavailable):
                vietdict.lookup([("cat", None)], ["viet"])
            with patch.object(vietdict.requests, "post", return_value=reply([])), self.assertRaises(VietDictUnavailable):
                vietdict.lookup([("cat", None)], ["viet"])  # an answer for a different number of words


class ShadowingTests(SimpleTestCase):
    def setUp(self):
        for name, value in (("_word_tags", lambda sentence, matches: ["PRON", "VERB", "NOUN"][:len(matches)]),
                            ("_dictionary_codes", lambda words: {})):
            p = patch.object(shadowing_views, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_generated_codes_come_in_one_request(self):
        answer = [{"word": "i", "pos": None, "viet": ["ai"]}, {"word": "record", "pos": "verb", "viet": ["", "rờ-kố(r)đ"]},
                  {"word": "it", "pos": "noun", "viet": []}]
        with patch("english.vietdict.lookup", return_value=answer) as lookup:
            words = shadowing_views._sentence_viet_words("I record it")
        lookup.assert_called_once_with([("i", None), ("record", "verb"), ("it", "noun")], ["viet"])
        self.assertEqual([w["code"] for w in words], ["ai", "rờ-kố(r)đ", None])

    def test_no_codes_when_vietdictionary_is_down(self):
        with patch("english.vietdict.lookup", side_effect=VietDictUnavailable("down")):
            words = shadowing_views._sentence_viet_words("I record it")
        self.assertEqual([(w["code"], w["from"]) for w in words], [(None, "generated")] * 3)

    def test_result_hyphenation_in_one_request_or_none(self):
        stress = [{"word": "Present", "syllable_count": 2, "expected_stressed_syllable": 1},
                  {"word": "apology", "syllable_count": 4}]
        answer = [{"word": "present", "pos": None, "corrected_hyphenation": "pres-ent / pre-sent"},
                  {"word": "apology", "pos": None, "corrected_hyphenation": "a-pol-o-gy"}]
        with patch("english.vietdict.lookup", return_value=answer) as lookup:
            shadowing_views._hyphenate_words(stress)
        lookup.assert_called_once()
        self.assertEqual([w["hyphenated"] for w in stress], [["pres", "ent"], ["a", "pol", "o", "gy"]])
        with patch("english.vietdict.lookup", side_effect=VietDictUnavailable("down")):
            shadowing_views._hyphenate_words(stress)
        self.assertEqual([w["hyphenated"] for w in stress], [None, None])


class DictionaryTests(TestCase):
    def test_a_new_entry_is_saved_without_codes_when_down(self):
        data = {"head_word": "zebra", "source": "ho-ngoc-duc-stardict",
                "part_of_speeches": [{"name": "noun", "senses": [], "idioms": []}]}
        serializer = DictEntrySerializer(data=data)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        with patch("english.serializers.lookup_one", side_effect=VietDictUnavailable("down")):
            entry = serializer.save()
        self.assertEqual(entry.hyphenated, "")
        pos = PartOfSpeech.objects.get(dict_entry=entry)
        self.assertFalse(pos.viet_pron_code)

    def test_a_new_entry_gets_both_codes(self):
        data = {"head_word": "zebra", "source": "ho-ngoc-duc-stardict",
                "part_of_speeches": [{"name": "noun", "senses": [], "idioms": []}]}
        serializer = DictEntrySerializer(data=data)
        self.assertTrue(serializer.is_valid(), serializer.errors)

        def fake(word, pos, include):
            return {"hyphenation": "ze-bra", "viet": ["zí-brờ"], "viet_standard": ["zí-brờ"]}
        with patch("english.serializers.lookup_one", side_effect=fake):
            entry = serializer.save()
        self.assertEqual(entry.hyphenated, "ze-bra")
        pos = PartOfSpeech.objects.get(dict_entry=entry)
        self.assertEqual((json.loads(pos.viet_pron_code), json.loads(pos.viet_pron_code_standard)), (["zí-brờ"], ["zí-brờ"]))

    def test_the_lookup_still_answers_when_down(self):
        entry = DictEntry.objects.create(head_word="zebra", hyphenated="ze-bra", source="ho-ngoc-duc-stardict")
        PartOfSpeech.objects.create(dict_entry=entry, name="noun")
        with patch("english.views.lookup", side_effect=VietDictUnavailable("down")):
            res = self.client.post("/english/read-dictionary/", {"word": "zebra", "source": "ho-ngoc-duc-stardict"},
                                   content_type="application/json")
        self.assertEqual(res.status_code, 200)
        found = res.json()[0]
        self.assertEqual(found["hyphenated"], "ze-bra")  # the stored one
        self.assertNotIn("pipeline", found["part_of_speeches"][0])

    def test_populate_refuses_when_down(self):
        from rest_framework.test import APIClient
        client = APIClient()
        client.force_authenticate(User.objects.create_user("teacher", password="x", is_staff=True))
        with patch("english.views.lookup_one", side_effect=VietDictUnavailable("down")):
            res = client.post("/english/populate-viet-dictionary/", {"word": "zebra"}, format="json")
        self.assertEqual(res.status_code, 503)
        self.assertFalse(DictEntry.objects.filter(head_word="zebra").exists())
