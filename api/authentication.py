"""Teacher-forced logout for JWT sessions.

JWTs are stateless, so "log this student out" is done with a per-user revocation time in Redis:
every token issued at or before it (`iat`) is refused, both access tokens (on every request) and
refresh tokens (at /api/token/refresh/). The student can log in again straight away; the new
tokens are issued after the revocation time. The key expires with the longest token lifetime, after
which every revoked token has expired anyway. The refresh side is in api.token_views (kept apart:
this module is loaded while DRF reads its settings, so it mustn't import DRF views).
"""

from __future__ import annotations

import logging
import time

from django.conf import settings
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken
from rest_framework_simplejwt.settings import api_settings as jwt_settings

logger = logging.getLogger(__name__)


def _revoked_key(user_id) -> str:
    return f"auth:revoked_before:{user_id}"


def revoke_user_tokens(user) -> None:
    """Invalidate every token `user` holds now (their next request or refresh is refused)."""
    ttl = int(max(jwt_settings.ACCESS_TOKEN_LIFETIME, jwt_settings.REFRESH_TOKEN_LIFETIME).total_seconds())
    settings.R_CONN.set(_revoked_key(user.pk), int(time.time()), ex=ttl)


def _is_revoked(user_id, issued_at) -> bool:
    try:
        revoked_before = settings.R_CONN.get(_revoked_key(user_id))
    except Exception:  # Redis down: don't lock everybody out over a logout feature
        logger.exception("Couldn't check token revocation for user %s", user_id)
        return False
    if revoked_before is None or issued_at is None:
        return False
    return int(issued_at) <= int(revoked_before)


class RevocableJWTAuthentication(JWTAuthentication):
    """JWTAuthentication that refuses access tokens issued before a forced logout."""

    def get_validated_token(self, raw_token):
        token = super().get_validated_token(raw_token)
        user_id = token.get(jwt_settings.USER_ID_CLAIM)
        if user_id is not None and _is_revoked(user_id, token.get("iat")):
            raise InvalidToken("You have been logged out.")
        return token
