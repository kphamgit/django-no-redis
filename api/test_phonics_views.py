"""Unit tests for Django's PhonicsAnalyser proxy endpoints (api.phonics_views)."""

import json
import unicodedata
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
            ("single", {"target": "p", "mode": "letter", "guard_against": "b"}, "/api/v1/phonics/score", {"target": "p", "mode": "letter", "guard_against": "b"}),
            ("repeat", {"target": "p, p, p", "expected_count": "3", "guard_against": "b"}, "/api/v1/phonics/score-repeat", {"target": "p, p, p", "expected_count": "3", "guard_against": "b"}),
            ("word_drill", {"target": "ease, ease, easy", "expected_count": "3"}, "/api/v1/phonics/score-word-drill", {"target": "ease, ease, easy", "expected_count": "3"}),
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
    def test_pronounce_revalidates_etag_and_picks_up_updated_clip(self, mock_get):
        mock_get.side_effect = [
            _fake_response(
                200,
                content=b"RIFFoldclip",
                headers={"Content-Type": "audio/wav", "X-Audio-Source": "custom-clip", "ETag": '"etag-v1"'},
            ),
            _fake_response(
                304,
                content=b"",
                headers={"X-Audio-Source": "custom-clip", "ETag": '"etag-v1"'},
            ),
            _fake_response(
                200,
                content=b"RIFFnewclip",
                headers={"Content-Type": "audio/wav", "X-Audio-Source": "custom-clip", "ETag": '"etag-v2"'},
            ),
        ]
        with (
            patch.object(phonics_views, "VOICE_ANALYZER_URL", "https://voice.example.com"),
            patch.object(phonics_views, "VOICE_ANALYZER_API_KEY", "secret-key"),
        ):
            r1 = self._get(phonics_views.phonics_pronounce, "/api/phonics/pronounce/", {"target": "b", "mode": "letter"})
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r1.content, b"RIFFoldclip")
            self.assertEqual(r1["X-Audio-Source"], "custom-clip")
            self.assertEqual(r1["Cache-Control"], "no-store")

            # Unchanged clip: sends If-None-Match, gets 304, serves cached bytes
            r2 = self._get(phonics_views.phonics_pronounce, "/api/phonics/pronounce/", {"target": "B", "mode": "letter"})
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r2.content, b"RIFFoldclip")
            self.assertEqual(mock_get.call_args_list[1].kwargs["headers"]["If-None-Match"], '"etag-v1"')

            # Replaced clip: sends If-None-Match, gets 200 with new ETag and new bytes immediately
            r3 = self._get(phonics_views.phonics_pronounce, "/api/phonics/pronounce/", {"target": "b", "mode": "letter"})
            self.assertEqual(r3.status_code, 200)
            self.assertEqual(r3.content, b"RIFFnewclip")
            self.assertEqual(r3["ETag"], '"etag-v2"')

    @patch("api.phonics_views.requests.get")
    def test_phonemes_and_health_proxy(self, mock_get):
        mock_get.return_value = _fake_response(200, json_data={"target": "cat", "mode": "word", "phonemes": []})
        r_ph = self._get(phonics_views.phonics_phonemes, "/api/phonics/phonemes/", {"target": "cat", "mode": "auto"})
        self.assertEqual(r_ph.status_code, 200)

        mock_get.return_value = _fake_response(200, json_data={"status": "ok", "model_loaded": False})
        r_h = self._get(phonics_views.phonics_health, "/api/phonics/health/")
        self.assertEqual(r_h.status_code, 200)

    @patch("api.phonics_views.requests.get")
    def test_videos_proxy_is_teacher_only_and_forwards_api_key(self, mock_get):
        User = get_user_model()
        teacher = User(username="teacher1", is_active=True, is_staff=True)

        # Student is rejected without calling upstream
        r_student = self._get(phonics_views.phonics_videos, "/api/phonics/videos/")
        self.assertEqual(r_student.status_code, 403)
        mock_get.assert_not_called()

        mock_get.return_value = _fake_response(
            200,
            json_data={"voiced": {"z": "https://youtu.be/dQw4w9WgXcQ"}, "voiceless": {"s": "https://youtu.be/abcdefghijk"}},
        )
        with (
            patch.object(phonics_views, "VOICE_ANALYZER_URL", "https://voice.example.com"),
            patch.object(phonics_views, "VOICE_ANALYZER_API_KEY", "secret-key"),
        ):
            req = self.factory.get("/api/phonics/videos/")
            force_authenticate(req, user=teacher)
            r_teacher = phonics_views.phonics_videos(req)

        self.assertEqual(r_teacher.status_code, 200)
        self.assertEqual(r_teacher["Cache-Control"], "no-store")
        self.assertEqual(
            json.loads(r_teacher.content),
            {"voiced": {"z": "https://youtu.be/dQw4w9WgXcQ"}, "voiceless": {"s": "https://youtu.be/abcdefghijk"}},
        )
        args, kwargs = mock_get.call_args
        self.assertEqual(args[0], "https://voice.example.com/api/v1/phonics/videos")
        self.assertEqual(kwargs["headers"], {"X-API-Key": "secret-key"})


class PhonicsSendTests(SimpleTestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        User = get_user_model()
        self.teacher = User(username="teacher", is_active=True, is_staff=True)
        self.student = User(username="student1", is_active=True)

    def _post(self, data, user):
        req = self.factory.post("/api/phonics/send/", data, format="multipart")
        force_authenticate(req, user=user)
        return phonics_views.phonics_send(req)

    def test_teacher_send_publishes_prompt(self):
        r_conn = MagicMock()
        with patch.object(phonics_views.settings, "R_CONN", r_conn, create=True):
            res = self._post({"letters": "B, sh,  th", "voice": "voiced_english"}, self.teacher)
        self.assertEqual(res.status_code, 200)
        body = json.loads(res.content)
        self.assertEqual(body["letters"], ["b", "sh", "th"])
        # sh and th are voiceless as typed (a voiced th is typed "TH").
        self.assertEqual(body["voices"], ["voiced_english", "voiceless", "voiceless"])
        self.assertFalse(body["show_letters"])  # hidden unless asked
        self.assertFalse(body["normalize"])  # raw takes unless asked
        self.assertEqual(body["voice"], "voiced_english")
        channel, raw = r_conn.publish.call_args.args
        self.assertEqual(channel, "notifications")
        message = json.loads(raw)
        self.assertEqual(message["message_type"], "phonics_prompt")
        self.assertEqual(message["user_name"], "teacher")
        self.assertEqual(message["content"], body)

    def test_normalize_is_sent_to_the_students(self):
        with patch.object(phonics_views.settings, "R_CONN", MagicMock(), create=True):
            res = self._post({"letters": "z, z, is", "voice": "voiced_english", "normalize": "true"}, self.teacher)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(json.loads(res.content)["normalize"])

    def test_video_url_sends_the_youtube_id(self):
        links = [
            "https://youtu.be/dQw4w9WgXcQ?si=abc",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=5s",
            "youtube.com/shorts/dQw4w9WgXcQ",
            "https://m.youtube.com/embed/dQw4w9WgXcQ",
            "dQw4w9WgXcQ",
        ]
        for link in links:
            r_conn = MagicMock()
            with patch.object(phonics_views.settings, "R_CONN", r_conn, create=True):
                res = self._post({"letters": "s, s", "voice": "voiced_english", "video_url": link}, self.teacher)
            self.assertEqual(res.status_code, 200, link)
            self.assertEqual(json.loads(res.content)["video_id"], "dQw4w9WgXcQ", link)
            self.assertEqual(json.loads(r_conn.publish.call_args.args[1])["content"]["video_id"], "dQw4w9WgXcQ")

    def test_no_video_and_bad_video_links(self):
        with patch.object(phonics_views.settings, "R_CONN", MagicMock(), create=True):
            res = self._post({"letters": "s, s", "voice": "voiced_english"}, self.teacher)
            self.assertIsNone(json.loads(res.content)["video_id"])
            for bad in ("https://vimeo.com/123", "https://evil.example/watch?v=dQw4w9WgXcQ", "https://youtu.be/short"):
                res = self._post({"letters": "s, s", "voice": "voiced_english", "video_url": bad}, self.teacher)
                self.assertEqual(res.status_code, 400, bad)

    def test_custom_sounds_with_inner_hyphen(self):
        # "sờ-v" is one custom sound (PhonicsAnalyser's custom_phonemes.json); a trailing "-" is
        # still the voiceless marker. A decomposed "ờ" is normalised to NFC.
        decomposed = unicodedata.normalize("NFD", "Sờ-v")
        with patch.object(phonics_views.settings, "R_CONN", MagicMock(), create=True):
            res = self._post({"letters": f"s-, {decomposed}, sợv", "voice": "voiced_english"}, self.teacher)
        self.assertEqual(res.status_code, 200)
        body = json.loads(res.content)
        self.assertEqual(body["letters"], ["s", "sờ-v", "sợv"])
        self.assertEqual(body["voices"], ["voiceless", "voiced_english", "voiced_english"])

    def test_rejects_bad_hyphens_and_digits(self):
        with patch.object(phonics_views.settings, "R_CONN", MagicMock(), create=True):
            for bad in ("-s", "s--v", "s3", "sờ-v--"):
                res = self._post({"letters": bad, "voice": "voiced_english"}, self.teacher)
                self.assertEqual(res.status_code, 400, bad)

    def test_voice_defaults_to_standard(self):
        with patch.object(phonics_views.settings, "R_CONN", MagicMock(), create=True):
            res = self._post({"letters": "s, s"}, self.teacher)
        self.assertEqual(json.loads(res.content)["voice"], "voiced_english")

    def test_one_word_alone_can_be_sent(self):
        with patch.object(phonics_views.settings, "R_CONN", MagicMock(), create=True):
            res = self._post({"letters": "ease", "voice": "voiced_english"}, self.teacher)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(json.loads(res.content)["letters"], ["ease"])

    def test_students_cannot_send(self):
        r_conn = MagicMock()
        with patch.object(phonics_views.settings, "R_CONN", r_conn, create=True):
            res = self._post({"letters": "b"}, self.student)
        self.assertEqual(res.status_code, 403)
        r_conn.publish.assert_not_called()

    def test_rejects_bad_input(self):
        r_conn = MagicMock()
        with patch.object(phonics_views.settings, "R_CONN", r_conn, create=True):
            for data in (
                {"letters": "  "},
                {"letters": "b1"},
                {"letters": "b", "voice": "loud"},
                {"letters": "s, s", "voice": "voiceless"},       # voiceless-only mode removed; use s-
                {"letters": "z, b-", "voice": "voiced_english"},  # b isn't voiceless
                {"letters": "is", "voice": "voiced_vietnamese"},  # words: English only
                {"letters": "t, b", "voice": "voiced_vietnamese"},  # Vietnamese: typed as said, "tờ"
                {"letters": "tờ", "voice": "voiced_vietnamese"},    # a letter alone
                {"letters": "missờ, tờ", "voice": "voiced_vietnamese"},  # not a letter
                {"letters": "s--"},
                {"letters": "z z is", "voice": "voiced_english"},       # no commas
                {"letters": "s"},                                        # a letter alone
                {"letters": "sh-", "voice": "voiced_english"},           # a digraph alone
                {"letters": "z, z, is, is", "voice": "voiced_english"},  # more than 3
            ):
                self.assertEqual(self._post(data, self.teacher).status_code, 400, data)
        r_conn.publish.assert_not_called()

    def test_vietnamese_letters_as_said(self):
        # "tờ" is the letter t, clipped to the schwa; normalize is kept for the students' takes.
        with patch.object(phonics_views.settings, "R_CONN", MagicMock(), create=True):
            res = self._post({"letters": "tờ, Đờ, chờ", "voice": "voiced_vietnamese", "normalize": "true"}, self.teacher)
        self.assertEqual(res.status_code, 200, res.content)
        body = json.loads(res.content)
        self.assertEqual(body["letters"], ["t", "đ", "ch"])
        self.assertEqual(body["voices"], ["vietnamese_clipped"] * 3)
        self.assertEqual((body["voice"], body["normalize"]), ("voiced_vietnamese", True))

    def test_marker_makes_one_item_voiceless(self):
        with patch.object(phonics_views.settings, "R_CONN", MagicMock(), create=True):
            res = self._post({"letters": "s-, S-, miss", "voice": "voiced_english"}, self.teacher)
        self.assertEqual(res.status_code, 200)
        body = json.loads(res.content)
        self.assertEqual(body["letters"], ["s", "s", "miss"])
        self.assertEqual(body["voices"], ["voiceless", "voiceless", "voiced_english"])


class _FakeRedis:
    """The few Redis calls the phonics exercise views make, in memory."""

    def __init__(self):
        self.values, self.hashes, self.published = {}, {}, []

    def set(self, key, value, ex=None):
        self.values[key] = value

    def get(self, key):
        return self.values.get(key)

    def hset(self, key, field, value):
        self.hashes.setdefault(key, {})[field] = value

    def hget(self, key, field):
        return self.hashes.get(key, {}).get(field)

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def hincrby(self, key, field, amount):
        h = self.hashes.setdefault(key, {})
        h[field] = int(h.get(field, 0)) + amount
        return h[field]

    def expire(self, key, seconds):
        pass

    def publish(self, channel, message):
        self.published.append((channel, json.loads(message)))

    def delete(self, key):
        self.values.pop(key, None)
        self.hashes.pop(key, None)


class PhonicsSubmitTests(SimpleTestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        User = get_user_model()
        self.teacher = User(username="teacher", is_active=True, is_staff=True)
        self.student = User(username="student1", is_active=True)
        self.redis = _FakeRedis()
        self.s3 = MagicMock()
        patches = [
            patch.object(phonics_views.settings, "R_CONN", self.redis, create=True),
            patch.object(phonics_views.settings, "AWS_STORAGE_BUCKET_NAME", "bucket", create=True),
            patch.object(phonics_views, "_s3", return_value=self.s3),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _send(self):
        req = self.factory.post("/api/phonics/send/", {"letters": "t, s"}, format="multipart")
        force_authenticate(req, user=self.teacher)
        return json.loads(phonics_views.phonics_send(req).content)["phonics_id"]

    def _submit(self, data):
        req = self.factory.post("/api/phonics/submit/", data, format="multipart")
        force_authenticate(req, user=self.student)
        return phonics_views.phonics_submit(req)

    def _get(self, view_fn, params, user):
        req = self.factory.get("/x/", params)
        force_authenticate(req, user=user)
        return view_fn(req)

    def _wav(self):
        return SimpleUploadedFile("recording.wav", b"RIFFfake", content_type="audio/wav")

    def test_submit_saves_recording_keeps_take_and_tells_the_teacher(self):
        phonics_id = self._send()
        result = {
            "overall_score": 72.4, "grade": "Good", "feedback": ["Nice."],
            "occurrences": [{"target": "T", "score": 46, "grade": "Try Again"}, {"target": "S", "score": 99, "grade": "Excellent"}],
        }
        res = self._submit({"phonics_id": phonics_id, "recorded_file": self._wav(), "result": json.dumps(result)})
        self.assertEqual(res.status_code, 200)
        take = json.loads(res.content)
        self.assertEqual(take["attempt"], 1)
        self.assertTrue(take["recording_s3_key"].endswith(f"audios/student_phonics_recordings/{phonics_id}/student1_attempt1.wav"))
        self.assertEqual(take["score"]["overall_score"], 72.4)
        self.assertEqual([s["score"] for s in take["score"]["sounds"]], [46, 99])
        # The recording, then the take's result next to it (kept for the teacher's verdict).
        wav, meta = [c.kwargs for c in self.s3.put_object.call_args_list]
        self.assertEqual(wav["Key"], take["recording_s3_key"])
        self.assertEqual(meta["Key"], take["recording_s3_key"][:-4] + ".json")
        record = json.loads(meta["Body"])
        self.assertEqual((record["attempt"], record["score"], record["exercise"]["letters"]),
                         (1, take["score"], json.loads(self.redis.get(phonics_views._exercise_key(phonics_id)))["letters"]))
        self.assertEqual(self.redis.published[-1][1]["message_type"], "phonics_result")

        # A second take: attempt 2 replaces the first in the results.
        self._submit({"phonics_id": phonics_id, "recorded_file": self._wav()})
        body = json.loads(self._get(phonics_views.phonics_results, {}, self.teacher).content)
        self.assertEqual(body["exercise"]["phonics_id"], phonics_id)
        self.assertEqual([(r["user_name"], r["attempt"], r["score"]) for r in body["results"]], [("student1", 2, None)])

    def test_each_voice_lists_its_own_latest_exercise(self):
        english = self._send()
        req = self.factory.post("/api/phonics/send/", {"letters": "tờ, bờ", "voice": "voiced_vietnamese"}, format="multipart")
        force_authenticate(req, user=self.teacher)
        vietnamese = json.loads(phonics_views.phonics_send(req).content)["phonics_id"]
        self._submit({"phonics_id": vietnamese, "recorded_file": self._wav(),
                      "result": json.dumps({"overall_score": 80, "occurrences": [{"target": "t", "score": 80}]})})

        def latest(params):
            body = json.loads(self._get(phonics_views.phonics_results, params, self.teacher).content)
            return body["exercise"]["phonics_id"], [r["user_name"] for r in body["results"]]

        self.assertEqual(latest({"voice": "voiced_vietnamese"}), (vietnamese, ["student1"]))
        self.assertEqual(latest({"voice": "voiced_english"}), (english, []))
        self.assertEqual(latest({}), (vietnamese, ["student1"]))

    def test_voice_falls_back_to_the_overall_latest_of_that_voice(self):
        english = self._send()
        self.redis.values.pop(phonics_views._latest_key("voiced_english"))  # sent before the per-voice keys
        body = json.loads(self._get(phonics_views.phonics_results, {"voice": "voiced_english"}, self.teacher).content)
        self.assertEqual(body["exercise"]["phonics_id"], english)
        body = json.loads(self._get(phonics_views.phonics_results, {"voice": "voiced_vietnamese"}, self.teacher).content)
        self.assertIsNone(body["exercise"])

    def test_recording_is_served_to_the_teacher_only(self):
        phonics_id = self._send()
        self._submit({"phonics_id": phonics_id, "recorded_file": self._wav()})
        self.s3.get_object.return_value = {"Body": MagicMock(read=MagicMock(return_value=b"RIFFfake"))}
        params = {"phonics_id": phonics_id, "user_name": "student1"}
        self.assertEqual(self._get(phonics_views.phonics_recording, params, self.student).status_code, 403)
        res = self._get(phonics_views.phonics_recording, params, self.teacher)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.content, b"RIFFfake")
        self.assertEqual(self._get(phonics_views.phonics_results, {}, self.student).status_code, 403)

    def test_submit_needs_a_live_exercise_and_a_recording(self):
        self.assertEqual(self._submit({"phonics_id": "nope", "recorded_file": self._wav()}).status_code, 404)
        phonics_id = self._send()
        self.assertEqual(self._submit({"phonics_id": phonics_id}).status_code, 400)
        self.s3.put_object.assert_not_called()

    def test_show_letters_reaches_the_students(self):
        req = self.factory.post("/api/phonics/send/", {"letters": "s, s", "show_letters": "true"}, format="multipart")
        force_authenticate(req, user=self.teacher)
        self.assertTrue(json.loads(phonics_views.phonics_send(req).content)["show_letters"])
        self.assertTrue(self.redis.published[-1][1]["content"]["show_letters"])
