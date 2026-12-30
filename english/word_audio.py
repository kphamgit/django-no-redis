"""Dictionary word audio made with ElevenLabs, one folder per voice, in Azure's "tts-audio" container:

    elevenlabs/<voice>/<word>.mp3        normal speed (1.0)
    elevenlabs/<voice>/slow/<word>.mp3   slow (0.7, ElevenLabs' slowest)

<voice> is the voice's folder name (voice_folder: "Matilda" -> "matilda", "Laura Narrator" ->
"laura-narrator") and <word> the word's key (word_key: "Ice cream" -> "ice_cream"). Files are named by
the word, not a database id, so they mean the same thing in the dev and production databases (which
share this container), survive an entry being deleted and added again, and can be made for any word
of a sentence, dictionary entry or not.

The dictionary's audio_voices (in VietDictionary) lists the voice folders an entry's word has both files in, so the apps only
show a Play button for audio that exists. Entries from both dictionaries with the same head word share
the files. The older Azure-voice clips at the container root (the parts of speech's audio_blob) stay as the
fallback until every word has audio here.

Later: "<word>~<label>.mp3" for a part of speech pronounced differently (heteronyms such as record,
noun / verb), see blob_path's variant.
"""
import re

from django.conf import settings

CONTAINER = "tts-audio"
PREFIX = "elevenlabs/"
DEFAULT_VOICE = "Matilda"
MODEL = "eleven_multilingual_v2"
NORMAL_SPEED = 1.0
SLOW_SPEED = 0.7  # ElevenLabs' slowest
VARIANT_RE = re.compile(r"[a-z0-9-]{1,30}")


class WordAudioError(ValueError):
    """Bad input (unknown voice, no word, bad variant)."""


def word_key(word):
    """The file name (no ".mp3") for a word: lowercase, trimmed, curly apostrophes made straight,
    spaces as "_". "Don’t" -> "don't", "ice  cream" -> "ice_cream". Callers percent-encode it in URLs."""
    text = (word or "").strip().lower().replace("’", "'").replace("‘", "'").replace("ʼ", "'")
    return re.sub(r"\s+", "_", text)


def voice_folder(voice_name):
    """The folder for an ElevenLabs voice: "Matilda" -> "matilda", "Laura Narrator" -> "laura-narrator"."""
    return re.sub(r"[^a-z0-9]+", "-", (voice_name or "").strip().lower()).strip("-")


def blob_path(word, voice_name, slow=False, variant=None):
    """ "elevenlabs/matilda/record.mp3", or ".../slow/record.mp3", or with a variant
    ".../record~verb.mp3"."""
    key = word_key(word)
    if not key:
        raise WordAudioError("No word given.")
    if variant:
        if not VARIANT_RE.fullmatch(variant):
            raise WordAudioError("A variant label is 1-30 lowercase letters, digits or dashes.")
        key = f"{key}~{variant}"
    return f"{PREFIX}{voice_folder(voice_name)}/{'slow/' if slow else ''}{key}.mp3"


def _voices():
    from api.views import VOICES  # the ElevenLabs voices, by name

    return VOICES


def voice_name_for(name):
    """The VOICES name for a name or folder ("matilda" -> "Matilda"); WordAudioError if unknown."""
    voices = _voices()
    if name in voices:
        return name
    for voice in voices:
        if voice_folder(voice) == voice_folder(name):
            return voice
    raise WordAudioError(f"Unknown ElevenLabs voice '{name}'.")


def _container():
    from azure.storage.blob import BlobServiceClient

    return BlobServiceClient.from_connection_string(
        settings.AZURE_STORAGE_CONNECTION_STRING
    ).get_container_client(CONTAINER)


def _speak(text, voice_id, speed):
    from elevenlabs import VoiceSettings

    from api.views import eleven_client

    chunks = eleven_client.text_to_speech.convert(
        text=text,
        voice_id=voice_id,
        model_id=MODEL,
        output_format="mp3_44100_128",
        voice_settings=VoiceSettings(speed=speed),
    )
    return b"".join(chunk for chunk in chunks if chunk)


def create_word_audio(word, voice_name=DEFAULT_VOICE, variant=None, spoken_text=None):
    """Make the word's normal and slow files for the voice, skipping a file that already exists (no
    ElevenLabs credits spent on it), then list the voice on every entry with this head word.
    spoken_text: what ElevenLabs is sent instead of the word (e.g. a respelling for a variant).
    Returns {"voice": folder, "normal": path, "slow": path, "normal_url": url, "slow_url": url,
    "created": [paths made]}.
    Raises WordAudioError for bad input; ElevenLabs or Azure failures propagate."""
    from azure.storage.blob import ContentSettings

    name = voice_name_for(voice_name or DEFAULT_VOICE)
    voice_id = _voices()[name]["voice_id"]
    text = (spoken_text or word or "").strip()
    paths = {
        "normal": (blob_path(word, name, variant=variant), NORMAL_SPEED),
        "slow": (blob_path(word, name, slow=True, variant=variant), SLOW_SPEED),
    }
    container = _container()
    created = []
    for path, speed in paths.values():
        blob = container.get_blob_client(path)
        if blob.exists():
            continue
        blob.upload_blob(
            _speak(text, voice_id, speed),
            overwrite=True,
            content_settings=ContentSettings(content_type="audio/mpeg"),
            # How the file was made, to spot one that doesn't match its folder (ASCII values only).
            metadata={"voice": name.replace(" ", "_"), "voice_id": voice_id, "speed": str(speed), "model": MODEL},
        )
        created.append(path)

    folder = voice_folder(name)
    audio_voices = mark_voice(word, folder) if not variant else []
    return {
        "audio_voices": audio_voices,
        "voice": folder,
        "normal": paths["normal"][0],
        "slow": paths["slow"][0],
        "normal_url": container.get_blob_client(paths["normal"][0]).url,
        "slow_url": container.get_blob_client(paths["slow"][0]).url,
        "created": created,
    }


def existing_words(words, voice_name=DEFAULT_VOICE):
    """The words (as given) whose normal file exists for the voice."""
    name = voice_name_for(voice_name or DEFAULT_VOICE)
    container = _container()
    found = []
    for word in words:
        try:
            if container.get_blob_client(blob_path(word, name)).exists():
                found.append(word)
        except WordAudioError:  # empty word
            pass
    return found


def mark_voice(word, folder):
    """Lists the voice folder in audio_voices on every entry whose head word has this key
    (VietDictionary). Returns the word's first entry's list ([] without an entry), or None when
    the dictionary can't be told (the files are made: making them again only records them)."""
    from english.vietdict import VietDictUnavailable, call

    try:
        status, answer = call("POST", "/v1/entries/audio-voice", {"word": word, "voice_folder": folder})
    except VietDictUnavailable as e:
        print(f"word audio: {word!r} in {folder} not recorded:", e)
        return None
    if status != 200:
        print(f"word audio: {word!r} in {folder} not recorded: {status} {answer}")
        return None
    return answer["audio_voices"]
