"""The teacher's Logout button: force_logout_user revokes a student's tokens (api.authentication)
and publishes "force_logout" for the ws-server."""

import json
import time
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory, force_authenticate
from rest_framework_simplejwt.exceptions import InvalidToken
from rest_framework_simplejwt.tokens import RefreshToken

from api import authentication, token_views, views
from api.test_phonics_views import _FakeRedis


class ForceLogoutTests(SimpleTestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        User = get_user_model()
        self.teacher = User(pk=1, username="teacher", is_active=True, is_staff=True)
        self.student = User(pk=2, username="student1", is_active=True)
        self.redis = _FakeRedis()
        self.redis.publish = MagicMock()
        p = patch.object(authentication.settings, "R_CONN", self.redis, create=True)
        p.start()
        self.addCleanup(p.stop)

    def _post(self, data, user):
        req = self.factory.post("/api/force-logout/", data, format="json")
        force_authenticate(req, user=user)
        users = {"teacher": self.teacher, "student1": self.student}
        with patch.object(views.User.objects, "filter", lambda username: MagicMock(first=lambda: users.get(username))):
            return views.force_logout_user(req)

    def test_teacher_logs_a_student_out(self):
        res = self._post({"user_name": "student1"}, self.teacher)
        self.assertEqual(res.status_code, 200)
        channel, raw = self.redis.publish.call_args.args
        self.assertEqual(channel, "notifications")
        self.assertEqual(
            json.loads(raw),
            {"message_type": "force_logout", "user_name": "teacher", "target_user_name": "student1"},
        )
        self.assertIsNotNone(self.redis.get(authentication._revoked_key(2)))

    def test_refusals(self):
        self.assertEqual(self._post({"user_name": "student1"}, self.student).status_code, 403)
        self.assertEqual(self._post({"user_name": "teacher"}, self.teacher).status_code, 400)
        self.assertEqual(self._post({"user_name": "nobody"}, self.teacher).status_code, 404)
        self.assertEqual(self._post({}, self.teacher).status_code, 400)
        self.redis.publish.assert_not_called()

    def test_old_tokens_refused_new_ones_accepted(self):
        old = RefreshToken.for_user(self.student)
        old["iat"] = int(time.time()) - 5
        access = old.access_token
        access["iat"] = old["iat"]
        old_access = str(access)
        auth = authentication.RevocableJWTAuthentication()
        auth.get_validated_token(old_access.encode())  # fine before the logout

        authentication.revoke_user_tokens(self.student)
        with self.assertRaises(InvalidToken):
            auth.get_validated_token(old_access.encode())
        with self.assertRaises(InvalidToken):
            token_views.RevocableTokenRefreshSerializer(data={"refresh": str(old)}).is_valid()

        # Logging in again later: tokens issued after the revocation work.
        self.redis.set(authentication._revoked_key(2), int(time.time()) - 10)
        fresh = RefreshToken.for_user(self.student)
        auth.get_validated_token(str(fresh.access_token).encode())

    def test_redis_down_does_not_lock_everybody_out(self):
        self.redis.get = MagicMock(side_effect=ConnectionError("down"))
        self.assertFalse(authentication._is_revoked(2, int(time.time())))
