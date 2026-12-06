"""Unit tests for Django's PhonicsAnalyser proxy endpoints (api.phonics_views)."""

import json
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from api import phonics_views


def _fake_response(status_code=200, json_data=None, content=b"", headers=None):
    res = MagicMock()
    res.status_code = status_code
    res.ok = 200 <= status_code < 300
    res.content = content
    res.headers = headers or {}
    if json_data is not None:
        res.json.return_value = json_data
    else:
        res.json.side_effect = ValueError("not json")
    return res


class PhonicsViewsTests(SimpleTestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        User = get_user_model()
        self.user = User(username="student1", is_active=True)
        with phonics_views._PRONOUNCE_CACHE_LOCK:
            phonics_views._PRONOUNCE_CACHE.clear()

    def _post_attempt(self, data):
        req = self.factory.post("/api/phonics/attempt/", data, format="multipart")
        force_authenticate(req, user=self.user)
        return phonics_views.phonics_attempt(req)

    def _get(self, view_fn, path, params=None):
        req = self.factory.get(path, params or {})
        force_authenticate(req, user=self.user)
        return view_fn(req)

    @patch("api.phonics_views.requests.post")
    def test_attempt_dispatches_all_four_drill_types_with_api_key(self, mock_post):
        cases = [
            ("single", {"target": "cat", "mode": "word"}, "/api/v1/phonics/score", {"target": "cat", "mode": "word"}),
            ("repeat", {"target": "b, b, b", "expected_count": "3"}, "/api/v1/phonics/score-repeat", {"target": "b, b, b", "expected_count": "3"}),
            ("voiceless", {"target": "c"}, "/api/v1/phonics/score-voiceless", {"target": "c"}),
            ("voiceless_repeat", {"target": "c, c, c", "expected_count": "3"}, "/api/v1/phonics/score-voiceless-repeat", {"target": "c, c, c", "expected_count": "3"}),
        ]

        with (
            patch.object(phonics_views, "VOICE_ANALYZER_URL", "https://voice.example.com"),
            patch.object(phonics_views, "VOICE_ANALYZER_API_KEY", "secret-key"),
        ):
            for drill_type, extra, expected_path, expected_form in cases:
                mock_post.reset_mock()
                mock_post.return_value = _fake_response(
                    200, json_data={"overall_score": 94.0, "grade": "Excellent"}
                )
                audio = SimpleUploadedFile("clip.wav", b"RIFFfakewav", content_type="audio/wav")
                resp = self._post_attempt({"audio": audio, "drill_type": drill_type, **extra})

                self.assertEqual(resp.status_code, 200, msg=drill_type)
                body = json.loads(resp.content)
                self.assertEqual(body["overall_score"], 94.0)
                self.assertEqual(body["drill_type"], drill_type)

                args, kwargs = mock_post.call_args
                self.assertEqual(args[0], f"https://voice.example.com{expected_path}")
                self.assertEqual(kwargs["data"], expected_form)
                self.assertEqual(kwargs["headers"], {"X-API-Key": "secret-key"})
                self.assertEqual(kwargs["files"]["audio"][0], "clip.wav")

    def test_attempt_validates_inputs(self):
        audio = SimpleUploadedFile("clip.wav", b"RIFFfakewav", content_type="audio/wav")
        self.assertEqual(self._post_attempt({"audio": audio, "target": "c", "drill_type": "bogus"}).status_code, 400)
        self.assertEqual(self._post_attempt({"audio": audio, "target": ""}).status_code, 400)
        self.assertEqual(self._post_attempt({"target": "c"}).status_code, 400)

        audio2 = SimpleUploadedFile("clip.wav", b"RIFFfakewav", content_type="audio/wav")
        self.assertEqual(
            self._post_attempt({"audio": audio2, "target": "c", "drill_type": "voiceless_repeat", "expected_count": "0"}).status_code,
            400,
        )

    @patch("api.phonics_views.requests.post")
    def test_attempt_maps_upstream_400_and_500(self, mock_post):
        mock_post.return_value = _fake_response(400, json_data={"detail": "Unsupported voiceless target"})
        audio = SimpleUploadedFile("clip.wav", b"RIFFfakewav", content_type="audio/wav")
        resp = self._post_attempt({"audio": audio, "target": "b", "drill_type": "voiceless"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Unsupported voiceless target", resp.content.decode())

        mock_post.return_value = _fake_response(500, json_data={"detail": "Boom"})
        audio2 = SimpleUploadedFile("clip.wav", b"RIFFfakewav", content_type="audio/wav")
        resp2 = self._post_attempt({"audio": audio2, "target": "c", "drill_type": "voiceless"})
        self.assertEqual(resp2.status_code, 502)

    @patch("api.phonics_views.requests.get")
    def test_pronounce_caches_audio_and_supports_refresh(self, mock_get):
        mock_get.return_value = _fake_response(
            200,
            content=b"RIFFvoicedata",
            headers={"Content-Type": "audio/wav", "X-Audio-Source": "voiceless-clip"},
        )
        with (
            patch.object(phonics_views, "VOICE_ANALYZER_URL", "https://voice.example.com"),
            patch.object(phonics_views, "VOICE_ANALYZER_API_KEY", "secret-key"),
        ):
            r1 = self._get(phonics_views.phonics_pronounce, "/api/phonics/pronounce/", {"target": "c", "mode": "voiceless"})
            r2 = self._get(phonics_views.phonics_pronounce, "/api/phonics/pronounce/", {"target": "C", "mode": "voiceless"})
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r1.content, b"RIFFvoicedata")
            self.assertEqual(r1["X-Audio-Source"], "voiceless-clip")
            self.assertEqual(mock_get.call_count, 1)

            # refresh=1 bypasses cache
            r3 = self._get(
                phonics_views.phonics_pronounce,
                "/api/phonics/pronounce/",
                {"target": "c", "mode": "voiceless", "refresh": "1"},
            )
            self.assertEqual(r3.status_code, 200)
            self.assertEqual(mock_get.call_count, 2)

    @patch("api.phonics_views.requests.get")
    def test_phonemes_and_health_proxy(self, mock_get):
        mock_get.return_value = _fake_response(200, json_data={"target": "cat", "mode": "word", "phonemes": []})
        r_ph = self._get(phonics_views.phonics_phonemes, "/api/phonics/phonemes/", {"target": "cat", "mode": "auto"})
        self.assertEqual(r_ph.status_code, 200)

        mock_get.return_value = _fake_response(200, json_data={"status": "ok", "model_loaded": False})
        r_h = self._get(phonics_views.phonics_health, "/api/phonics/health/")
        self.assertEqual(r_h.status_code, 200)
