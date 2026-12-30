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

Since stage 2 (2026-12-30) the dictionary itself (entries, parts of speech, senses, idioms,
examples) is in VietDictionary too. Django checks the user and passes the apps' requests on with
call(), which returns the service's status and body as they are (they're what Django answered
before the move); unavailable() is the answer when it can't be reached. Cards, reviews and making
audio stay here.
"""
import os

import requests

TIMEOUT = 5  # seconds
BATCH = 1000  # the service's limit per request


class VietDictUnavailable(Exception):
    """VietDictionary couldn't be reached, or refused or failed the request."""


UNAVAILABLE = "The dictionary service (VietDictionary) is unavailable. Try again in a moment."


def _base():
    url = os.environ.get("VIETDICT_URL", "").rstrip("/")
    if not url:
        raise VietDictUnavailable("VIETDICT_URL isn't set.")
    return url, {"X-API-Key": os.environ.get("VIETDICT_API_KEY", "")}


def call(method, path, body=None, query=None, timeout=TIMEOUT):
    """(status, JSON body) of a dictionary request, e.g. call("GET", "/v1/entries", query={...}).
    Any answer the service gives is returned, errors included. Raises VietDictUnavailable when it
    can't be reached, refuses the key, or answers with something that isn't JSON (e.g. Heroku's
    error page)."""
    url, headers = _base()
    try:
        res = requests.request(method, url + path, json=body, params=query, headers=headers, timeout=timeout)
        data = res.json()
    except (requests.RequestException, ValueError) as e:
        raise VietDictUnavailable(f"VietDictionary failed: {e}") from e
    if res.status_code == 401:
        raise VietDictUnavailable("VietDictionary refused the key (VIETDICT_API_KEY).")
    return res.status_code, data


def unavailable(error):
    """The answer for the apps when VietDictionary can't be reached: 503 {"error": UNAVAILABLE}."""
    from django.http import JsonResponse

    print("VietDictionary:", error)
    return JsonResponse({"error": UNAVAILABLE}, status=503)


def lookup(items, include):
    """[(word, part of speech or None), ...] -> [{"word", "pos", <each field of include>}, ...],
    in the same order. Raises VietDictUnavailable."""
    url, headers = _base()
    items = list(items)
    out = []
    for i in range(0, len(items), BATCH):
        body = {"words": [{"word": w, "pos": p} for w, p in items[i:i + BATCH]], "include": list(include)}
        try:
            res = requests.post(f"{url}/v1/words", json=body, headers=headers, timeout=TIMEOUT)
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
