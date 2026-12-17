"""Google Cloud Translation (Basic, v2) for English <-> Vietnamese.

Uses the same Google service account as text-to-speech: GOOGLE_TTS_CREDENTIALS_JSON (the JSON
contents, on Heroku) if set, otherwise Application Default Credentials (the
GOOGLE_APPLICATION_CREDENTIALS file path used locally). The Cloud Translation API must be
enabled in that service account's Google Cloud project.
"""
import html
import json
import os

_client = None


def _get_client():
    """Build the Translation client once and reuse it."""
    global _client
    if _client is None:
        from google.cloud import translate_v2 as translate
        creds_json = os.getenv("GOOGLE_TTS_CREDENTIALS_JSON")
        if creds_json:
            from google.oauth2 import service_account
            creds = service_account.Credentials.from_service_account_info(json.loads(creds_json))
            _client = translate.Client(credentials=creds)
        else:
            _client = translate.Client()
    return _client


def google_translate(text, target, source=None):
    """Translate `text` into `target` ("vi", "en", ...). With no `source`, Google detects it.
    Returns (translation, detected_source_language). Raises on API errors."""
    result = _get_client().translate(text, target_language=target, source_language=source,
                                     format_="text")
    # format_="text" already avoids HTML escaping; unescape anyway in case of stray entities.
    return html.unescape(result["translatedText"]), result.get("detectedSourceLanguage") or source


def translate_en_to_vi_google(text):
    """English -> Vietnamese."""
    return google_translate(text, target="vi", source="en")[0]


def translate_auto_google(text):
    """Vietnamese -> English; any other language -> Vietnamese."""
    # One call in the usual case: translate to Vietnamese with auto-detect, and only if Google
    # says the text was already Vietnamese, translate it again into English.
    translation, language = google_translate(text, target="vi")
    if language == "vi":
        return google_translate(text, target="en", source="vi")[0]
    return translation
