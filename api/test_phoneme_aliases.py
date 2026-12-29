"""The one phoneme alias list (api.phoneme_aliases): read by anyone, edited by teachers."""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from api.models import PhonemeForm

URL = "/api/phoneme_aliases/"


class PhonemeAliasesTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.teacher = User.objects.create_user("teacher", password="x", is_staff=True)
        self.student = User.objects.create_user("ann", password="x")

    def as_user(self, user):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(user)}")

    def put(self, *sounds):
        return self.client.put(URL, {"sounds": list(sounds)}, format="json")

    def test_seeded_and_readable_without_logging_in(self):
        data = self.client.get(URL).json()
        self.assertEqual(len(data["sounds"]), 44)
        self.assertEqual(data["display"]["ʃ"], "sh")
        self.assertEqual(data["display"]["ð"], "TH")
        self.assertEqual(data["display"]["dʒ"], "jh")
        # the label and the extra shorthands are all typed forms
        self.assertEqual((data["aliases"]["ay"], data["aliases"]["ei"]), ("eɪ", "eɪ"))
        self.assertEqual((data["aliases"]["ôu"], data["aliases"]["âu"], data["aliases"]["oh"]), ("oʊ",) * 3)
        self.assertNotIn("ɪ", data["display"])  # no label: shown as its IPA symbol

    def test_teachers_only(self):
        self.assertEqual(self.put({"ipa": "ə", "label": "uh"}).status_code, 403)
        self.as_user(self.student)
        self.assertEqual(self.put({"ipa": "ə", "label": "uh"}).status_code, 403)

    def test_rename(self):
        self.as_user(self.teacher)
        response = self.put({"ipa": "ə", "label": "uh", "shorthands": ["ờ", "ầ"], "example": "about"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["display"]["ə"], "uh")
        self.assertEqual(data["aliases"]["ờ"], "ə")
        self.assertEqual(PhonemeForm.objects.get(ipa="ʌ").label, "â")  # the others are kept

    def test_a_form_belongs_to_one_sound(self):
        self.as_user(self.teacher)
        response = self.put({"ipa": "ə", "label": "â"})  # ʌ is â
        self.assertEqual(response.status_code, 400)
        self.assertIn("“â” is used for both", response.json()["problems"][0])
        self.assertEqual(PhonemeForm.objects.get(ipa="ə").label, "ờ")

    def test_lower_case_forms_match_any_case_capitals_as_written(self):
        self.as_user(self.teacher)
        self.assertEqual(self.put({"ipa": "ʒ", "label": "SH"}).status_code, 200)  # sh is ʃ; SH as written
        self.assertEqual(self.put({"ipa": "ʒ", "label": "Sh", "shorthands": ["ShH"]}).status_code, 200)

    def test_a_form_cant_be_another_sounds_ipa(self):
        self.as_user(self.teacher)
        problems = self.put({"ipa": "dʒ", "label": "j"}).json()["problems"]
        self.assertIn("already means /j/", problems[0])
        self.assertEqual(self.put({"ipa": "ɹ", "label": "r"}).status_code, 200)  # r already means ɹ

    def test_no_separators(self):
        self.as_user(self.teacher)
        self.assertEqual(self.put({"ipa": "ə", "label": "u-h"}).status_code, 400)
        self.assertEqual(self.put({"ipa": "xx", "label": "q"}).status_code, 400)
