"""english/vietdict.py (Django's VietDictionary client), the dictionary requests Django passes on
to it (stage 2), and what each feature does when the service can't be reached: Shadowing shows
no code, the dictionary's requests answer 503, sentence audio says so."""
import json
import os
from unittest.mock import MagicMock, patch

import requests
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase

from api import shadowing_views
from english import vietdict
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


def answer(status, body):
    res = MagicMock(status_code=status)
    res.json.return_value = body
    return res


class Service:
    """Stands in for VietDictionary's dictionary endpoints: records each call, answers from a
    {(method, path): (status, body)} table."""

    def __init__(self, table):
        self.table, self.calls = table, []

    def __call__(self, method, url, json=None, params=None, headers=None, timeout=None):
        path = url.replace("http://vietdict.test", "")
        self.calls.append((method, path, json, params, timeout))
        return answer(*self.table[(method, path)])


class CallTests(SimpleTestCase):
    def test_answers_errors_included_and_unavailable_cases(self):
        with patch.dict(os.environ, ENV):
            with patch.object(vietdict.requests, "request", return_value=answer(404, {"error": "x"})) as request:
                self.assertEqual(vietdict.call("GET", "/v1/entries", query={"word": "a"}), (404, {"error": "x"}))
            self.assertEqual(request.call_args.kwargs["headers"], {"X-API-Key": "k"})
            self.assertEqual(request.call_args.kwargs["params"], {"word": "a"})
            for bad in (answer(401, {"detail": "no"}), MagicMock(status_code=503, json=MagicMock(side_effect=ValueError))):
                with patch.object(vietdict.requests, "request", return_value=bad), self.assertRaises(VietDictUnavailable):
                    vietdict.call("GET", "/v1/entries")
            with patch.object(vietdict.requests, "request", side_effect=requests.Timeout("slow")), \
                    self.assertRaises(VietDictUnavailable):
                vietdict.call("GET", "/v1/entries")


ENTRY = [{"head_word": "record", "source": "ho-ngoc-duc-stardict",
          "part_of_speeches": [{"id": 1, "name": "noun", "senses": [{"id": 11}, {"id": 12}]}]}]


class DictionaryTests(TestCase):
    """Django checks the user and passes the request on; cards stay here."""

    def setUp(self):
        p = patch.dict(os.environ, ENV)
        p.start()
        self.addCleanup(p.stop)
        from rest_framework.test import APIClient
        self.teacher = APIClient()
        self.teacher.force_authenticate(User.objects.create_user("teacher", password="x", is_staff=True))
        self.student = APIClient()
        self.student.force_authenticate(User.objects.create_user("student", password="x"))

    def serve(self, table):
        service = Service(table)
        p = patch.object(vietdict.requests, "request", side_effect=service)
        p.start()
        self.addCleanup(p.stop)
        return service

    def test_lookup_adds_the_cards(self):
        from api.models import Card, CardReview
        card = Card.objects.create(text="record", sense_id=12)
        CardReview.objects.create(user=User.objects.get(username="student"), card=card)
        service = self.serve({("GET", "/v1/entries"): (200, json.loads(json.dumps(ENTRY)))})
        res = self.client.post("/english/read-dictionary/", {"word": "record", "source": "ho-ngoc-duc-stardict",
                                                             "user_name": "student"}, content_type="application/json")
        senses = res.json()[0]["part_of_speeches"][0]["senses"]
        self.assertEqual(senses, [{"id": 11, "card_id": None, "in_review": False},
                                  {"id": 12, "card_id": card.id, "in_review": True}])
        self.assertEqual(service.calls[0][3], {"word": "record", "source": "ho-ngoc-duc-stardict"})

    def test_lookup_passes_errors_on_and_needs_a_source(self):
        self.serve({("GET", "/v1/entries"): (404, {"error": "No dictionary entry found"})})
        res = self.client.post("/english/read-dictionary/", {"word": "x", "source": "longman"}, content_type="application/json")
        self.assertEqual((res.status_code, res.json()), (404, {"error": "No dictionary entry found"}))
        res = self.client.post("/english/read-dictionary/", {"word": "x"}, content_type="application/json")
        self.assertEqual(res.status_code, 400)

    def test_unavailable_is_503(self):
        with patch.object(vietdict.requests, "request", side_effect=requests.ConnectionError("down")):
            for res in (self.client.post("/english/read-dictionary/", {"word": "x", "source": "longman"},
                                         content_type="application/json"),
                        self.teacher.post("/english/populate-viet-dictionary/", {"word": "zebra"}, format="json"),
                        self.teacher.patch("/english/examples/5/", {"sentence": "x"}, format="json"),
                        self.client.get("/english/viet-dictionary/words/")):
                self.assertEqual((res.status_code, res.json()["error"]), (503, vietdict.UNAVAILABLE))

    def test_adding_needs_permission_then_passes_on(self):
        service = self.serve({("POST", "/v1/entries/stardict"): (409, {"error": "exists", "word": "zebra"}),
                              ("POST", "/v1/entries/longman"): (200, {"status": "OK"})})
        res = self.student.post("/english/populate-viet-dictionary/", {"word": "zebra"}, format="json")
        self.assertEqual(res.status_code, 403)
        self.assertEqual(service.calls, [])
        res = self.teacher.post("/english/populate-viet-dictionary/", {"word": "zebra"}, format="json")
        self.assertEqual((res.status_code, res.json()), (409, {"error": "exists", "word": "zebra"}))
        res = self.teacher.post("/english/populate-longman-dictionary/", {"word": "giraffe"}, format="json")
        self.assertEqual(res.json(), {"status": "OK"})
        self.assertEqual([(c[0], c[1], c[2]) for c in service.calls],
                         [("POST", "/v1/entries/stardict", {"word": "zebra"}), ("POST", "/v1/entries/longman", {"word": "giraffe"})])
        self.assertEqual(self.client.post("/english/delete-dictionary-entry/", {"word": "x"}).status_code, 401)

    def test_edits_pass_on(self):
        service = self.serve({("PATCH", "/v1/senses/3"): (200, {"id": 3, "definition": "d"}),
                              ("PATCH", "/v1/parts-of-speech/4"): (200, {"id": 4}),
                              ("POST", "/v1/examples"): (201, {"id": 9, "sentence": "s"})})
        self.assertEqual(self.teacher.patch("/english/update-dictionary-sense/3/", {"definition": "d"}, format="json").json(),
                         {"id": 3, "definition": "d"})
        self.teacher.patch("/english/update-part-of-speech/4/", {"viet_pron_code": ["a"]}, format="json")
        res = self.teacher.post("/english/examples/", {"sense_id": 3, "sentence": "s"}, format="json")
        self.assertEqual(res.status_code, 201)
        self.assertEqual([c[2] for c in service.calls],
                         [{"definition": "d"}, {"viet_pron_code": ["a"]}, {"sense_id": 3, "sentence": "s"}])

    def test_ipa_codes_for_teachers(self):
        service = self.serve({("POST", "/v1/ipa-codes"): (400, {"error": "bad"})})
        body = {"word": "it", "pos": "pronoun", "ipa": "ɪt"}
        res = self.teacher.post("/english/ipa-codes/", body, format="json")
        self.assertEqual((res.status_code, res.json()), (400, {"error": "bad"}))
        self.assertEqual([c[2] for c in service.calls], [body])
        self.assertEqual(self.student.post("/english/ipa-codes/", body, format="json").status_code, 403)

    def test_longman_ipa_for_teachers(self):
        service = self.serve({("POST", "/v1/longman-ipa"): (404, {"error": "none"})})
        res = self.teacher.post("/english/longman-ipa/", {"word": "it"}, format="json")
        self.assertEqual((res.status_code, res.json()), (404, {"error": "none"}))
        self.assertEqual([c[2] for c in service.calls], [{"word": "it"}])
        self.assertEqual(self.student.post("/english/longman-ipa/", {"word": "it"}, format="json").status_code, 403)

    def test_sound_spellings_for_teachers(self):
        service = self.serve({("GET", "/v1/sound-spellings"): (200, {"vowels": []}),
                              ("PUT", "/v1/sound-spellings"): (400, {"error": "bad"}),
                              ("POST", "/v1/sound-spellings/preview"): (200, {"changed": 1})})
        url, body = "/english/sound-spellings/", {"changes": {"AE1": ["á"]}}
        self.assertEqual(self.teacher.get(url).json(), {"vowels": []})
        self.assertEqual(self.teacher.put(url, body, format="json").status_code, 400)
        self.assertEqual(self.teacher.post(url + "preview/", body, format="json").json(), {"changed": 1})
        self.assertEqual([c[2] for c in service.calls], [None, body, body])
        self.assertEqual([self.student.get(url).status_code, self.student.put(url, body, format="json").status_code,
                          self.student.post(url + "preview/", body, format="json").status_code], [403] * 3)
        self.assertEqual(len(service.calls), 3)

    def test_a_card_from_a_sense(self):
        from api.models import Card
        service = self.serve({("GET", "/v1/senses/12/card"): (200, {"sense_id": 12, "head_word": "record",
                                                                     "definition": "hồ sơ", "part_of_speech": "noun"}),
                              ("GET", "/v1/senses/99/card"): (404, {"error": "Sense not found."})})
        res = self.student.post("/api/cards/from-sense/12/add-to-review/")
        card = Card.objects.get(sense_id=12)
        self.assertEqual((card.text, card.definition, card.part_of_speech, res.json()["created"]),
                         ("record", "hồ sơ", "noun", True))
        self.student.post("/api/cards/from-sense/12/add-to-review/")  # the card exists: no request
        self.assertEqual(len(service.calls), 1)
        self.assertEqual(self.student.post("/api/cards/from-sense/99/add-to-review/").status_code, 404)

    def test_saved_codes_vietnamese_dictionary_first(self):
        self.serve({("POST", "/v1/saved-codes"): (200, {"rows": [
            ["Record", "longman", "Verb", '["l"]', 1], ["record", "ho-ngoc-duc-stardict", "verb", '["v"]', 7],
            ["record", "ho-ngoc-duc-stardict", "noun", '["", "n"]', 5]]})})
        self.assertEqual(shadowing_views._dictionary_codes(["record"]),
                         {"record": [("noun", "n"), ("verb", "v"), ("verb", "l")]})

    def test_audio_records(self):
        from english import sentence_audio, word_audio
        self.serve({("POST", "/v1/audio-blobs"): (200, {"blobs": {"record": ["record_1"], "ice cream": []}}),
                    ("POST", "/v1/entries/audio-voice"): (200, {"audio_voices": ["matilda"]})})
        self.assertEqual(sentence_audio._blob_candidates(["Record", "ice cream"]),
                         {"record": ["record_1", "record"], "ice cream": ["ice_cream"]})
        self.assertEqual(word_audio.mark_voice("record", "matilda"), ["matilda"])
        with patch.object(vietdict.requests, "request", side_effect=requests.ConnectionError("down")):
            self.assertIsNone(word_audio.mark_voice("record", "matilda"))
            with self.assertRaises(sentence_audio.SentenceAudioError):
                sentence_audio._blob_candidates(["record"])
