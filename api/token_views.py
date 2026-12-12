"""/api/token/refresh/ that refuses the refresh tokens of a student the teacher logged out
(see api.authentication)."""

from rest_framework_simplejwt.exceptions import InvalidToken
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.settings import api_settings as jwt_settings
from rest_framework_simplejwt.views import TokenRefreshView

from api.authentication import _is_revoked


class RevocableTokenRefreshSerializer(TokenRefreshSerializer):
    def validate(self, attrs):
        refresh = self.token_class(attrs["refresh"])
        user_id = refresh.get(jwt_settings.USER_ID_CLAIM)
        if user_id is not None and _is_revoked(user_id, refresh.get("iat")):
            raise InvalidToken("You have been logged out.")
        return super().validate(attrs)


class RevocableTokenRefreshView(TokenRefreshView):
    serializer_class = RevocableTokenRefreshSerializer
