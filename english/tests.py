"""The question forms' Phonics tab (english/phonics_audio.py). S3 is replaced by a small fake."""
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api.models import Audio
from english.phonics_audio import phonics_prefix


class FakeS3:
    class exceptions:
        class NoSuchKey(Exception):
            pass

    def __init__(self, files):
        self.files, self.types = files, {}

    def get_paginator(self, _name):
        return self

    def paginate(self, Bucket, Prefix):
        return [{"Contents": [{"Key": k} for k in sorted(self.files) if k.startswith(Prefix)]}]

    def get_object(self, Bucket, Key):
        if Key not in self.files:
            raise self.exceptions.NoSuchKey()
        return {"Body": BytesIO(self.files[Key])}

    def put_object(self, Bucket, Key, Body, ContentType):
        self.files[Key], self.types[Key] = Body, ContentType


class PhonicsAudioTests(TestCase):
    URL = "/english/audios/phonics/"

    def setUp(self):
        letters, words = phonics_prefix("letters"), phonics_prefix("words")
        self.b = f"{letters}voiced/b.wav"
        self.s3 = FakeS3({self.b: b"B", f"{letters}viet/b-viet.wav": b"V", f"{words}his.wav": b"H",
                          f"{words}custom_phonemes.json": b"{}", f"{words}": b""})
        for target in ("english.audio._s3", "english.phonics_audio._s3"):
            p = patch(target, return_value=self.s3)
            p.start()
            self.addCleanup(p.stop)
        p = patch("english.audio_views.maybe_delete_unused_audios")
        p.start()
        self.addCleanup(p.stop)
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_user("t", password="x", is_staff=True))

    def test_lists_only_the_audio_of_the_folder(self):
        rows = self.client.get(self.URL, {"folder": "letters"}).json()
        self.assertEqual([(r["name"], r["group"], r["voice"]) for r in rows],
                         [("b-viet", "viet", "letters/viet"), ("b", "voiced", "letters/voiced")])
        self.assertIn("Signature", rows[0]["url"])
        rows = self.client.get(self.URL, {"folder": "words"}).json()
        self.assertEqual([(r["name"], r["group"], r["voice"]) for r in rows], [("his", "", "words")])
        self.assertEqual(self.client.get(self.URL, {"folder": "../library"}).status_code, 400)

    def test_picking_copies_it_into_the_library(self):
        response = self.client.post(self.URL, {"key": self.b}, format="json")
        self.assertEqual(response.status_code, 201)
        audio = Audio.objects.get(pk=response.json()["id"])
        self.assertEqual((audio.text, audio.provider, audio.voice, audio.kept), ("b", "phonics", "letters/voiced", False))
        self.assertRegex(audio.s3_key, r"audios/library/[^/]+\.wav$")
        self.assertEqual((self.s3.files[audio.s3_key], self.s3.types[audio.s3_key]), (b"B", "audio/wav"))
        self.assertEqual(self.client.get(f"/english/audios/{audio.pk}/file/")["Content-Type"], "audio/wav")

    def test_only_phonics_audio_can_be_picked(self):
        words = phonics_prefix("words")
        for key in (None, "", "audios/library/x.mp3", f"{words}custom_phonemes.json", f"{words}gone.wav"):
            self.assertEqual(self.client.post(self.URL, {"key": key}, format="json").status_code, 400)
        self.assertEqual(Audio.objects.count(), 0)

    def test_teachers_only(self):
        self.client.force_authenticate(User.objects.create_user("stu", password="x"))
        self.assertEqual(self.client.get(self.URL, {"folder": "letters"}).status_code, 403)
        self.assertEqual(self.client.post(self.URL, {"key": self.b}, format="json").status_code, 403)

    @override_settings(SHADOWING_S3_ROOT="dev/")
    def test_dev_folder(self):
        self.assertEqual(phonics_prefix("letters"), "dev/audios/phonics/letters/")

    @override_settings(SHADOWING_S3_ROOT="")
    def test_production_folder(self):
        self.assertEqual(phonics_prefix("words"), "audios/phonics/words/")
