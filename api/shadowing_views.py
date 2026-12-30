"""Shadowing: the teacher sends a reference recording of a sentence (made with TTS in the
teacher's Shadowing section) to the students; each student records themselves repeating it,
and VoiceAnalyzer_Claude (~/Desktop/VoiceAnalyzer_Claude, FastAPI, POST /api/evaluate) scores the recording against
the reference: pronunciation, word stress, intonation and linking.

The exercise (sentence, reference S3 key, the teacher's scoring options) lives in Redis for a
day, so students can't change the options and the teacher can reload the results. Both the
prompt and each student's result go out on the Redis 'notifications' channel, which the
ws-server relays: the prompt to everyone, a result to the teacher only.
"""
import hashlib
import json
import os
import re
import uuid

import boto3
import requests
from django.conf import settings
from django.http import JsonResponse
from django.utils import timezone
from rest_framework.decorators import api_view

from english.utils import get_s3_audio_url

# VoiceAnalyzer_Claude, called the same way as by the p2p-voice-chat-server (its src/voiceAnalyzer.ts):
#   VOICE_ANALYZER_URL      its base URL. Local testing: http://127.0.0.1:8001 (Django has 8000).
#                           Production: https://voice.tienganhtuyhoa.com (Cloudflare Tunnel to the Mac).
#   VOICE_ANALYZER_API_KEY  sent as X-API-Key; needed through the tunnel (the same key as
#                           VoiceAnalyzer_Claude's api_key.txt), not for a local run.
# Two calls:
#   POST /api/evaluate           a student's recording scored against the reference
#   POST /api/analyze-reference  the stress and melody of the stress words measured from the
#                                reference audio alone, for the teacher's "Analyze reference audio"
# The older VOICE_ANALYZER_EVALUATE_URL (the full evaluate URL) is still read when
# VOICE_ANALYZER_URL isn't set, as is VOICE_ANALYZER_ANALYZE_REFERENCE_URL.
_LEGACY_EVALUATE_URL = os.environ.get("VOICE_ANALYZER_EVALUATE_URL", "")
VOICE_ANALYZER_URL = (
    os.environ.get("VOICE_ANALYZER_URL")
    or re.sub(r"/api/evaluate/?$", "", _LEGACY_EVALUATE_URL)
    or "http://127.0.0.1:8001"
).rstrip("/")
EVALUATE_URL = f"{VOICE_ANALYZER_URL}/api/evaluate"
EVALUATE_API_KEY = os.environ.get("VOICE_ANALYZER_API_KEY", "")
ANALYZE_REFERENCE_URL = os.environ.get(
    "VOICE_ANALYZER_ANALYZE_REFERENCE_URL", f"{VOICE_ANALYZER_URL}/api/analyze-reference"
)
VOICE_ANALYZER_TIMEOUT = 120  # seconds


def _stress_words_ipa(value):
    """The stress words' IPA as the analyzer takes it (display only: each stress word's
    "syllabified" in its reply is made from it): text such as "accept: əkˈsept, apology: əˈpɒlədʒi",
    or a JSON object {"accept": "əkˈsept"} (sent as JSON text). Blank when not given."""
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return str(value).strip() if value is not None else ""

def _helper_words(value):
    """The teacher's Helper Words, sent as JSON text {"have": "vờ"} (or a dict): {word in lower
    case: helper word}, without blanks. {} when missing or not valid JSON."""
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip() else {}
        except ValueError:
            value = {}
    if not isinstance(value, dict):
        return {}
    return {str(k).strip().lower(): str(v).strip() for k, v in value.items() if str(k).strip() and str(v).strip()}


# spaCy's part of speech -> the label VietDictionary's code rules understand. Only noun and verb
# change a code (e.g. record: noun rớ-kồ(r)đ, verb rờ-kố(r)đ); AUX is a helping verb (has, is,
# will). Every other tag is made without a part of speech.
_SPACY_POS = {"VERB": "verb", "AUX": "verb", "NOUN": "noun"}


def _word_tags(sentence, matches):
    """spaCy's part-of-speech tag (e.g. "VERB") of each regex word match of the sentence: the tag
    of the spaCy token the word starts in (so "wasn't", split by spaCy into was + n't, gets
    was's AUX). None for a word spaCy didn't tag, or for every word if spaCy fails."""
    try:
        from api.nlp import get_nlp
        doc = get_nlp()(sentence)
    except Exception as e:  # display only: without spaCy, every word without a part of speech
        print("shadowing: spaCy failed, codes made without a part of speech:", e)
        return [None] * len(matches)
    tags = []
    for m in matches:
        tag = next((t.pos_ for t in doc if t.idx <= m.start() < t.idx + len(t)), None)
        tags.append(tag)
    return tags


# spaCy's tag -> how the dictionary labels that part of speech: English names (noun, verb, ...)
# and the Vietnamese dictionary's (danh từ, động từ, ...; matched by their start, so "danh từ, số
# nhiều ..." is a noun). Used to pick, among a word's dictionary entries, the one for its use in
# the sentence.
_DICT_LABELS = {
    "VERB": ("verb", "động từ"),
    "AUX": ("verb", "động từ"),
    "NOUN": ("noun", "danh từ"),
    "PROPN": ("noun", "danh từ"),
    "ADJ": ("adjective", "tính từ"),
    "ADV": ("adverb", "phó từ"),
    "ADP": ("preposition", "giới từ"),
    "CCONJ": ("conjunction", "liên từ"),
    "SCONJ": ("conjunction", "liên từ"),
    "PRON": ("pronoun", "đại từ"),
    "DET": ("article", "determiner", "mạo từ", "tính từ chỉ định", "đại từ chỉ định", "tính từ sở hữu"),
}


def _first_code(saved):
    """The first alternative of a saved viet_pron_code (a JSON array such as '["ờ"]', or plain
    text), or None when there's none."""
    if not saved:
        return None
    try:
        value = json.loads(saved)
    except ValueError:
        value = saved
    if isinstance(value, list):
        value = next((v for v in value if isinstance(v, str) and v.strip()), None)
    return value.strip() if isinstance(value, str) and value.strip() else None


def _dictionary_codes(words):
    """The saved viet_pron_code (American/flapped form) of each of WORDS (lower case) found in the
    dictionary: {word: [(part-of-speech label in lower case, code), ...]}, the Vietnamese
    dictionary's entries first, then Longman's. Entries without a code are left out. One
    VietDictionary request; raises english.vietdict.VietDictUnavailable."""
    from english.vietdict import VietDictUnavailable, call

    if not words:
        return {}
    status, answer = call("POST", "/v1/saved-codes", {"words": list(words)})
    if status != 200:
        raise VietDictUnavailable(f"VietDictionary saved codes: {status} {answer}")
    rows = answer["rows"]
    found = {}
    for head, source, name, saved, _id in sorted(rows, key=lambda r: (r[1] != VIET_DICT_SOURCE, r[4])):
        code = _first_code(saved)
        if code:
            found.setdefault(head.lower(), []).append(((name or "").strip().lower(), code))
    return found


def _pick_entry(entries, tag):
    """The code of the dictionary entry for spaCy's TAG among ENTRIES [(label, code), ...]: the
    first whose label is that part of speech, else the word's first entry (most words have the
    same code for every part of speech)."""
    labels = _DICT_LABELS.get(tag, ())
    for label, code in entries:
        if any(label == l or label.startswith(l) for l in labels):
            return code
    return entries[0][1]


VIET_DICT_SOURCE = "ho-ngoc-duc-stardict"


def _sentence_viet_words(sentence):
    """The Vietnamese pronunciation code of every word of the sentence, ONE PER WORD POSITION, in
    order: [{"word": "a", "pos": "DET", "code": "ờ", "from": "dictionary"}, ...]. Words are
    the sentence's runs of letters and apostrophes ([A-Za-z']+), as TargetedSentence finds them,
    so the n-th entry is the n-th word on the students' screen.

    spaCy gives each word's part of speech from the context. Then:
      - a word IN THE DICTIONARY shows its saved viet_pron_code (the first alternative of the
        American/flapped form) exactly as stored, so hand edits show up: the entry for that
        part of speech (record as a verb -> the verb entry), else the word's first entry.
        "from": "dictionary".
      - any other word gets a code made on the fly by VietDictionary (english/vietdict.py; the
        SIMPLIFIED version) for that part of speech (only noun and verb change a code), all in one
        request. "from": "generated".
    "code" is None for a word in neither, or when VietDictionary can't be reached (display only:
    a failure never stops sending)."""
    from english.vietdict import VietDictUnavailable, lookup

    sentence = (sentence or "")[:1000]
    matches = list(re.finditer(r"[A-Za-z']+", sentence))
    tags = _word_tags(sentence, matches)
    words = list(dict.fromkeys(m.group().lower().strip("'") for m in matches))
    try:
        saved = _dictionary_codes([w for w in words if w])
    except Exception as e:  # display only: without the dictionary, every code made on the fly
        print("shadowing: dictionary lookup for Vietnamese codes failed:", e)
        saved = {}

    # (word, part of speech) -> generated code (the first alternative), each asked for once
    needed = list(dict.fromkeys(
        (m.group().lower().strip("'"), _SPACY_POS.get(tag)) for m, tag in zip(matches, tags)
        if m.group().lower().strip("'") and m.group().lower().strip("'") not in saved
    ))
    made = {}
    if needed:
        try:
            for key, item in zip(needed, lookup(needed, ["viet"])):
                made[key] = next((c for c in item["viet"] if c), None)
        except VietDictUnavailable as e:  # display only: never fail sending over it
            print("shadowing: no Vietnamese codes made:", e)
    out = []
    for m, tag in zip(matches, tags):
        w = m.group().lower().strip("'")
        if w in saved:
            out.append({"word": m.group(), "pos": tag, "code": _pick_entry(saved[w], tag), "from": "dictionary"})
            continue
        out.append({"word": m.group(), "pos": tag, "code": made.get((w, _SPACY_POS.get(tag))), "from": "generated"})
    return out


def _all_codes(saved):
    """Every alternative of a saved code (a JSON array, or plain text), without blanks."""
    if not saved:
        return []
    try:
        value = json.loads(saved)
    except ValueError:
        value = saved
    return [v.strip() for v in (value if isinstance(value, list) else [value]) if isinstance(v, str) and v.strip()]


def _viet_options(sentence):
    """For the teacher's choice before sending: _sentence_viet_words(sentence), each word also with
    "options", every code it could have: [{"code", "kind", "pos"}, ...], without repeats. The first
    is the word's "code", which the students get unless the teacher picks another. kind: "main" (the
    flapped T form), "clear_t" or "alternative" (typed by the teacher in the dictionary). pos: the
    part of speech of the dictionary entry it's from (None for a code made on the fly)."""
    from english.vietdict import VietDictUnavailable, call, lookup

    words = _sentence_viet_words(sentence)
    keys = [w["word"].lower().strip("'") for w in words]
    entries = {}  # word -> [(label, [(kind, codes), ...]), ...], in _dictionary_codes' order
    in_dictionary = list(dict.fromkeys(k for k, w in zip(keys, words) if w["from"] == "dictionary"))
    made = {}  # (word, part of speech) -> [(kind, codes), ...]
    needed = list(dict.fromkeys(
        (k, _SPACY_POS.get(w["pos"])) for k, w in zip(keys, words) if w["from"] == "generated" and w["code"]
    ))
    try:
        if in_dictionary:
            status, answer = call("POST", "/v1/saved-codes", {"words": in_dictionary, "all_forms": True})
            if status != 200:
                raise VietDictUnavailable(f"VietDictionary saved codes: {status} {answer}")
            for row in sorted(answer["rows"], key=lambda r: (r[1] != VIET_DICT_SOURCE, r[4])):
                standard, alt, standard_alt = (list(row[5:8]) + [None] * 3)[:3]
                entries.setdefault(row[0].lower(), []).append(((row[2] or "").strip(), [
                    ("main", _all_codes(row[3])), ("clear_t", _all_codes(standard)),
                    ("alternative", _all_codes(alt) + _all_codes(standard_alt)),
                ]))
        if needed:
            for key, item in zip(needed, lookup(needed, ["viet", "viet_standard"])):
                made[key] = [("main", item["viet"]), ("clear_t", item["viet_standard"])]
    except VietDictUnavailable as e:  # the words keep the one code they have
        print("shadowing: no other Vietnamese codes:", e)

    for key, word in zip(keys, words):
        if word["from"] == "dictionary":
            labels = _DICT_LABELS.get(word["pos"], ())
            # The entries for the word's use in this sentence first.
            found = sorted(entries.get(key, []), key=lambda e: not any(e[0].lower().startswith(l) for l in labels))
        else:
            found = [(None, made.get((key, _SPACY_POS.get(word["pos"])), []))]
        options = {}
        for label, forms in found:
            for kind, codes in forms:
                for code in codes:
                    options.setdefault(code, {"code": code, "kind": kind, "pos": label})
        default = word["code"]
        word["options"] = [] if not default else [
            options.pop(default, {"code": default, "kind": "main", "pos": None}), *options.values()
        ]
    return words


def _chosen_viet_codes(value):
    """The codes the teacher picked for the sentence's words, sent as JSON text
    [{"index": 1, "word": "it", "code": "ịt"}, ...] (or a list): index is the word's place in
    _sentence_viet_words. Anything malformed is left out."""
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip() else []
        except ValueError:
            value = []
    chosen = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        index, word, code = item.get("index"), item.get("word"), item.get("code")
        if type(index) is int and isinstance(word, str) and isinstance(code, str) and code.strip():
            chosen.append({"index": index, "word": word, "code": code.strip()[:255]})
    return chosen


def _with_chosen_codes(words, chosen):
    """_sentence_viet_words' list with the teacher's picked codes ("from": "teacher"). A pick whose
    word isn't at that place in the sentence is ignored."""
    words = [dict(w) for w in words]
    for pick in chosen or []:
        i = pick["index"]
        if 0 <= i < len(words) and words[i]["word"].lower() == pick["word"].lower():
            words[i].update({"code": pick["code"], "from": "teacher"})
    return words


@api_view(["POST"])
def shadowing_viet_options(request):
    """Teacher only. {sentence}: {"words": _viet_options}, the Vietnamese codes to pick from for each
    word before sending (shadowing_send's viet_codes)."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    return JsonResponse({"words": _viet_options(_clean_sentence(str(request.data.get("sentence") or "")))})


def _sentence_viet(words):
    """The older form of the codes, one per spelling: {word in lower case: code} from
    _sentence_viet_words' list (a word's first code when it appears twice). Still sent for a
    student page that doesn't read sentence_viet_words yet."""
    codes = {}
    for item in words:
        key = item["word"].lower().strip("'")
        if key and item["code"] and key not in codes:
            codes[key] = item["code"]
    return codes


def _word_list(text):
    """The words of a teacher's word field ("apology, photography" or "is a"), lower case, each
    once, parsed as VoiceAnalyzer_Claude does (letters and apostrophes)."""
    words = []
    for w in re.findall(r"[A-Za-z']+", text or ""):
        if w.lower() not in words:
            words.append(w.lower())
    return words


def _clean_sentence(text):
    """The sentence without TTS markup such as ElevenLabs' <break time="0.4s" /> (any <...>
    tag): students see, and are scored on, only the words."""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", text or "")).strip()


EXERCISE_TTL_SECONDS = 24 * 60 * 60
LATEST_KEY = "shadowing:latest"  # id of the most recently sent exercise
# The reference audio of each exercise sent to the students: <prefix><shadowing_id>.mp3. An S3
# lifecycle rule clears this folder after 30 days, as the students' recordings made from it.
REFERENCE_SENTENCES_PREFIX = f"{settings.SHADOWING_S3_ROOT}audios/shadowing_reference_sentences/"  # dev/audios/... locally


def _exercise_key(shadowing_id):
    return f"shadowing:{shadowing_id}"


def _results_key(shadowing_id):
    return f"shadowing:{shadowing_id}:results"  # hash: user_name -> latest result (JSON)


def _s3():
    return boto3.client(
        "s3",
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
        region_name=settings.AWS_S3_REGION_NAME,
    )


def _ratio(value, default):
    """A pitch threshold (share of the reference's movement), clamped to 0.1-1."""
    try:
        return max(0.1, min(1.0, float(value)))
    except (TypeError, ValueError):
        return default


def _load_exercise(shadowing_id):
    raw = settings.R_CONN.get(_exercise_key(shadowing_id)) if shadowing_id else None
    return json.loads(raw) if raw else None


def _tts_from(data):
    """How the reference was made, from the form fields tts_provider, tts_voice, tts_speed (the
    speed sent to the TTS engine; blank when SSML set it) and tts_ssml_rate (the SSML's
    <prosody rate>, if any)."""
    try:
        speed = float(data.get("tts_speed")) if data.get("tts_speed") not in (None, "") else None
    except (TypeError, ValueError):
        speed = None
    return {
        "provider": data.get("tts_provider") or None,  # e.g. "ElevenLabs"
        "voice": data.get("tts_voice") or None,        # e.g. "Matilda"
        "speed": speed,                                # e.g. 0.7
        "ssml_rate": data.get("tts_ssml_rate") or None,  # e.g. "slow"
    }


def _options_from(data):
    """The teacher's scoring options from a request's form fields."""
    return {
        "targeted_words": (data.get("targeted_words") or "").strip(),
        # Display only: {targeted word: helper word}, shown to the students under that word's link
        # (e.g. {"have": "vờ"}).
        "helper_words": _helper_words(data.get("helper_words")),
        "strict_connected_speech": str(data.get("strict_connected_speech", "true")).lower() == "true",
        "fall_match_ratio": _ratio(data.get("fall_match_ratio"), 0.75),
        "rise_match_ratio": _ratio(data.get("rise_match_ratio"), 0.5),
        # No link_tolerance: VoiceAnalyzer's link checker uses fixed limits (a sent one is ignored).
        # Word Syllables Stress Check: the multi-syllable words to check (optional: blank = no stress
        # check, e.g. a sentence that only tests linking)
        # and how much of the reference's stressed/unstressed contrast the student must reach.
        "stress_words": (data.get("stress_words") or "").strip(),
        "stress_contrast_ratio": _ratio(data.get("stress_contrast_ratio"), 0.6),
        # Melody of each stress word: the shape similarity needed for "Same melody" (0.1-0.9).
        "melody_min_similarity": max(0.1, min(0.9, _ratio(data.get("melody_min_similarity"), 0.35))),
        # Which syllable should be stressed: the dictionary's (CMU, the reference audio as fallback,
        # e.g. at the end of a Yes/No question), except for reference_stress_words: the stress
        # words the teacher picked to be checked against the reference voice. stress_source
        # "reference" (every word from the reference) is only sent by older clients.
        "stress_source": "reference" if data.get("stress_source") == "reference" else "dictionary",
        "reference_stress_words": _reference_stress_words(data),
        # Display only: the only words whose Vietnamese pronunciation code the students see
        # ("family, record"), as the teacher ticked them (stress words and linked pairs start
        # ticked). Missing (older clients): the student view shows linked pairs' and stress words'.
        "viet_words": ", ".join(_word_list(data.get("viet_words"))) if "viet_words" in data else None,
        # The Vietnamese codes the teacher picked instead of the words' usual ones.
        "viet_codes": _chosen_viet_codes(data.get("viet_codes")),
        # The stress words' IPA (optional, display only): see _stress_words_ipa.
        "stress_words_ipa": _stress_words_ipa(data.get("stress_words_ipa")),
    }


def _reference_stress_words(data):
    """The stress words to check against the reference voice ("record, present"): the
    reference_stress_words field, keeping only words that are among the stress words."""
    stress = set(_word_list(data.get("stress_words")))
    return ", ".join(w for w in _word_list(data.get("reference_stress_words")) if w in stress)


def _stress_viet_codes(sentence, stress_words, chosen=None):
    """The Vietnamese pronunciation code of each stress word, for VoiceAnalyzer's results (display
    only; it makes none itself): Django's, as the students see it under the sentence
    (_sentence_viet_words: the dictionary's saved code, else one made on the fly; a word's first
    place in the sentence decides its part of speech). Codes teachers typed in older questions
    (their saved stress_words_viet) are ignored; the ones picked for this exercise (chosen, its
    viet_codes option) are used.
    Returns (JSON text {word: code} for stress_words_viet, or "", {word: "dictionary" |
    "generated" | "teacher"}). A word with no code is left out."""
    words = _word_list(stress_words)
    if not words:
        return "", {}
    codes, sources = {}, {}
    for item in _with_chosen_codes(_sentence_viet_words(sentence), chosen):
        key = item["word"].lower().strip("'")
        if key in words and key not in codes and item["code"]:
            codes[key], sources[key] = item["code"], item["from"]
    return (json.dumps(codes, ensure_ascii=False) if codes else ""), sources


def _set_viet_sources(words, sources):
    """Each stress word's viet_source in an analyzer reply: where Django's code came from
    (_stress_viet_codes): VoiceAnalyzer only knows it was sent one."""
    for w in words or []:
        syllabified = w.get("syllabified")
        key = re.sub(r"[^A-Za-z']", "", str(w.get("word", ""))).lower().strip("'")
        if isinstance(syllabified, dict) and syllabified.get("viet") and key in sources:
            syllabified["viet_source"] = sources[key]


def _evaluate(sentence, options, reference_bytes, reference_name, recorded_bytes):
    """Scores a recording against the reference with VoiceAnalyzer_Claude. reference_bytes None:
    no reference (a connected-speech-only exercise; the analyzer accepts that).
    Returns (evaluation, None), or (None, a JsonResponse with the error)."""
    content_type = "audio/wav" if reference_name.endswith(".wav") else "audio/mpeg"
    viet_codes, viet_sources = _stress_viet_codes(
        sentence, options.get("stress_words", ""), options.get("viet_codes"))
    try:
        res = requests.post(
            EVALUATE_URL,
            data={
                "spoken_text": sentence,
                "targeted_words": options["targeted_words"],
                "strict_connected_speech": "true" if options["strict_connected_speech"] else "false",
                "fall_match_ratio": str(options["fall_match_ratio"]),
                "rise_match_ratio": str(options["rise_match_ratio"]),
                "stress_words": options.get("stress_words", ""),
                "stress_contrast_ratio": str(options.get("stress_contrast_ratio", 0.6)),
                "melody_min_similarity": str(options.get("melody_min_similarity", 0.35)),
                "stress_source": options.get("stress_source", "dictionary"),
                "reference_stress_words": options.get("reference_stress_words", ""),
                "stress_words_ipa": options.get("stress_words_ipa", ""),
                # The stress words' codes: VoiceAnalyzer shows them, it doesn't make any.
                "stress_words_viet": viet_codes,
            },
            files={
                **({"reference_file": (reference_name, reference_bytes, content_type)}
                   if reference_bytes is not None else {}),
                "recorded_file": ("recording.wav", recorded_bytes, "audio/wav"),
            },
            headers={"X-API-Key": EVALUATE_API_KEY} if EVALUATE_API_KEY else {},
            timeout=VOICE_ANALYZER_TIMEOUT,
        )
    except requests.RequestException as e:
        print(f"shadowing: can't reach VoiceAnalyzer_Claude at {VOICE_ANALYZER_URL}:", e)
        return None, JsonResponse({"error": "Can't reach the voice assessment server."}, status=502)

    try:
        evaluation = res.json()
    except ValueError:
        evaluation = None
    if not res.ok or evaluation is None:
        # FastAPI: {detail: "..."}, or a list of problems for a rejected request.
        detail = (evaluation or {}).get("detail") if isinstance(evaluation, dict) else None
        if isinstance(detail, list):
            detail = "; ".join(str(d.get("msg", d)) for d in detail)
        return None, JsonResponse(
            {"error": detail or f"The voice assessment failed ({res.status_code})."}, status=502
        )
    _add_hyphenation(evaluation)
    _set_viet_sources(((evaluation or {}).get("word_stress_check") or {}).get("words"), viet_sources)
    return evaluation, None


def _corrected_hyphenations(words):
    """{word: its corrected hyphenation} from VietDictionary in one request (the Moby list, else
    pyphen corrected to cmudict's syllable count; "pres-ent / pre-sent" for two variants).
    Raises english.vietdict.VietDictUnavailable."""
    from english.vietdict import lookup

    words = list(dict.fromkeys(w for w in words if w))
    return {item["word"]: item["corrected_hyphenation"]
            for item in (lookup([(w, None) for w in words], ["corrected_hyphenation"]) if words else [])}


def _hyphenated_syllables(hyphenated, syllable_count, stressed):
    """A word's syllable split (its corrected hyphenation, _corrected_hyphenations) as a list,
    e.g. ["dad", "dy"], or None when it doesn't have as many parts as the analyzer found
    syllables. Of two variants (noun/verb, e.g. "pres-ent / pre-sent"), a 1st-syllable stress
    picks the closed one."""
    variants = [v.strip() for v in (hyphenated or "").split(" / ")]
    fitting = [v.lower().split("-") for v in variants if v and len(v.split("-")) == syllable_count]
    if not fitting:
        return None
    if len(fitting) > 1 and stressed is not None:
        closed = [p for p in fitting if p[0] and p[0][-1].lower() not in "aeiouy"]
        opened = [p for p in fitting if p not in closed]
        fitting = (closed if stressed == 1 else opened) or fitting
    return fitting[0]


def _hyphenate_words(words):
    """Adds "hyphenated" (the syllables as spelled, e.g. ["bas", "ket", "ball"], or None) to each
    stress word of an analyzer reply, for the result tables. Same rules as the p2p server's
    addHyphenation: the word's letters only, as many parts as the syllables found. One
    VietDictionary request for all of them; when it can't be reached they're all None."""
    words = words or []
    keys = [re.sub(r"[^A-Za-z']", "", str(w.get("word", ""))).lower() for w in words]
    try:
        hyphenations = _corrected_hyphenations(keys)
    except Exception as e:  # never let the dictionary break a result
        print("shadowing: no hyphenation:", e)
        hyphenations = {}
    for w, word in zip(words, keys):
        pattern = (w.get("expected_pattern") or w.get("reference_pattern") or w.get("recorded_pattern") or "").split()
        count = w.get("syllable_count") or len(pattern)
        try:
            w["hyphenated"] = (
                _hyphenated_syllables(
                    hyphenations.get(word), count,
                    w.get("expected_stressed_syllable") or w.get("reference_stressed_syllable"),
                )
                if word and count and count > 1 else None
            )
        except Exception as e:  # never let the dictionary break a result
            print("shadowing: hyphenation failed for", w.get("word"), e)
            w["hyphenated"] = None


def _add_hyphenation(evaluation):
    """_hyphenate_words for the Word Syllables Stress Check of an evaluation."""
    _hyphenate_words(((evaluation or {}).get("word_stress_check") or {}).get("words"))


def _reference_optional(data):
    """True when an exercise or test checks connected speech only (targeted words, no stress
    words), so it may be sent or scored without a reference recording: the linking check
    doesn't use the reference voice."""
    return bool(_word_list(data.get("targeted_words"))) and not _word_list(data.get("stress_words"))


NO_REFERENCE_ERROR = (
    "A reference recording is required (it can be left out only when the exercise checks "
    "connected speech only: targeted words and no stress words)."
)


@api_view(["POST"])
def shadowing_send(request):
    """Teacher only. Multipart: reference_file (the TTS MP3), sentence, voice (label, for display),
    tts_provider / tts_voice / tts_speed / tts_ssml_rate (kept as "tts"),
    targeted_words, strict_connected_speech ("true"/"false"), fall_match_ratio, rise_match_ratio,
    stress_words, stress_contrast_ratio, melody_min_similarity, reference_stress_words (the stress
    words checked against the reference voice; the others use the dictionary), stress_source
    (older clients).
    viet_codes (optional): the Vietnamese codes picked for words of the sentence, instead of their
    usual ones (_chosen_viet_codes; the choices come from shadowing_viet_options).
    Saves the reference to S3 and the exercise to Redis, then announces it to the students.
    reference_file may be left out for a connected-speech-only exercise (targeted words, no
    stress words): the linking check doesn't use the reference voice. The exercise then has
    s3_key "" and the students get audio_url null (nothing to listen to).
    mode: "shadowing" (default: the students hear the reference, then repeat) or "speaking" (Send
    For Speaking: the same exercise, but the students get audio_url null, so no Play button, and
    no Vietnamese pronunciation code or linking hints, and say the sentence on their own; the
    reference and targeted words are still kept for scoring).
    no_assessment ("true"): the teacher scores the students by ear. The students get no Get Score
    button (no_assessment true in the prompt): Submit hands the recording straight in
    (shadowing_submit, no take_token) and the teacher gets it without an evaluation. No reference
    and no scoring options are needed then.
    Returns {shadowing_id, audio_url}."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    mode = "speaking" if request.data.get("mode") == "speaking" else "shadowing"
    no_assessment = str(request.data.get("no_assessment", "")).lower() == "true"
    reference = request.FILES.get("reference_file")
    sentence = _clean_sentence(request.data.get("sentence"))
    if not sentence:
        return JsonResponse({"error": "The sentence is required."}, status=400)
    if not reference and not no_assessment and not _reference_optional(request.data):
        return JsonResponse({"error": NO_REFERENCE_ERROR}, status=400)

    shadowing_id = uuid.uuid4().hex[:12]
    s3_key = ""
    if reference:
        s3_key = f"{REFERENCE_SENTENCES_PREFIX}{shadowing_id}.mp3"
        reference.seek(0)
        _s3().put_object(
            Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=s3_key, Body=reference, ContentType="audio/mpeg"
        )

    exercise = {
        "shadowing_id": shadowing_id,
        "sentence": sentence,
        "voice": request.data.get("voice", ""),
        "tts": _tts_from(request.data),
        "s3_key": s3_key,
        "sent_at": timezone.now().isoformat(),
        "mode": mode,
        "no_assessment": no_assessment,
        "options": _options_from(request.data),
    }
    settings.R_CONN.set(_exercise_key(shadowing_id), json.dumps(exercise), ex=EXERCISE_TTL_SECONDS)
    settings.R_CONN.set(LATEST_KEY, shadowing_id, ex=EXERCISE_TTL_SECONDS)

    audio_url = get_s3_audio_url(s3_key) if s3_key else None
    # Speaking: the students say the sentence unaided, so no help is sent either: no Vietnamese
    # pronunciation code and no linking hints (the arches and helper words). The exercise's
    # options above still hold the targeted words, so the linking is scored as usual.
    speaking = mode == "speaking"
    viet_words = [] if speaking else _with_chosen_codes(
        _sentence_viet_words(sentence), exercise["options"]["viet_codes"])
    settings.R_CONN.publish("notifications", json.dumps({
        "message_type": "shadowing_prompt",
        "user_name": request.user.username,
        "content": {
            "shadowing_id": shadowing_id,
            "sentence": sentence,
            "mode": mode,
            # The teacher scores by ear: no Get Score, Submit sends the recording as it is.
            "no_assessment": no_assessment,
            # Speaking: nothing to listen to (the reference only serves the scoring).
            "audio_url": None if speaking else audio_url,
            # So the students know before recording which words are checked: the stress words
            # (melody) and the targeted words, each of which should link to the next word.
            "stress_words": _word_list(exercise["options"]["stress_words"]),
            "connected_words": [] if speaking else _word_list(exercise["options"]["targeted_words"]),
            "helper_words": {} if speaking else exercise["options"]["helper_words"],
            # The Vietnamese pronunciation code of every word of the sentence, one per word
            # position (the part of speech from spaCy), and the older one-per-spelling form.
            "sentence_viet_words": viet_words,
            "sentence_viet": {} if speaking else _sentence_viet(viet_words),
            # The only words to show those codes under (lower case); null = linked pairs and stress
            # words (older teacher panels, which don't send the choice).
            "viet_words": [] if speaking else (
                None if exercise["options"].get("viet_words") is None
                else _word_list(exercise["options"]["viet_words"])
            ),
        },
    }))
    return JsonResponse({"shadowing_id": shadowing_id, "audio_url": audio_url})


# A take scored by shadowing_assess (Get Score) waits this long for the student to hand it in
# (shadowing_submit), under a one-time token.
SCORED_TAKE_TTL_SECONDS = 60 * 60


def _scored_take_key(token):
    return f"shadowing:scored:{token}"


@api_view(["POST"])
def shadowing_assess(request):
    """A student's Get Score. Multipart: shadowing_id, recorded_file (16 kHz mono WAV).
    Sends the exercise's reference and this recording to VoiceAnalyzer_Claude with the teacher's
    options and returns VoiceAnalyzer_Claude's full reply to the student, plus take_token. Nothing
    is kept for the teacher yet: the student hands the take in with shadowing_submit (the token and
    the same recording), so the score the teacher sees is the one computed here."""
    exercise = _load_exercise(request.data.get("shadowing_id"))
    if exercise is None:
        return JsonResponse({"error": "This shadowing exercise has expired."}, status=404)
    if exercise.get("no_assessment"):
        return JsonResponse({"error": "Your teacher scores this one: just submit your recording."}, status=400)
    recorded = request.FILES.get("recorded_file")
    if not recorded:
        return JsonResponse({"error": "No recording was sent."}, status=400)

    # No reference for a connected-speech-only exercise (s3_key "").
    reference_bytes = (
        _s3().get_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=exercise["s3_key"])["Body"].read()
        if exercise.get("s3_key") else None
    )
    recorded_bytes = recorded.read()
    evaluation, error = _evaluate(
        exercise["sentence"], exercise["options"], reference_bytes, "reference.mp3", recorded_bytes
    )
    if error:
        return error

    token = uuid.uuid4().hex
    settings.R_CONN.set(_scored_take_key(token), json.dumps({
        "user_name": request.user.username,
        "shadowing_id": exercise["shadowing_id"],
        "recording_sha256": hashlib.sha256(recorded_bytes).hexdigest(),
        "evaluation": evaluation,
    }), ex=SCORED_TAKE_TTL_SECONDS)
    return JsonResponse({**evaluation, "take_token": token})


@api_view(["POST"])
def shadowing_submit(request):
    """A student hands in a take scored by shadowing_assess. Multipart: shadowing_id, take_token
    (from shadowing_assess), recorded_file (the same recording). Keeps the take (S3 + the
    students_shadowing row, see _save_take) and the result for the teacher (Redis), relays it to
    them ("shadowing_result") and returns {attempt}. Each token hands in once.
    A no_assessment exercise (see shadowing_send) takes no take_token: the recording is kept and
    relayed as it is, with evaluation null (the row's evaluation is {}).
    openai_transcription (optional): the student's page's own transcription of the take (OpenAI,
    /api/speech-to-text/), passed on to the teacher in the result as it is (display only)."""
    exercise = _load_exercise(request.data.get("shadowing_id"))
    if exercise is None:
        return JsonResponse({"error": "This shadowing exercise has expired."}, status=404)
    recorded = request.FILES.get("recorded_file")
    if not recorded:
        return JsonResponse({"error": "No recording was sent."}, status=400)
    user_name = request.user.username
    recorded_bytes = recorded.read()
    if exercise.get("no_assessment"):
        evaluation = None  # the teacher scores it by ear
    else:
        token = str(request.data.get("take_token") or "")
        raw = settings.R_CONN.get(_scored_take_key(token)) if re.fullmatch(r"[0-9a-f]{32}", token) else None
        scored = json.loads(raw) if raw else None
        if not scored or scored["user_name"] != user_name or scored["shadowing_id"] != exercise["shadowing_id"]:
            return JsonResponse({"error": "Get your score first (or it was already submitted)."}, status=400)
        if hashlib.sha256(recorded_bytes).hexdigest() != scored["recording_sha256"]:
            return JsonResponse({"error": "That isn't the recording you got the score for."}, status=400)
        settings.R_CONN.delete(_scored_take_key(token))
        evaluation = scored["evaluation"]

    results_key = _results_key(exercise["shadowing_id"])
    previous = settings.R_CONN.hget(results_key, user_name)
    redis_attempt = json.loads(previous)["attempt"] if previous else 0
    openai_transcription = str(request.data.get("openai_transcription") or "").strip()[:1000]
    take = _save_take(request.user, exercise, evaluation or {}, recorded_bytes, redis_attempt, openai_transcription)
    result = {
        "user_name": user_name,
        "shadowing_id": exercise["shadowing_id"],
        "attempt": take["attempt"],
        # The students_shadowing row, for the teacher to play the recording
        # (/api/shadowing/take_recording/<take_id>/); None if it couldn't be kept.
        "take_id": take["id"] if take["recording_s3_key"] else None,
        "at": timezone.now().isoformat(),
        "evaluation": evaluation,
        # The student page's OpenAI transcription, shown to the teacher on its own line.
        "openai_transcription": openai_transcription or None,
    }
    settings.R_CONN.hset(results_key, user_name, json.dumps(result))
    settings.R_CONN.expire(results_key, EXERCISE_TTL_SECONDS)
    settings.R_CONN.publish("notifications", json.dumps({
        "message_type": "shadowing_result",  # ws-server sends this to the teacher only
        "user_name": user_name,
        "content": result,
    }))
    return JsonResponse({"attempt": take["attempt"]})


STUDENT_RECORDINGS_PREFIX = f"{settings.SHADOWING_S3_ROOT}audios/live_students_shadowing_recordings/"  # dev/... locally


def _link_assessment(evaluation):
    """The linking result of a take as text, for StudentShadowing.words_link_assessment: the
    summary ("1 / 2 targeted links linked"), then each targeted pair with its verdict and, when
    missed, the reason. "" when linking wasn't checked."""
    summary = evaluation.get("summary") or {}
    if summary.get("strict_connected_speech") is False:
        return ""
    pron = evaluation.get("stage4_pronunciation") or {}
    lines = []
    head = summary.get("connected_speech_summary") or pron.get("connected_speech_summary")
    if head and head != "Not checked":
        lines.append(str(head))
    for link in pron.get("recorded_links") or []:
        pair = link.get("pair") or f"{link.get('from_word')}_{link.get('to_word')}"
        if link.get("is_linked"):
            lines.append(f"{pair}: linked")
        else:
            reason = link.get("feedback")
            lines.append(f"{pair}: not linked" + (f" ({reason})" if reason else ""))
    return "\n".join(lines)


def _save_take(user, exercise, evaluation, recorded_bytes, redis_attempt, openai_transcription=""):
    """Keeps a student's take: the recording in S3 under STUDENT_RECORDINGS_PREFIX and a row in
    students_shadowing (StudentShadowing). attempt = 1, 2, 3... per student and exercise, one more
    than the highest kept in the database or in Redis. A failed upload or save is logged and
    doesn't stop the student getting their result. Returns {attempt, recording_s3_key, id}."""
    from django.db import IntegrityError, transaction
    from django.db.models import Max

    from .models import StudentShadowing

    shadowing_id = exercise["shadowing_id"]
    summary = evaluation.get("summary") or {}
    stress_check = evaluation.get("word_stress_check") or {}
    safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", user.username) or "student"
    for _ in range(3):  # two takes sent at once could pick the same number: retry
        last = StudentShadowing.objects.filter(
            user_name=user.username, shadowing_id=shadowing_id
        ).aggregate(m=Max("attempt"))["m"] or 0
        attempt = max(last, redis_attempt) + 1
        s3_key = f"{STUDENT_RECORDINGS_PREFIX}{shadowing_id}/{safe_name}_attempt{attempt}.wav"
        try:
            with transaction.atomic():
                row = StudentShadowing.objects.create(
                    student=user,
                    user_name=user.username,
                    shadowing_id=shadowing_id,
                    sentence=exercise.get("sentence", ""),
                    # Exercises sent before the mode existed were all Shadowing.
                    mode=exercise.get("mode") or "shadowing",
                    attempt=attempt,
                    recording_s3_key=s3_key,
                    reference_s3_key=exercise.get("s3_key", ""),
                    overall_score_pct=summary.get("overall_score_pct"),
                    pronunciation_score_pct=summary.get("pronunciation_score_pct"),
                    stress_match_pct=summary.get("stress_match_pct"),
                    # None since VoiceAnalyzer stopped scoring word stress (the patterns are
                    # still in evaluation); filled on takes scored before that.
                    word_stress_score_pct=stress_check.get("score_pct"),
                    melody_score_pct=stress_check.get("pitch_direction_score_pct"),
                    words_link_assessment=_link_assessment(evaluation),
                    openai_transcription=openai_transcription or "",
                    options=exercise.get("options") or {},
                    evaluation=evaluation,
                )
        except IntegrityError:
            continue
        except Exception as e:
            print("shadowing: saving the take failed for", user.username, e)
            return {"attempt": attempt, "recording_s3_key": "", "id": None}
        break
    else:
        print("shadowing: couldn't number the take for", user.username)
        return {"attempt": redis_attempt + 1, "recording_s3_key": "", "id": None}

    try:
        _s3().put_object(
            Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=s3_key, Body=recorded_bytes, ContentType="audio/wav"
        )
    except Exception as e:
        print("shadowing: uploading the recording failed for", user.username, e)
        StudentShadowing.objects.filter(pk=row.pk).update(recording_s3_key="")
        s3_key = ""
    if s3_key:
        # The take as scored, next to the recording (<user>_attempt<n>.json), so it can be rescored
        # from S3 alone (manage.py check_verdicts), like the quiz takes. A failed upload is logged.
        record = {
            "saved_at": row.created_at.isoformat(),
            "recording": s3_key,
            "take_id": row.pk,
            "user_name": user.username,
            "shadowing_id": shadowing_id,
            "attempt": attempt,
            "sentence": row.sentence,
            "mode": row.mode,  # "shadowing" | "speaking" (Normal Speaking): the same folder for both
            "reference_s3_key": row.reference_s3_key,
            "options": row.options,
            "overall_score_pct": row.overall_score_pct,
            "pronunciation_score_pct": row.pronunciation_score_pct,
            "melody_score_pct": row.melody_score_pct,
            "words_link_assessment": row.words_link_assessment,
            "heard_transcript": summary.get("heard_transcript") or "",
            "openai_transcription": row.openai_transcription,
            "evaluation": evaluation,
        }
        try:
            _s3().put_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=record_key(s3_key),
                             Body=json.dumps(record, ensure_ascii=False, indent=2, default=str).encode("utf-8"),
                             ContentType="application/json")
        except Exception as e:
            print("shadowing: uploading the take's record failed for", user.username, e)
    return {"attempt": attempt, "recording_s3_key": s3_key, "id": row.pk}


# A Speaking question (format 14, or an older Shadowing question, 9) in a quiz: the scored take is
# kept in Redis for this long under a one-time token, which the quiz's submit (check_answer) turns
# into points.
QUESTION_TAKE_TTL_SECONDS = 60 * 60
# Points by melody %: under 50% = 0, 50% to under 70% = 5, 70% and up = 10 (the most).
# Any points (50% or more) count as a correct answer.
QUESTION_POINT_BANDS = [(70, 10), (50, 5)]  # (lowest %, points), highest first
QUESTION_MAX_POINTS = 10


def _question_points(pct):
    return next((points for lowest, points in QUESTION_POINT_BANDS if pct >= lowest), 0)


def question_take_key(token):
    return f"shadowing_question_take:{token}"


def is_shadowing_question(question):
    """A Speaking question (format 14) with the teacher's "Shadowing" ticked
    (scoring_options.shadowing): the student can play its audio and repeat it. Older Shadowing
    questions are format 9, which is always Shadowing; the teacher app no longer makes new ones."""
    return question.format == 9 or (question.scoring_options or {}).get("shadowing") is True


@api_view(["GET"])
def shadowing_question_viet(request, question_id):
    """The Vietnamese pronunciation codes of a Shadowing question's sentence (see
    is_shadowing_question), for the quiz view to show under the words the teacher ticked
    (scoring_options.viet_words): {sentence_viet_words: [...], sentence_viet: {...}}, as in the live
    exercise's message. A Speaking question without Shadowing gets none: the student says it
    unaided, as in the live Speaking."""
    from .models import Question
    question = Question.objects.filter(pk=question_id).only("content", "format", "scoring_options").first()
    if question is None:
        return JsonResponse({"error": "That question doesn't exist."}, status=404)
    if not is_shadowing_question(question):
        return JsonResponse({"sentence_viet_words": [], "sentence_viet": {}})
    viet_words = _sentence_viet_words(question.content or "")
    return JsonResponse({"sentence_viet_words": viet_words, "sentence_viet": _sentence_viet(viet_words)})


@api_view(["POST"])
def shadowing_assess_question(request):
    """A student's take of a Speaking question (format 14) in a quiz: the student reads the
    sentence, and its audio, if any, is only the reference for the stress words. With Shadowing
    (is_shadowing_question: scoring_options.shadowing, or an older format 9 question) the student
    can also play the audio and repeat it, so the audio is required. Multipart: question_id,
    recorded_file (16 kHz mono WAV). Scores the recording against the question's audio with
    VoiceAnalyzer_Claude and the question's scoring_options, and keeps the points for the quiz's
    submit: points by the melody % (the stress words' melody; the overall % when the melody wasn't
    measured), see QUESTION_POINT_BANDS; correct when it earns any points. The question's own
    score field isn't used (the teacher app doesn't set it), as for the other formats.
    Returns VoiceAnalyzer_Claude's reply plus "question_take": {token (send it as the answer),
    pct, basis ("melody" / "overall"), points, max_points, passed}."""
    from .models import Question

    question = Question.objects.select_related("audio").filter(
        id=request.data.get("question_id"), format__in=[9, 14]
    ).first()
    if question is None:
        return JsonResponse({"error": "This question no longer exists."}, status=404)
    options = question.scoring_options or {}
    if question.audio is None:
        # A Speaking question may have no audio when there are no stress words to compare: the
        # analyzer then scores without a reference.
        if is_shadowing_question(question):
            return JsonResponse({"error": "This question has no audio to repeat."}, status=400)
        if _word_list(options.get("stress_words")):
            return JsonResponse({"error": "This question checks word stress but has no reference audio."}, status=400)
    recorded = request.FILES.get("recorded_file")
    if not recorded:
        return JsonResponse({"error": "No recording was sent."}, status=400)
    sentence = _clean_sentence(question.content)
    reference_bytes = None
    reference_name = "reference.mp3"
    if question.audio is not None:
        if question.audio.s3_key.endswith(".wav"):  # a phonics recording
            reference_name = "reference.wav"
        try:
            reference_bytes = _s3().get_object(
                Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=question.audio.s3_key
            )["Body"].read()
        except Exception as e:
            print("shadowing_assess_question: can't read", question.audio.s3_key, e)
            return JsonResponse({"error": "The question's audio couldn't be read."}, status=502)
    recorded_bytes = recorded.read()
    evaluation, error = _evaluate(
        sentence, _options_from(options), reference_bytes, reference_name, recorded_bytes
    )
    if error:
        return error

    melody = (evaluation.get("word_stress_check") or {}).get("pitch_direction_score_pct")
    overall = (evaluation.get("summary") or {}).get("overall_score_pct")
    pct, basis = (melody, "melody") if melody is not None else (overall, "overall")
    pct = float(pct or 0)
    take = {
        "token": uuid.uuid4().hex,
        "pct": round(pct, 1),
        "basis": basis,
        "points": _question_points(pct),
        "max_points": QUESTION_MAX_POINTS,
        "passed": _question_points(pct) > 0,
    }
    settings.R_CONN.set(
        question_take_key(take["token"]),
        json.dumps({**take, "question_id": question.id, "user_name": request.user.username}),
        ex=QUESTION_TAKE_TTL_SECONDS,
    )
    # Kept for the teacher to judge (teacher app: Quiz Question Recordings → Shadowing Questions
    # Recordings), with the checks the review page shows.
    from .phonics_views import keep_question_take

    stress_check = evaluation.get("word_stress_check") or {}
    keep_question_take(
        STUDENT_SHADOWING_QUESTION_RECORDINGS_PREFIX, request.user, question, recorded_bytes, take,
        pct=take["pct"], basis=take["basis"],
        melody_score_pct=stress_check.get("pitch_direction_score_pct"),
        pronunciation_score_pct=(evaluation.get("summary") or {}).get("pronunciation_score_pct"),
        words_link_assessment=_link_assessment(evaluation),
        heard_transcript=(evaluation.get("summary") or {}).get("heard_transcript") or "",
        reference_s3_key=question.audio.s3_key if question.audio is not None else "",
        evaluation=evaluation,
    )
    return JsonResponse({**evaluation, "question_take": take})


# Every checked take of a Shadowing (9) or Speaking (14) quiz question: <question id>/<time>-<user>-
# <passed|failed>-<id>.wav + .json, and the teacher's verdict next to it (.judgement.json). A 30-day
# S3 rule clears the folder.
STUDENT_SHADOWING_QUESTION_RECORDINGS_PREFIX = (
    f"{settings.SHADOWING_S3_ROOT}audios/student_shadowing_question_recordings/")


@api_view(["GET"])
def shadowing_question_takes(request):
    """Teacher only. The kept takes of Shadowing and Speaking questions: see
    phonics_views.list_question_takes."""
    from .phonics_views import list_question_takes

    return list_question_takes(request, STUDENT_SHADOWING_QUESTION_RECORDINGS_PREFIX)


@api_view(["POST"])
def shadowing_delete_question_takes(request):
    """Teachers only: deletes kept takes of Shadowing / Speaking questions (see phonics_views.delete_takes)."""
    from .phonics_views import delete_takes

    return delete_takes(request, STUDENT_SHADOWING_QUESTION_RECORDINGS_PREFIX)


@api_view(["POST"])
def shadowing_judge_question_take(request):
    """Teacher only. The teacher's verdict on a kept take of a Shadowing / Speaking question, check by
    check, as for a live take (shadowing_judge_take): JSON {key, melody (true / false / null), links:
    [{pair, linked}], comment}. Returns the saved verdict."""
    from .phonics_views import save_judgement

    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    checks, error = _verdict_checks(request.data)
    return error or save_judgement(request, STUDENT_SHADOWING_QUESTION_RECORDINGS_PREFIX, checks)


@api_view(["GET"])
def shadowing_results(request):
    """Teacher only. The latest exercise (or ?shadowing_id=...) and each student's latest result:
    {exercise: {...} | null, results: [...]}. Lets the teacher's panel reload after a refresh."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    exercise = _load_exercise(request.GET.get("shadowing_id") or settings.R_CONN.get(LATEST_KEY))
    if exercise is None:
        return JsonResponse({"exercise": None, "results": []})
    raw = settings.R_CONN.hgetall(_results_key(exercise["shadowing_id"]))
    results = sorted((json.loads(v) for v in raw.values()), key=lambda r: r["user_name"])
    exercise["audio_url"] = get_s3_audio_url(exercise["s3_key"]) if exercise.get("s3_key") else None
    return JsonResponse({"exercise": exercise, "results": results})


@api_view(["POST"])
def shadowing_analyze_reference(request):
    """Teacher only: what VoiceAnalyzer_Claude measures in the reference audio alone (no student
    recording) for the given stress word(s): the stressed syllable, the dictionary's, and the
    melody. Multipart: reference_file, sentence, stress_words, reference_stress_words (the stress
    words checked against the reference voice; the others use the dictionary), stress_source
    ("reference" for every word: older clients; default "dictionary"), stress_words_ipa (optional, display only; a sent stress_words_viet is ignored). Instead of
    reference_file, audio_id names an audio of the library (api.models.Audio, e.g. a Shadowing
    question's audio in the teacher app's question form), read from S3. Nothing is saved; returns VoiceAnalyzer_Claude's
    reply (POST /api/analyze-reference)."""
    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    sentence = _clean_sentence(request.data.get("sentence"))
    if not sentence:
        return JsonResponse({"error": "A reference and the sentence are required."}, status=400)
    reference = request.FILES.get("reference_file")
    if reference:
        name = reference.name or "reference.mp3"
        reference_bytes = reference.read()
    elif request.data.get("audio_id"):
        from .models import Audio
        try:
            audio = Audio.objects.get(pk=int(request.data.get("audio_id")))
        except (Audio.DoesNotExist, TypeError, ValueError):
            return JsonResponse({"error": "That audio doesn't exist."}, status=404)
        try:
            obj = _s3().get_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=audio.s3_key)
            reference_bytes = obj["Body"].read()
        except Exception as e:
            print(f"shadowing: can't read audio {audio.pk} ({audio.s3_key}) from S3:", e)
            return JsonResponse({"error": "Can't read that audio's file from S3."}, status=502)
        name = audio.s3_key.rsplit("/", 1)[-1] or "reference.mp3"
    else:
        return JsonResponse({"error": "A reference and the sentence are required."}, status=400)
    stress_words = (request.data.get("stress_words") or "").strip()
    viet_codes, viet_sources = _stress_viet_codes(sentence, stress_words)
    try:
        res = requests.post(
            ANALYZE_REFERENCE_URL,
            data={
                "spoken_text": sentence,
                "stress_words": stress_words,
                "stress_source": "reference" if request.data.get("stress_source") == "reference" else "dictionary",
                "reference_stress_words": _reference_stress_words(request.data),
                "stress_words_ipa": _stress_words_ipa(request.data.get("stress_words_ipa")),
                "stress_words_viet": viet_codes,
            },
            files={"reference_file": (name, reference_bytes, "audio/wav" if name.endswith(".wav") else "audio/mpeg")},
            headers={"X-API-Key": EVALUATE_API_KEY} if EVALUATE_API_KEY else {},
            timeout=VOICE_ANALYZER_TIMEOUT,
        )
    except requests.RequestException as e:
        print(f"shadowing: can't reach VoiceAnalyzer_Claude at {VOICE_ANALYZER_URL}:", e)
        return JsonResponse({"error": "Can't reach the voice assessment server."}, status=502)
    try:
        analysis = res.json()
    except ValueError:
        analysis = None
    if not res.ok or not isinstance(analysis, dict):
        # FastAPI: {detail: "..."}, or a list of problems for a rejected request.
        detail = analysis.get("detail") if isinstance(analysis, dict) else None
        if isinstance(detail, list):
            detail = "; ".join(str(d.get("msg", d)) for d in detail)
        return JsonResponse(
            {"error": detail or f"Analyzing the reference failed ({res.status_code})."}, status=502
        )
    # The syllables as spelled (["a", "pol", "o", "gy"], or None), as in the assessment results.
    _hyphenate_words(analysis.get("words"))
    _set_viet_sources(analysis.get("words"), viet_sources)
    return JsonResponse(analysis)


# ---- Saved reference sentences: kept audios in the library (english/audio.py) ----------------------------

# The panel saves its provider's full name (PROVIDER_NAME in the teacher app); Audio keeps the code.
_PROVIDER_CODES = {
    "elevenlabs": "elevenlabs",
    "google chirp 3 hd": "google",
    "google neural2": "google",
    "amazon polly": "polly",
}


@api_view(["POST"])
def shadowing_save_sentence(request):
    """Teacher only: keep a reference sentence and its audio in the audio library, to find and
    reuse later (from any screen: GET /english/audios/). Multipart: reference_file (the TTS MP3),
    sentence, keywords ("apology, average"), tts_text (the SSML, if any), tts_provider / tts_voice /
    tts_speed, and the scoring options as in shadowing_send (kept as the audio's
    shadowing_options). The audio is a new Audio (made_for "shadowing", kept), its MP3 at
    audios/library/<uuid>.mp3. Returns the audio (as /english/audios/ does)."""
    from english.audio import store_audio
    from english.serializers import AudioSerializer

    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    reference = request.FILES.get("reference_file")
    sentence = _clean_sentence(request.data.get("sentence"))
    if not reference or not sentence:
        return JsonResponse({"error": "A reference and the sentence are required."}, status=400)
    tts = _tts_from(request.data)
    provider_name = (tts["provider"] or "").strip()
    reference.seek(0)
    audio = store_audio(
        reference.read(),
        (request.data.get("tts_text") or "").strip() or sentence,
        _PROVIDER_CODES.get(provider_name.lower(), provider_name.lower()),
        tts["voice"] or "",
        tts["speed"],
        request.user,
        made_for="shadowing",
        kept=True,
        keywords=request.data.get("keywords"),
        shadowing_options=_options_from(request.data),
        shown_text=sentence,
    )
    return JsonResponse(AudioSerializer(audio).data)


STUDENT_RECORDINGS_LIST_LIMIT = 500
# The S3 rule meant for the students' recordings folder (set in the AWS console), and the teacher's
# verdict on a take: a JSON file next to its recording.
TAKES_EXPIRY_DAYS = 30
VERDICT_SUFFIX = ".judgement.json"
_VERDICT_COMMENT_MAX = 2000


def verdict_key(recording_key):
    """<folder>/<user>_attempt<n>.wav -> <folder>/<user>_attempt<n>.judgement.json"""
    return re.sub(r"\.wav$", "", recording_key) + VERDICT_SUFFIX


def record_key(recording_key):
    """<folder>/<user>_attempt<n>.wav -> <folder>/<user>_attempt<n>.json (see _save_take)"""
    return re.sub(r"\.wav$", "", recording_key) + ".json"


@api_view(["GET"])
def shadowing_student_recordings(request):
    """Teacher only: the students' shadowing takes for the teacher app's Utils → Students
    Shadowing Audios tab. Each students_shadowing row (newest first, at most
    STUDENT_RECORDINGS_LIST_LIMIT; ?student=<user name> for one student) with the S3 recording its
    recording_s3_key points to (file is null if missing), and the recordings in S3 under
    audios/live_students_shadowing_recordings/ that no row points to. The full analyzer reply isn't
    sent, only the scores and the transcript.
    Returns {prefix, limit, students: [user names], takes: [{id, user_name, shadowing_id, sentence, mode,
    attempt, created_at, stress_words, stress_source, overall_score_pct, pronunciation_score_pct,
    stress_match_pct, word_stress_score_pct, melody_score_pct, heard_transcript,
    openai_transcription (the student page's OpenAI transcription; "" when none),
    words_link_assessment (see _link_assessment; "" when linking wasn't checked), s3_key,
    file: {size, last_modified} | null, audio_url | null, reference_s3_key,
    reference_audio_url | null, verdict (the teacher's, see shadowing_judge_take) | null,
    expires: {take, verdict (null without one)}: each {at, from_s3} | null without a recording}],
    expiry_days, orphan_files: [{key, size, last_modified, url}]}. An expiry's from_s3 says whether
    S3's rule is on (checked on the newest recording); the date is S3's own formula either way.
    The teacher's verdicts are files next to the recordings (<recording>.judgement.json), so the same
    S3 rule clears them TAKES_EXPIRY_DAYS after they were saved."""
    from concurrent.futures import ThreadPoolExecutor

    from .phonics_views import _expiry, _read_json, _s3_expiry
    from .models import StudentShadowing

    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    objects = {
        o["Key"]: o
        for page in _s3().get_paginator("list_objects_v2").paginate(
            Bucket=settings.AWS_STORAGE_BUCKET_NAME, Prefix=STUDENT_RECORDINGS_PREFIX
        )
        for o in page.get("Contents", [])
    }
    # Every row's key, so a file is an orphan only if no row at all (shown or not) points to it.
    row_keys = set(
        StudentShadowing.objects.exclude(recording_s3_key="").values_list("recording_s3_key", flat=True)
    )
    # The exercises' reference audio still in S3 (an S3 rule clears that folder after 30 days).
    references = {
        o["Key"]
        for page in _s3().get_paginator("list_objects_v2").paginate(
            Bucket=settings.AWS_STORAGE_BUCKET_NAME, Prefix=REFERENCE_SENTENCES_PREFIX
        )
        for o in page.get("Contents", [])
    }
    # Whether the expiry rule is on: S3 puts the deletion date on a file a rule covers.
    rule_on = False
    recordings = [o for k, o in objects.items() if not k.endswith(".json")]  # not a take's record or verdict
    if recordings:
        newest = max(recordings, key=lambda o: o["LastModified"])
        try:
            rule_on = _s3_expiry(_s3().head_object(
                Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=newest["Key"]).get("Expiration")) is not None
        except Exception as e:
            print("shadowing: can't check the expiry rule:", e)

    rows = StudentShadowing.objects.all()  # newest first (Meta.ordering)
    student = (request.GET.get("student") or "").strip()
    if student:
        rows = rows.filter(user_name=student)
    takes = []
    for r in rows.values(
        "id", "user_name", "shadowing_id", "sentence", "mode", "attempt", "created_at", "recording_s3_key",
        "reference_s3_key",
        "overall_score_pct", "pronunciation_score_pct", "stress_match_pct", "word_stress_score_pct",
        "melody_score_pct", "options__stress_words", "options__stress_source",
        "evaluation__summary__heard_transcript", "words_link_assessment", "openai_transcription",
        # For takes saved before words_link_assessment existed: made from these instead.
        "evaluation__summary__strict_connected_speech", "evaluation__summary__connected_speech_summary",
        "evaluation__stage4_pronunciation__recorded_links",
    )[:STUDENT_RECORDINGS_LIST_LIMIT]:
        key = r["recording_s3_key"]
        obj = objects.get(key) if key else None
        takes.append({
            "id": r["id"],
            "user_name": r["user_name"],
            "shadowing_id": r["shadowing_id"],
            "sentence": r["sentence"],
            "mode": r["mode"],  # "shadowing" | "speaking"; "" on older takes (unknown)
            "attempt": r["attempt"],
            "created_at": r["created_at"].isoformat(),
            "stress_words": r["options__stress_words"] or "",
            "stress_source": r["options__stress_source"] or "",
            "overall_score_pct": r["overall_score_pct"],
            "pronunciation_score_pct": r["pronunciation_score_pct"],
            "stress_match_pct": r["stress_match_pct"],
            "word_stress_score_pct": r["word_stress_score_pct"],
            "melody_score_pct": r["melody_score_pct"],
            "heard_transcript": r["evaluation__summary__heard_transcript"] or "",
            "openai_transcription": r["openai_transcription"],
            "words_link_assessment": r["words_link_assessment"] or _link_assessment({
                "summary": {
                    "strict_connected_speech": r["evaluation__summary__strict_connected_speech"],
                    "connected_speech_summary": r["evaluation__summary__connected_speech_summary"],
                },
                "stage4_pronunciation": {"recorded_links": r["evaluation__stage4_pronunciation__recorded_links"]},
            }),
            "s3_key": key,
            "file": {"size": obj["Size"], "last_modified": obj["LastModified"].isoformat()} if obj else None,
            "audio_url": get_s3_audio_url(key) if obj else None,  # valid for an hour
            "reference_s3_key": r["reference_s3_key"],
            # null when the take has no reference key (saved before it was kept) or the file is gone
            "reference_audio_url": (
                get_s3_audio_url(r["reference_s3_key"]) if r["reference_s3_key"] in references else None
            ),
        })
    # The teacher's verdicts, read from S3 for the takes that have one.
    s3 = _s3()
    verdict_keys = [verdict_key(t["s3_key"]) for t in takes if t["s3_key"] and verdict_key(t["s3_key"]) in objects]
    with ThreadPoolExecutor(max_workers=16) as pool:
        verdicts = dict(zip(verdict_keys, (v for v, _ in pool.map(lambda k: _read_json(s3, k), verdict_keys))))

    def expiry_of(key):
        obj = objects.get(key)
        return {**_expiry(None, obj["LastModified"]), "from_s3": rule_on} if obj else None

    for t in takes:
        vkey = verdict_key(t["s3_key"]) if t["s3_key"] else None
        t["verdict"] = verdicts.get(vkey)
        t["expires"] = {
            "take": expiry_of(t["s3_key"]) if t["s3_key"] else None,
            "verdict": expiry_of(vkey) if t["verdict"] else None,
        }

    orphan_files = [
        {
            "key": o["Key"],
            "size": o["Size"],
            "last_modified": o["LastModified"].isoformat(),
            "url": get_s3_audio_url(o["Key"]),
        }
        for o in sorted(
            (o for k, o in objects.items() if k not in row_keys and not k.endswith(".json")),
            key=lambda o: o["LastModified"], reverse=True,
        )
    ]
    students = list(
        StudentShadowing.objects.order_by("user_name").values_list("user_name", flat=True).distinct()
    )
    return JsonResponse({
        "prefix": STUDENT_RECORDINGS_PREFIX,
        "limit": STUDENT_RECORDINGS_LIST_LIMIT,
        "students": students,
        "takes": takes,
        "orphan_files": orphan_files,
        "expiry_days": TAKES_EXPIRY_DAYS,
    })


@api_view(["GET"])
def shadowing_take_recording(request, take_id):
    """Teacher only: a student's recorded WAV for one take (students_shadowing row take_id),
    through Django so the teacher's panel can fetch it with its login and play it."""
    from django.http import HttpResponse

    from .models import StudentShadowing

    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    row = StudentShadowing.objects.filter(id=take_id).first()
    if row is None or not row.recording_s3_key:
        return JsonResponse({"error": "That recording isn't available."}, status=404)
    try:
        body = _s3().get_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=row.recording_s3_key)["Body"].read()
    except Exception as e:
        print("shadowing_take_recording: can't read", row.recording_s3_key, e)
        return JsonResponse({"error": "The recording couldn't be read from S3."}, status=502)
    return HttpResponse(body, content_type="audio/wav")


@api_view(["GET"])
def shadowing_take_detail(request, pk):
    """Teacher only: one student take's full evaluation, for the Detail window of Utils → Students
    Shadowing Audios (the list leaves it out). Returns {id, options (the teacher's scoring
    options), evaluation (VoiceAnalyzer_Claude's full reply)}."""
    from .models import StudentShadowing

    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    take = StudentShadowing.objects.filter(pk=pk).only("id", "options", "evaluation").first()
    if take is None:
        return JsonResponse({"error": "No such take."}, status=404)
    return JsonResponse({"id": take.id, "options": take.options or {}, "evaluation": take.evaluation or {}})


@api_view(["POST"])
def shadowing_delete_takes(request):
    """Teacher only. JSON {ids: [take id, ...]}: deletes those student takes (students_shadowing
    rows) and their recordings in S3. Each take's recording goes first: if S3 refuses it, that row
    is kept (and listed in failed), so a take never loses its file without being deleted itself.
    Ids that no longer exist count as deleted. Returns {deleted: [ids], failed: [ids]}."""
    from .models import StudentShadowing

    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    ids = request.data.get("ids")
    if not isinstance(ids, list) or not ids or not all(isinstance(i, int) for i in ids):
        return JsonResponse({"error": "No takes were given."}, status=400)
    rows = {r.id: r for r in StudentShadowing.objects.filter(id__in=ids)}
    s3 = _s3()
    deleted, failed = [], []
    for take_id in dict.fromkeys(ids):  # unique, in the order given
        row = rows.get(take_id)
        if row is None:
            deleted.append(take_id)
            continue
        key = row.recording_s3_key
        # Only a file in the students' recordings folder (never the shared reference audio).
        if key and key.startswith(STUDENT_RECORDINGS_PREFIX):
            try:
                s3.delete_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=key)
            except Exception as e:
                print("shadowing_delete_takes: can't delete", key, e)
                failed.append(take_id)
                continue
            for extra in (verdict_key(key), record_key(key)):  # its verdict and record, if any (S3 ignores a missing key)
                try:
                    s3.delete_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=extra)
                except Exception as e:
                    print("shadowing_delete_takes: can't delete", extra, e)
        row.delete()
        deleted.append(take_id)
    return JsonResponse({"deleted": deleted, "failed": failed})


def _verdict_checks(data):
    """({melody, links}, None) from a verdict's JSON, or (None, the error response)."""
    melody = data.get("melody")
    links = data.get("links")
    if melody not in (True, False, None):
        return None, JsonResponse({"error": "melody must be true, false or null."}, status=400)
    if not isinstance(links, list) or len(links) > 50 or not all(
            isinstance(l, dict) and isinstance(l.get("pair"), str) and l.get("linked") in (True, False, None)
            for l in links):
        return None, JsonResponse({"error": "links must be a list of {pair, linked}."}, status=400)
    return {"melody": melody, "links": [{"pair": l["pair"][:100], "linked": l["linked"]} for l in links]}, None


@api_view(["POST"])
def shadowing_judge_take(request):
    """Teacher only. The teacher's verdict on a student's take, check by check, replacing an earlier
    one. JSON {id (the take), melody (true: good / false: not good / null: not judged; only when the
    melody was measured), links: [{pair ("make_it"), linked (true / false / null)}] (the take's
    targeted links), comment}. Saved as <recording>.judgement.json next to the recording, so the
    take's S3 rule clears it too. Returns the saved verdict."""
    from .models import StudentShadowing

    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    take_id = request.data.get("id")
    row = StudentShadowing.objects.filter(id=take_id).first() if isinstance(take_id, int) else None
    if row is None:
        return JsonResponse({"error": "This take no longer exists."}, status=404)
    key = row.recording_s3_key
    if not key or not key.startswith(STUDENT_RECORDINGS_PREFIX):
        return JsonResponse({"error": "This take has no recording to judge."}, status=400)
    checks, error = _verdict_checks(request.data)
    if error:
        return error
    s3 = _s3()
    try:
        s3.head_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=key)
    except Exception:
        return JsonResponse({"error": "The recording is gone (recordings are cleared after 30 days)."}, status=404)
    verdict = {
        "judged_at": timezone.now().isoformat(),
        "judged_by": request.user.username,
        **checks,
        "comment": str(request.data.get("comment") or "")[:_VERDICT_COMMENT_MAX],
    }
    try:
        s3.put_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=verdict_key(key),
                      Body=json.dumps(verdict, ensure_ascii=False, indent=2).encode("utf-8"),
                      ContentType="application/json")
    except Exception as e:
        print("shadowing: saving the verdict failed:", e)
        return JsonResponse({"error": "The verdict couldn't be saved."}, status=502)
    return JsonResponse(verdict)


@api_view(["GET"])
def shadowing_word_stress(request):
    """Teacher only. ?word=apology: the word's stress pattern from the CMU dictionary, for the
    "Get stress pattern and Melody" button next to a stress word. No audio is involved.
    Returns {word, found, pronunciations: [{arpabet, stresses, hyphenated}]}: one entry per
    distinct stress pattern among the CMU pronunciations (two for record / present), first =
    the most common. stresses = the CMU digit per syllable (1 primary, 2 secondary, 0 none);
    hyphenated = the spelled syllables (["a", "pol", "o", "gy"]) or None when the hyphenation
    doesn't have one part per syllable. Both from VietDictionary (503 when it can't be reached)."""
    from english.vietdict import VietDictUnavailable, lookup_one

    if not request.user.is_staff:
        return JsonResponse({"error": "Teachers only."}, status=403)
    word = (request.GET.get("word") or "").strip()
    key = word.lower().replace("\u2019", "'")
    if not key:
        return JsonResponse({"error": "No word given."}, status=400)
    try:
        info = lookup_one(key, None, ["cmu", "corrected_hyphenation"])
    except VietDictUnavailable as e:
        print("shadowing_word_stress:", e)
        return JsonResponse({"error": "The pronunciation service (VietDictionary) is unavailable."}, status=503)
    out = []
    seen = set()
    for phonemes in info["cmu"]:
        stresses = [int(p[-1]) for p in phonemes if p[-1].isdigit()]
        if not stresses or tuple(stresses) in seen:
            continue
        seen.add(tuple(stresses))
        primary = stresses.index(1) + 1 if 1 in stresses else None
        try:
            parts = _hyphenated_syllables(info["corrected_hyphenation"], len(stresses), primary) if len(stresses) > 1 else [key]
        except Exception as e:  # never let the hyphenation break the lookup
            print("shadowing_word_stress: hyphenation failed for", key, e)
            parts = None
        out.append({"arpabet": " ".join(phonemes), "stresses": stresses, "hyphenated": parts})
    return JsonResponse({"word": word, "found": bool(out), "pronunciations": out})
