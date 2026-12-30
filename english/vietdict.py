"""The VietDictionary service: English pronunciation for Vietnamese learners (its own repository,
~/Desktop/VietDictionary, on Heroku). Since 2026-12-29 Django asks it for what english/cmu_to_viet.py
and api/word_ipa.py worked out here before: CMU pronunciations and syllables, spelled syllables, the
Vietnamese pronunciation code (and its step-by-step making) and American IPA. No fallback: when the
service can't be reached, VietDictUnavailable is raised and each caller decides what to show.

Settings (env vars):
  VIETDICT_URL      its base URL, e.g. https://vietdictionary-....herokuapp.com
                    (local: http://127.0.0.1:8010). Not set: every call raises VietDictUnavailable.
  VIETDICT_API_KEY  sent as X-API-Key (the service's own VIETDICT_API_KEY).

lookup() asks for many words at once (one request per 1,000): use it in loops. The fields
(include) are the service's: cmu, syllabify, hyphenation, corrected_hyphenation,
corrected_hyphenation_for_pos, viet, viet_standard, arpabet_steps, trace, ipa.
"""
import os

import requests

TIMEOUT = 5  # seconds
BATCH = 1000  # the service's limit per request


class VietDictUnavailable(Exception):
    """VietDictionary couldn't be reached, or refused or failed the request."""


def lookup(items, include):
    """[(word, part of speech or None), ...] -> [{"word", "pos", <each field of include>}, ...],
    in the same order. Raises VietDictUnavailable."""
    url = os.environ.get("VIETDICT_URL", "").rstrip("/")
    if not url:
        raise VietDictUnavailable("VIETDICT_URL isn't set.")
    key = os.environ.get("VIETDICT_API_KEY", "")
    items = list(items)
    out = []
    for i in range(0, len(items), BATCH):
        body = {"words": [{"word": w, "pos": p} for w, p in items[i:i + BATCH]], "include": list(include)}
        try:
            res = requests.post(f"{url}/v1/words", json=body, headers={"X-API-Key": key}, timeout=TIMEOUT)
            res.raise_for_status()
            words = res.json()["words"]
        except (requests.RequestException, ValueError, KeyError, TypeError) as e:
            raise VietDictUnavailable(f"VietDictionary failed: {e}") from e
        if len(words) != len(body["words"]):
            raise VietDictUnavailable("VietDictionary answered for a different number of words.")
        out.extend(words)
    return out


def lookup_one(word, pos=None, include=()):
    """One word's fields: {"word", "pos", <each field of include>}. Raises VietDictUnavailable."""
    return lookup([(word, pos)], include)[0]


def respell_in_vietnamese(word, part_of_speech=None, flap_t=True):
    """The word's Vietnamese pronunciation code alternatives ([] when CMU doesn't have it):
    American/flapped (t -> đ), or standard with flap_t False."""
    name = "viet" if flap_t else "viet_standard"
    return lookup_one(word, part_of_speech, [name])[name]


def hyphenation(word):
    """pyphen's spelled syllables, e.g. "dic-tion-ary"."""
    return lookup_one(word, None, ["hyphenation"])["hyphenation"]


def corrected_hyphenation(word):
    """The corrected spelled syllables (the Moby list, else pyphen corrected to the CMU syllable
    count); two variants as "pres-ent / pre-sent"."""
    return lookup_one(word, None, ["corrected_hyphenation"])["corrected_hyphenation"]


def cmu_pronunciations(word):
    """Every CMU pronunciation of the word ([] when CMU doesn't have it)."""
    return lookup_one(word, None, ["cmu"])["cmu"]
