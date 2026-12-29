"""The one list of phoneme aliases (api.models.PhonemeForm): for each English sound, the form students
see in place of its IPA symbol, which is also what teachers can type for it in IPA Training, plus
extra shorthands teachers can type.

Read by the student app (labels, in place of its built-in PHONEME_ALIASES) and by PhonicsAnalyser,
which reads `aliases` (form -> IPA) when PHONICS_IPA_ALIASES_URL points at GET
/api/phoneme_aliases/ (its assets/ipa/aliases.json was removed 2026-12-28), and by IPA Cloze
questions (format 16, api/ipa_cloze.py; its api/ipa_aliases.json was removed too). Edited in the
teacher app.
"""
import re
import unicodedata

from django.db import transaction
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from .models import PhonemeForm

# PhonicsAnalyser's sounds (ipa_scorer.ENGLISH_IPA_PHONEMES), in the table's order, with the forms
# they start with (merged from aliases.json and the student app's PHONEME_ALIASES, 2026-12-28) and an
# example: (ipa, label, extra shorthands, example).
DEFAULT_SOUNDS = [
    # vowels
    ("iː", "ee", [], "sheep, eat"),
    ("ɪ", "", [], "ship, it"),
    ("eɪ", "ay", ["ei"], "say, nation"),
    ("ɛ", "eh", [], "bed, get"),
    ("æ", "ae", ["a"], "cat, apple"),
    ("ɑ", "ah", [], "hot, father"),
    ("ɑː", "o", [], "car (British)"),
    ("ɔ", "aw", [], "saw, caught"),
    ("ɔː", "", [], "law (British)"),
    ("oʊ", "oh", ["ôu", "âu"], "go, boat"),
    ("ʊ", "uu", [], "book, put"),
    ("uː", "oo", [], "food, too"),
    ("ʌ", "â", ["ơ"], "cup, but"),
    ("ə", "ờ", ["ầ"], "about, sofa"),
    ("əl", "", [], "apple, little"),
    ("ɚ", "ờr", [], "teacher, butter"),
    ("ɜː", "", [], "bird, fur"),
    ("aɪ", "ai", [], "my, time"),
    ("aʊ", "ow", ["ao"], "now, out"),
    ("ɔɪ", "oy", [], "boy, coin"),
    # consonants
    ("p", "", [], "pen"),
    ("b", "", [], "bed"),
    ("t", "", [], "ten"),
    ("d", "", [], "dog"),
    ("k", "", [], "cat"),
    ("ɡ", "", [], "go"),
    ("f", "", [], "fan"),
    ("v", "", [], "van"),
    ("θ", "th", [], "think, bath"),
    ("ð", "TH", [], "this, weather"),
    ("s", "", [], "see"),
    ("z", "", [], "zoo"),
    ("ʃ", "sh", [], "she, nation"),
    ("ʒ", "zh", [], "vision, measure"),
    ("h", "", [], "hat"),
    ("tʃ", "ch", ["tch"], "chin, watch"),
    ("dʒ", "jh", [], "joy, edge"),
    ("m", "", [], "man"),
    ("n", "", [], "no"),
    ("ŋ", "ng", [], "sing, long"),
    ("l", "", [], "leg"),
    ("ɹ", "r", [], "red"),
    ("w", "", [], "wet"),
    ("j", "y", [], "yes"),
]
SOUNDS = {ipa for ipa, *_ in DEFAULT_SOUNDS}

# What PhonicsAnalyser already reads a form as without any alias (its _BUILTIN_IPA_NORMALIZATIONS,
# and the sounds themselves): a form can't be one of these unless it means the same sound.
BUILT_IN_READINGS = {
    **{ipa: ipa for ipa in SOUNDS},
    "i:": "iː", "ɑ:": "ɑː", "ɔ:": "ɔː", "u:": "uː", "ɜ:": "ɜː", "t͡ʃ": "tʃ", "d͡ʒ": "dʒ",
    "g": "ɡ", "r": "ɹ", "ɝ": "ɜː", "ɜ": "ɜː", "y": "j", "e": "ɛ", "ᵻ": "ɪ", "ɐ": "ʌ",
}
# Characters that separate items or syllables when teachers type, or mark stress: not in a form.
_FORBIDDEN = re.compile(r"[\s,;.\-|‿͡ˈˌ/\[\]*'’]")  # also IPA Cloze's * (alternatives) and ' (stress)
MAX_FORM_LENGTH = 6
MAX_SHORTHANDS = 5


def payload():
    """What GET returns: the rows, and the two maps built from them."""
    rows = list(PhonemeForm.objects.all())
    aliases, display = {}, {}
    for row in rows:
        if row.label:
            display[row.ipa] = row.label
        for form in [row.label, *row.shorthands]:
            if form:
                aliases[form] = row.ipa
    return {
        "sounds": [{"ipa": r.ipa, "label": r.label, "shorthands": list(r.shorthands), "example": r.example}
                   for r in rows],
        "aliases": aliases,   # form -> IPA, for PhonicsAnalyser (its aliases.json format)
        "display": display,   # IPA -> label, for the student app
    }


def _clean_form(value):
    return unicodedata.normalize("NFC", str(value or "").strip())


def validate(sounds):
    """The teacher's edited rows -> ({ipa: (label, shorthands, example)}, errors). Every form must:
    be short and free of separators; not be what PhonicsAnalyser already reads as another sound;
    and belong to one sound only. A form with a capital letter is matched as written ("TH"),
    one in lower case in any case ("sh", "SH"), as PhonicsAnalyser does."""
    errors, cleaned = [], {}
    if not isinstance(sounds, list):
        return {}, ["sounds must be a list."]
    owners = {}  # the form's match key -> the sound it belongs to
    for entry in sounds:
        if not isinstance(entry, dict):
            errors.append("Each sound must be an object.")
            continue
        ipa = _clean_form(entry.get("ipa"))
        if ipa not in SOUNDS:
            errors.append(f"/{ipa}/ isn't one of the sounds.")
            continue
        if ipa in cleaned:
            errors.append(f"/{ipa}/ is listed twice.")
            continue
        label = _clean_form(entry.get("label"))
        raw_shorthands = entry.get("shorthands") or []
        if isinstance(raw_shorthands, str):
            raw_shorthands = re.split(r"[\s,]+", raw_shorthands)
        if not isinstance(raw_shorthands, list):
            errors.append(f"/{ipa}/: shorthands must be a list.")
            continue
        shorthands = []
        for s in raw_shorthands:
            s = _clean_form(s)
            if s and s != label and s not in shorthands:
                shorthands.append(s)
        if len(shorthands) > MAX_SHORTHANDS:
            errors.append(f"/{ipa}/: at most {MAX_SHORTHANDS} extra shorthands.")
        example = str(entry.get("example") or "").strip()[:60]
        for form in ([label] if label else []) + shorthands:
            if len(form) > MAX_FORM_LENGTH:
                errors.append(f"/{ipa}/: “{form}” is longer than {MAX_FORM_LENGTH} characters.")
                continue
            if _FORBIDDEN.search(form) or form.startswith("_"):
                errors.append(f"/{ipa}/: “{form}” can't have spaces, commas, dots, hyphens, |, *, ' or stress marks.")
                continue
            reading = BUILT_IN_READINGS.get(form) or BUILT_IN_READINGS.get(form.lower())
            if reading and reading != ipa:
                errors.append(f"/{ipa}/: “{form}” already means /{reading}/ when typed.")
                continue
            key = form if form != form.lower() else ("any-case", form)
            if key in owners and owners[key] != ipa:
                errors.append(f"“{form}” is used for both /{owners[key]}/ and /{ipa}/.")
                continue
            owners[key] = ipa
        cleaned[ipa] = (label, shorthands, example)
    return cleaned, errors


@api_view(["GET", "PUT"])
@authentication_classes([])
@permission_classes([AllowAny])
def phoneme_aliases(request):
    """GET (anyone, incl. VoiceAnalyzer): the list. PUT (teachers): {"sounds": [{ipa, label,
    shorthands, example}, ...]} saves the rows given (the others are kept); refused (400) with every
    problem listed when any form is unclear. A changed list applies to the next IPA Training send
    and to the student app's next load."""
    if request.method == "PUT":
        user = _authenticated_user(request)
        if user is None or not user.is_staff:
            return Response({"error": "Teachers only."}, status=403)
        cleaned, errors = validate((request.data or {}).get("sounds"))
        if not errors:
            # Check the whole list as it would be after the change, not just the rows sent.
            current = [{"ipa": r.ipa, "label": r.label, "shorthands": r.shorthands, "example": r.example}
                       for r in PhonemeForm.objects.exclude(ipa__in=cleaned)]
            sent = [{"ipa": ipa, "label": l, "shorthands": s, "example": e} for ipa, (l, s, e) in cleaned.items()]
            _, errors = validate(current + sent)
        if errors:
            return Response({"error": "The list wasn't saved.", "problems": errors}, status=400)
        with transaction.atomic():
            for ipa, (label, shorthands, example) in cleaned.items():
                PhonemeForm.objects.filter(ipa=ipa).update(label=label, shorthands=shorthands, example=example)
    return Response(payload())


def _authenticated_user(request):
    """The JWT user of a PUT (this view has no authentication classes, so GET needs no token)."""
    from api.authentication import RevocableJWTAuthentication
    try:
        found = RevocableJWTAuthentication().authenticate(request)
    except Exception:
        return None
    return found[0] if found else None
