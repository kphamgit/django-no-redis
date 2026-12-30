"""English words -> American IPA, for the student app's Live Slow Speaking sentence (each word's IPA
under it). Since 2026-12-29 VietDictionary works it out (english/vietdict.py, field "ipa"; the
CMU dictionary's first pronunciation, with stress marks before the stressed syllables); this view
only passes the words on. The conversion code moved there from this file.
"""
from rest_framework.decorators import api_view
from rest_framework.response import Response

from english.vietdict import VietDictUnavailable, lookup


@api_view(["POST"])
def words_ipa(request):
    """{"words": ["I", "love", "cats."]} -> {"ipa": ["aɪ", "lʌv", "kæts"],
    "phonemes": [["aɪ"], ["l", "ʌ", "v"], ["k", "æ", "t", "s"]]} (same order; "" / [] = unknown,
    and for every word when VietDictionary can't be reached: the IPA is display only)."""
    words = request.data.get("words")
    if not isinstance(words, list) or not all(isinstance(w, str) for w in words) or len(words) > 100:
        return Response({"error": "words must be a list of at most 100 strings."}, status=400)
    try:
        phonemes = [item["ipa"] for item in lookup([(w, None) for w in words], ["ipa"])] if words else []
    except VietDictUnavailable as e:
        print("words_ipa:", e)
        phonemes = [[] for _ in words]
    return Response({"ipa": ["".join(p) for p in phonemes], "phonemes": phonemes})
