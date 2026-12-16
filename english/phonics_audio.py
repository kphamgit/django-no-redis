"""The phonics recordings, for the Phonics tab of the question forms' Audio section: the files under
audios/phonics/letters/ and audios/phonics/words/ in S3 (dev/audios/phonics/... from a local server,
see SHADOWING_S3_ROOT). They aren't public and aren't Audio rows: they're listed straight from S3,
with temporary links to listen to them.

Choosing one for a question copies it into the audio library as a new audio (store_audio), like a
generated voice. So the question doesn't depend on the phonics folder, and the library's cleanup
only ever deletes the copy."""
import unicodedata

import boto3
from botocore.config import Config
from django.conf import settings

from .audio import _s3, plain_text, store_audio

FOLDERS = ("letters", "words")
CONTENT_TYPES = {"wav": "audio/wav", "mp3": "audio/mpeg"}  # the audio files; others aren't listed
PROVIDER = "phonics"  # of the copies' Audio rows; their voice is the folder, e.g. "letters/voiced"


def phonics_prefix(folder):
    return f"{settings.SHADOWING_S3_ROOT}audios/phonics/{folder}/"


def _describe(key, folder):
    """{key, name, group, voice} of an audio file: for .../letters/voiced/b.wav, name "b", group
    "voiced", voice "letters/voiced". None if it isn't an audio file."""
    path = key[len(phonics_prefix(folder)):]
    stem, dot, ext = path.rpartition(".")
    if not dot or ext.lower() not in CONTENT_TYPES:
        return None
    group, _, name = stem.rpartition("/")
    name = plain_text(unicodedata.normalize("NFC", name))
    if not name:
        return None
    return {"key": key, "name": name, "group": group, "voice": f"{folder}/{group}" if group else folder}


def list_phonics(folder):
    """The folder's audio files, in S3's order (so by subfolder, then name), each as _describe with
    url: a link good for an hour."""
    pages = _s3().get_paginator("list_objects_v2").paginate(
        Bucket=settings.AWS_STORAGE_BUCKET_NAME, Prefix=phonics_prefix(folder))
    files = [f for page in pages for o in page.get("Contents", []) if (f := _describe(o["Key"], folder))]
    signer = boto3.client(  # one for all the links (get_s3_audio_url makes one per link)
        "s3",
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
        region_name=settings.AWS_S3_REGION_NAME,
        config=Config(signature_version="s3v4"),
    )
    for f in files:
        f["url"] = signer.generate_presigned_url(
            "get_object", Params={"Bucket": settings.AWS_STORAGE_BUCKET_NAME, "Key": f["key"]}, ExpiresIn=3600)
    return files


def copy_to_library(key, created_by=None):
    """A new Audio that is a copy of this phonics file. ValueError if key isn't one."""
    key = str(key or "")
    folder = next((f for f in FOLDERS if key.startswith(phonics_prefix(f))), None)
    file = _describe(key, folder) if folder else None
    if file is None:
        raise ValueError("That isn't a phonics audio file.")
    s3 = _s3()
    try:
        body = s3.get_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=key)["Body"].read()
    except s3.exceptions.NoSuchKey:
        raise ValueError("That phonics file isn't in S3 any more.")
    return store_audio(body, file["name"], PROVIDER, file["voice"], created_by=created_by,
                       ext=key.rpartition(".")[2].lower())
