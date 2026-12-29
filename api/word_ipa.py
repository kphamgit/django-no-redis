"""English words -> American IPA from the CMU dictionary (its first pronunciation: dictionary first,
no guessing). Words of two or more syllables get stress marks (ˈ primary, ˌ secondary) before the
stressed syllable, found by the maximal-onset rule. A word CMU doesn't have gets "".

Used by the student app to show a Live Slow Speaking sentence with each word's IPA under it.
The ARPAbet -> IPA table is VoiceAnalyzer's (ipa_cmu_syllabify.py), so both show the same symbols.
"""
import re

from rest_framework.decorators import api_view
from rest_framework.response import Response

from english.cmu_to_viet import _get_cmudict

ARPABET_TO_IPA = {
    "AA": "ɑ", "AE": "æ", "AH": "ʌ", "AO": "ɔ", "AW": "aʊ", "AY": "aɪ", "EH": "ɛ", "ER": "ɝ",
    "EY": "eɪ", "IH": "ɪ", "IY": "i", "OW": "oʊ", "OY": "ɔɪ", "UH": "ʊ", "UW": "u",
    "B": "b", "CH": "tʃ", "D": "d", "DH": "ð", "F": "f", "G": "ɡ", "HH": "h", "JH": "dʒ",
    "K": "k", "L": "l", "M": "m", "N": "n", "NG": "ŋ", "P": "p", "R": "ɹ", "S": "s", "SH": "ʃ",
    "T": "t", "TH": "θ", "V": "v", "W": "w", "Y": "j", "Z": "z", "ZH": "ʒ",
}
ARPABET_UNSTRESSED = {"AH": "ə", "ER": "ɚ"}  # AH0 is a schwa, ER0 is ɚ
STRESS_MARK = {"1": "ˈ", "2": "ˌ"}

# The consonant clusters a syllable can start with (ARPAbet): any single consonant but NG, and these.
_ONSETS = {
    ("P", "R"), ("P", "L"), ("P", "Y"), ("B", "R"), ("B", "L"), ("B", "Y"), ("T", "R"), ("T", "W"),
    ("D", "R"), ("D", "W"), ("K", "R"), ("K", "L"), ("K", "W"), ("K", "Y"), ("G", "R"), ("G", "L"),
    ("G", "W"), ("F", "R"), ("F", "L"), ("F", "Y"), ("V", "Y"), ("TH", "R"), ("SH", "R"), ("M", "Y"),
    ("HH", "Y"), ("S", "P"), ("S", "T"), ("S", "K"), ("S", "M"), ("S", "N"), ("S", "F"), ("S", "W"),
    ("S", "L"), ("S", "P", "R"), ("S", "P", "L"), ("S", "T", "R"), ("S", "K", "R"), ("S", "K", "W"),
    ("S", "K", "L"), ("S", "P", "Y"), ("S", "K", "Y"),
}


def _base(phone):
    return phone.rstrip("012")


def _is_onset(cluster):
    if len(cluster) == 1:
        return cluster[0] != "NG"
    return tuple(cluster) in _ONSETS


def arpabet_to_phonemes(phones):
    """["P", "R", "AA1", "B", "L", "AH0", "M"] -> ["ˈp", "ɹ", "ɑ", "b", "l", "ə", "m"]: one IPA
    sound per phone, a stress mark joined to the sound that starts its syllable."""
    vowels = [i for i, p in enumerate(phones) if p[-1].isdigit()]
    marks = {}  # phone index -> the stress mark to put before it
    if len(vowels) > 1:
        previous = -1
        for v in vowels:
            mark = STRESS_MARK.get(phones[v][-1])
            if mark:
                # the syllable starts at the longest legal onset among the consonants before its vowel
                consonants = [_base(p) for p in phones[previous + 1:v]]
                start = v
                if previous < 0:
                    start = 0
                else:
                    for k in range(len(consonants)):
                        if _is_onset(consonants[k:]):
                            start = previous + 1 + k
                            break
                marks[start] = mark
            previous = v
    out = []
    for i, phone in enumerate(phones):
        base = _base(phone)
        if phone.endswith("0") and base in ARPABET_UNSTRESSED:
            sound = ARPABET_UNSTRESSED[base]
        else:
            sound = ARPABET_TO_IPA.get(base, "")
        out.append(marks.get(i, "") + sound)
    return out


def arpabet_to_ipa(phones):
    """["P", "R", "AA1", "B", "L", "AH0", "M"] -> "ˈpɹɑbləm"."""
    return "".join(arpabet_to_phonemes(phones))


def word_phonemes(word):
    """A word as written in a sentence ("Don't," "cats.") -> its IPA sounds, [] when CMU doesn't
    have it."""
    key = re.sub(r"^[^\w']+|[^\w']+$", "", word.replace("’", "'")).lower()
    pronunciations = _get_cmudict().get(key) if key else None
    return arpabet_to_phonemes(pronunciations[0]) if pronunciations else []


def word_ipa(word):
    """A word as written in a sentence -> its IPA, or "" when CMU doesn't have it."""
    return "".join(word_phonemes(word))


@api_view(["POST"])
def words_ipa(request):
    """{"words": ["I", "love", "cats."]} -> {"ipa": ["aɪ", "lʌv", "kæts"],
    "phonemes": [["aɪ"], ["l", "ʌ", "v"], ["k", "æ", "t", "s"]]} (same order; "" / [] = unknown)."""
    words = request.data.get("words")
    if not isinstance(words, list) or not all(isinstance(w, str) for w in words) or len(words) > 100:
        return Response({"error": "words must be a list of at most 100 strings."}, status=400)
    phonemes = [word_phonemes(w) for w in words]
    return Response({"ipa": ["".join(p) for p in phonemes], "phonemes": phonemes})
