"""Build a sentence's audio from the dictionary's word pronunciations ("Build sentence audio" in the
teacher app's Utils → Manage Audio Library tab).

Each word's MP3 is the one the dictionary plays: "<blob>.mp3" in Azure's "tts-audio" container, where
<blob> is the word's part of speech's audio_blob (in VietDictionary) (e.g. "record_1x2y3z"), or the plain word ("record")
when no part of speech has one. The clips are decoded (miniaudio), their leading and trailing silence
trimmed, laid end to end with the chosen pause between words, and encoded once as a single MP3
(lameenc). Neither package needs ffmpeg.

Two steps: build_sentence_mp3 makes the MP3 for the teacher to listen to (nothing is stored), then
save_sentence_audio keeps the MP3 they heard in the audio library as a kept audio (english/audio.py
store_audio: audios/library/<uuid>.mp3 and an Audio row).
"""
import re

import numpy as np
from django.conf import settings

from .audio import store_audio

SAMPLE_RATE = 16000  # the Azure clips' rate (Audio16Khz128KBitRateMonoMp3)
TTS_CONTAINER = "tts-audio"
VOICE = "en-US-JennyNeural, word by word"  # the voice the dictionary's clips are made with

DEFAULT_GAP_MS = 100
MAX_GAP_MS = 2000
EDGE_SILENCE_MS = 150  # silence kept before the first word and after the last
MAX_WORDS = 60
MAX_MP3_BYTES = 5 * 1024 * 1024  # a saved MP3 (60 words with long pauses is well under 1 MB)

# Trimming: a sample counts as sound above this share of the clip's peak (or the absolute floor),
# and this much is kept around the sound so soft starts and endings (h, f, s) aren't cut.
TRIM_RATIO = 0.03
TRIM_FLOOR = 150
TRIM_MARGIN_MS = 25

# A word: letters with inner apostrophes or hyphens ("don't", "well-known").
WORD_RE = re.compile(r"[A-Za-z]+(?:['’-][A-Za-z]+)*")


class SentenceAudioError(ValueError):
    """Bad input, or words without a pronunciation clip (missing_words lists them)."""

    def __init__(self, message, missing_words=None):
        super().__init__(message)
        self.missing_words = missing_words or []


def words_of(sentence):
    return [w.replace("’", "'") for w in WORD_RE.findall(sentence or "")]


def _container():
    from azure.storage.blob import BlobServiceClient

    return BlobServiceClient.from_connection_string(
        settings.AZURE_STORAGE_CONNECTION_STRING
    ).get_container_client(TTS_CONTAINER)


def _blob_candidates(words):
    """{word: the blob names to try for it, best first}: its parts of speech's audio_blob (the
    dictionary's clips, in the order the entries were added; VietDictionary), then the plain word.
    One request for all the words. Raises SentenceAudioError when the dictionary can't be reached."""
    from english.vietdict import VietDictUnavailable, call, UNAVAILABLE

    words = [w.lower() for w in words]
    try:
        status, answer = call("POST", "/v1/audio-blobs", {"words": words})
        if status != 200:
            raise VietDictUnavailable(f"{status} {answer}")
    except VietDictUnavailable as e:
        print("sentence audio:", e)
        raise SentenceAudioError(UNAVAILABLE)
    return {w: list(dict.fromkeys([*answer["blobs"].get(w, []), re.sub(r"\s+", "_", w)])) for w in words}


def _download(container, blob):
    from azure.core.exceptions import ResourceNotFoundError

    try:
        return container.get_blob_client(f"{blob}.mp3").download_blob().readall()
    except ResourceNotFoundError:
        return None


def _decode(mp3):
    """MP3 bytes -> mono int16 samples at SAMPLE_RATE."""
    import miniaudio

    decoded = miniaudio.decode(
        mp3, output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1, sample_rate=SAMPLE_RATE
    )
    return np.frombuffer(decoded.samples, dtype=np.int16)


def _trim(samples):
    """The clip without its leading and trailing silence (TRIM_MARGIN_MS kept around the sound)."""
    if samples.size == 0:
        return samples
    level = np.abs(samples.astype(np.int32))
    threshold = max(TRIM_FLOOR, TRIM_RATIO * int(level.max()))
    sound = np.flatnonzero(level > threshold)
    if sound.size == 0:
        return samples
    margin = SAMPLE_RATE * TRIM_MARGIN_MS // 1000
    return samples[max(0, sound[0] - margin): min(samples.size, sound[-1] + margin + 1)]


def _encode(samples):
    import lameenc

    encoder = lameenc.Encoder()
    encoder.set_bit_rate(64)
    encoder.set_in_sample_rate(SAMPLE_RATE)
    encoder.set_channels(1)
    encoder.set_quality(2)  # 2 = high quality, 7 = fast
    return bytes(encoder.encode(samples.tobytes()) + encoder.flush())


def clean_sentence(sentence):
    return " ".join((sentence or "").split())


def build_sentence_mp3(sentence, gap_ms=DEFAULT_GAP_MS):
    """Builds the sentence's audio from its words' clips. Nothing is stored.
    Returns (mp3 bytes, sentence as cleaned, words), words = [{word, blob}] (the clip used for each
    word). Raises SentenceAudioError for no words / too many, or when some words have no clip."""
    sentence = clean_sentence(sentence)
    words = words_of(sentence)
    if not words:
        raise SentenceAudioError("Type a sentence with at least one word.")
    if len(words) > MAX_WORDS:
        raise SentenceAudioError(f"The sentence is too long (at most {MAX_WORDS} words).")
    try:
        gap_ms = max(0, min(MAX_GAP_MS, int(float(gap_ms))))
    except (TypeError, ValueError):
        gap_ms = DEFAULT_GAP_MS

    # Each different word once (case doesn't matter), then the sentence in order.
    container = _container()
    clips, used, missing = {}, {}, []
    candidates = _blob_candidates(list(dict.fromkeys(w.lower() for w in words)))
    for word in candidates:
        for blob in candidates[word]:
            mp3 = _download(container, blob)
            if mp3 is not None:
                clips[word] = _trim(_decode(mp3))
                used[word] = blob
                break
        else:
            missing.append(word)
    if missing:
        raise SentenceAudioError(
            "No pronunciation audio for: " + ", ".join(missing)
            + ". Create it in Manage Dictionary first, then build again.",
            missing_words=missing,
        )

    edge = np.zeros(SAMPLE_RATE * EDGE_SILENCE_MS // 1000, dtype=np.int16)
    gap = np.zeros(SAMPLE_RATE * gap_ms // 1000, dtype=np.int16)
    parts = [edge]
    for i, word in enumerate(words):
        if i:
            parts.append(gap)
        parts.append(clips[word.lower()])
    parts.append(edge)
    mp3 = _encode(np.concatenate(parts))
    return mp3, sentence, [{"word": w, "blob": used[w.lower()]} for w in words]


def save_sentence_audio(mp3, sentence, created_by=None):
    """Keeps a built sentence MP3 (the one the teacher listened to) in the library: kept, made for
    Shadowing. Returns the Audio. Raises SentenceAudioError for a missing sentence or file."""
    sentence = clean_sentence(sentence)
    if not words_of(sentence):
        raise SentenceAudioError("The sentence is missing.")
    if not mp3:
        raise SentenceAudioError("The audio is missing: build it again.")
    if len(mp3) > MAX_MP3_BYTES:
        raise SentenceAudioError("The audio is too large.")
    return store_audio(
        mp3, sentence, "azure", VOICE, created_by=created_by, made_for="shadowing", kept=True,
    )
