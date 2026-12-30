
import boto3
from botocore.config import Config
import azure.cognitiveservices.speech as speechsdk
from azure.storage.blob import BlobServiceClient, ContentSettings
from django.conf import settings

def get_s3_audio_url(file_key, expires_in=3600):
    s3_client = boto3.client(
        's3',
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
        region_name=settings.AWS_S3_REGION_NAME,
        config=Config(signature_version='s3v4')
    )
    return s3_client.generate_presigned_url(
        'get_object',
        Params={'Bucket': settings.AWS_STORAGE_BUCKET_NAME, 'Key': file_key},
        ExpiresIn=expires_in
    )

VOICE_MAP = {
    'en': 'en-US-JennyNeural',
    'fr': 'fr-FR-DeniseNeural',
}

import re as _re

# --- Pronunciation audio blob naming (the SINGLE source of truth) ---------------------------
# These mirror the old TypeScript audioBlobName.ts exactly (verified byte-for-byte against the
# JS djb2). The backend now owns this logic so the two frontends can just read the stored name
# instead of re-deriving it. If you change this, nothing else needs to change.

def hash_pron(s):
    """Deterministic short token for an IPA string (djb2 -> base36), matching JS charCodeAt.
    IPA symbols are all in the BMP, so ord(ch) == JS charCodeAt(i)."""
    h = 5381
    for ch in s:
        h = ((h << 5) + h + ord(ch)) & 0xFFFFFFFF  # keep 32-bit unsigned, like JS `>>> 0`
    if h == 0:
        return "0"
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while h:
        out = digits[h % 36] + out
        h //= 36
    return out

def clean_pron(pron):
    """First pronunciation variant only, trimmed, with a single stray trailing period dropped."""
    return _re.sub(r'\.$', '', (pron or '').split(',')[0].strip())

def pos_blob_name(word, pron):
    """Azure blob name (no extension) for a word's pronunciation audio.
    has pron -> "{word}_{hash(pron)}" (dedupes identical-sounding POS); no pron -> "{word}"."""
    base = _re.sub(r'\s+', '_', (word or '').strip()).lower()
    phoneme = clean_pron(pron)
    return f"{base}_{hash_pron(phoneme)}" if phoneme else base

def synthesize_azure_audio(text, blob_name=None, language='en', slow=False, phoneme=None):
    """Synthesize text to speech and upload to Azure Blob. Returns blob URL or None on failure."""
    # print(f"Starting audio synthesis for text: '{text}' in language '{language}' with slow={slow}")
    if blob_name is None:
        blob_name = f"fr_{text}" if language != 'en' else text
    if slow:
        blob_name = f"slow_{blob_name }"
    voice_name = VOICE_MAP.get(language, 'en-US-JennyNeural')
    full_blob_name = f"{blob_name}.mp3"
    # print(f"[synthesize_azure_audio] text='{text}' phoneme='{phoneme}' -> blob='{full_blob_name}'")

    # print(f"Generating audio for text: '{text}' with voice '{voice_name}' and blob name '{full_blob_name}'")
    blob_service_client = BlobServiceClient.from_connection_string(settings.AZURE_STORAGE_CONNECTION_STRING)
    blob_client = blob_service_client.get_blob_client(container="tts-audio", blob=full_blob_name)
 
    if blob_client.exists():
        return blob_client.url

    speech_config = speechsdk.SpeechConfig(
        subscription=settings.AZURE_SPEECH_KEY,
        region=settings.AZURE_SERVICE_REGION
    )
    speech_config.speech_synthesis_voice_name = voice_name
    speech_config.set_speech_synthesis_output_format(
        speechsdk.SpeechSynthesisOutputFormat.Audio16Khz128KBitRateMonoMp3
    )

    pull_stream = speechsdk.audio.PullAudioOutputStream()
    audio_config = speechsdk.audio.AudioOutputConfig(stream=pull_stream)
    synthesizer = speechsdk.SpeechSynthesizer(speech_config=speech_config, audio_config=audio_config)

    if slow or phoneme:
        # Build the inner content, optionally wrapping the word in an IPA phoneme
        # so heteronyms (e.g. record noun vs verb) get their correct pronunciation.
        inner = text
        if phoneme:
            inner = f'<phoneme alphabet="ipa" ph="{phoneme}">{text}</phoneme>'
        if slow:
            inner = f'<prosody rate="slow">{inner}</prosody>'
        ssml = (
            f'<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="{language}">'
            f'<voice name="{voice_name}">'
            f'{inner}'
            f'</voice></speak>'
        )
        result = synthesizer.speak_ssml_async(ssml).get()
    else:
        result = synthesizer.speak_text_async(text).get()

    if result.reason == speechsdk.ResultReason.SynthesizingAudioCompleted:
        blob_client.upload_blob(
            result.audio_data,
            overwrite=True,
            content_settings=ContentSettings(content_type='audio/mpeg')
        )
        return blob_client.url

    print("Audio synthesis failed for text:", text, "Reason:", result.reason)
    return None


def tts_blob_exists(blob_name):
    """Return True if "<blob_name>.mp3" already exists in the tts-audio container.
    Lets callers tell the client whether audio was newly created or already present."""
    blob_service_client = BlobServiceClient.from_connection_string(settings.AZURE_STORAGE_CONNECTION_STRING)
    blob_client = blob_service_client.get_blob_client(container="tts-audio", blob=f"{blob_name}.mp3")
    return blob_client.exists()

# The pronunciation helpers (2026-12-29) and the dictionary with its StarDict and Longman readers
# (2026-12-30) moved to the VietDictionary service: english/vietdict.py asks it.
