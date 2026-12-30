"""Live Shadowing: the teacher sees every Vietnamese code of each word (shadowing_viet_options) and
the picked ones reach the students and the results (shadowing_send's viet_codes)."""
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from api import shadowing_views as views
from api.test_phonics_views import _FakeRedis
from english.vietdict import VietDictUnavailable

HND = "ho-ngoc-duc-stardict"
WORDS = [
    {"word": "Record", "pos": "VERB", "code": "v", "from": "dictionary"},
    {"word": "it", "pos": "PRON", "code": "ít", "from": "dictionary"},
    {"word": "city", "pos": "NOUN", "code": "sí-đì", "from": "generated"},
    {"word": "xyzzy", "pos": "NOUN", "code": None, "from": "generated"},
]
ROWS = [["record", HND, "noun", '["n"]', 1, '["n"]', None, None],
        ["record", HND, "verb", '["v"]', 2, '["v"]', "[]", None],
        ["it", HND, "đại từ", '["ít"]', 3, '["ít"]', '["ịt"]', '["ịt"]']]


class VietOptionsTests(SimpleTestCase):
    def setUp(self):
        User = get_user_model()
        self.teacher = User(username="teacher", is_active=True, is_staff=True)
        self.student = User(username="student", is_active=True)
        p = patch.object(views, "_sentence_viet_words", side_effect=lambda s: [dict(w) for w in WORDS])
        p.start()
        self.addCleanup(p.stop)

    def post(self, view, data, user):
        req = APIRequestFactory().post("/x/", data, format="multipart")
        force_authenticate(req, user=user)
        return view(req)

    def options(self):
        res = self.post(views.shadowing_viet_options, {"sentence": "Record it city xyzzy"}, self.teacher)
        self.assertEqual(res.status_code, 200)
        return [[(o["code"], o["kind"], o["pos"]) for o in w["options"]] for w in json.loads(res.content)["words"]]

    def test_every_code_the_usual_one_first(self):
        made = [{"word": "city", "pos": "noun", "viet": ["sí-đì"], "viet_standard": ["sí-tì"]}]
        with patch("english.vietdict.call", return_value=(200, {"rows": ROWS})) as call, \
                patch("english.vietdict.lookup", return_value=made):
            self.assertEqual(self.options(), [
                [("v", "main", "verb"), ("n", "main", "noun")],
                [("ít", "main", "đại từ"), ("ịt", "alternative", "đại từ")],
                [("sí-đì", "main", None), ("sí-tì", "clear_t", None)],
                [],
            ])
        call.assert_called_once_with("POST", "/v1/saved-codes", {"words": ["record", "it"], "all_forms": True})

    def test_only_the_usual_code_when_vietdictionary_is_down(self):
        with patch("english.vietdict.call", side_effect=VietDictUnavailable("down")):
            self.assertEqual([[o[0] for o in w] for w in self.options()], [["v"], ["ít"], ["sí-đì"], []])

    def test_teachers_only(self):
        self.assertEqual(self.post(views.shadowing_viet_options, {"sentence": "it"}, self.student).status_code, 403)

    def test_picked_codes_reach_the_students_and_the_results(self):
        redis = _FakeRedis()
        picks = [{"index": 1, "word": "it", "code": "ịt"}, {"index": 0, "word": "other", "code": "x"},
                 {"index": 99, "word": "it", "code": "x"}, {"index": "1", "word": "it", "code": "x"}, "x"]
        with patch.object(views.settings, "R_CONN", redis, create=True):
            res = self.post(views.shadowing_send, {
                "sentence": "Record it city xyzzy", "no_assessment": "true", "viet_words": "it",
                "viet_codes": json.dumps(picks)}, self.teacher)
        self.assertEqual(res.status_code, 200)
        content = redis.published[-1][1]["content"]
        self.assertEqual([(w["code"], w["from"]) for w in content["sentence_viet_words"]],
                         [("v", "dictionary"), ("ịt", "teacher"), ("sí-đì", "generated"), (None, "generated")])
        self.assertEqual(content["sentence_viet"]["it"], "ịt")
        text, sources = views._stress_viet_codes("Record it city xyzzy", "it", views._chosen_viet_codes(picks))
        self.assertEqual((json.loads(text), sources), ({"it": "ịt"}, {"it": "teacher"}))

    def test_missing_or_broken_picks_change_nothing(self):
        for value in (None, "", "{", "{}", [], 5):
            self.assertEqual(views._chosen_viet_codes(value), [])
