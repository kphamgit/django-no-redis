"""IPA Cloze questions (format 16) now keep their answer key in plain IPA and their student buttons
by sound (api/ipa_cloze.py, which reads the teacher app's phoneme list instead of api/ipa_aliases.json).
This converts the saved ones with the old list, as it was."""
import unicodedata

from django.db import migrations

OLD_LIST = {"ee": "iː", "ng": "ŋ", "sh": "ʃ", "a": "æ", "o": "ɑː", "ɪ": "ɪ", "aɪ": "aɪ", "eɪ": "eɪ"}
# r was a consonant letter standing for r: it's the English r, ɹ (as everywhere else now).
OLD_CONSONANTS = {**{c: c for c in "bdfhjklmnpstvwz"}, "g": "ɡ", "r": "ɹ"}
OLD_STRESS = {"'": "ˈ", "’": "ˈ", "ˈ": "ˈ", "ˌ": "ˌ"}


def old_to_ipa(answer):
    text = unicodedata.normalize("NFC", answer.strip())
    if len(text) < 2 or not (text.startswith("/") and text.endswith("/")):
        return None
    keys = sorted(OLD_LIST, key=len, reverse=True)
    out, inner, i = [], text[1:-1], 0
    while i < len(inner):
        if inner[i].isspace():
            i += 1
            continue
        key = next((k for k in keys if inner.startswith(k, i)), None)
        if key:
            out.append(OLD_LIST[key])
            i += len(key)
        elif inner[i] in OLD_CONSONANTS:
            out.append(OLD_CONSONANTS[inner[i]])
            i += 1
        elif inner[i] in OLD_STRESS:
            out.append(OLD_STRESS[inner[i]])
            i += 1
        else:
            return None
    return f"/{''.join(out)}/" if out else None


def convert(apps, schema_editor):
    Question = apps.get_model("api", "Question")
    for q in Question.objects.filter(format=16):
        blanks = []
        for blank in (q.answer_key or "").split("|"):
            ipa = [old_to_ipa(a) for a in blank.split("*")]
            blanks.append("*".join(ipa) if all(ipa) else None)
        changed = []
        if blanks and all(blanks):
            q.answer_key = "|".join(blanks)
            changed.append("answer_key")
        options = q.scoring_options if isinstance(q.scoring_options, dict) else {}
        if isinstance(options.get("ipa_buttons"), list):
            sounds = [OLD_LIST.get(b, b) for b in options["ipa_buttons"] if isinstance(b, str)]
            q.scoring_options = {**options, "ipa_buttons": list(dict.fromkeys(sounds))}
            changed.append("scoring_options")
        if changed:
            q.save(update_fields=changed)


class Migration(migrations.Migration):

    dependencies = [
        ('api', '0076_phoneme_forms'),
    ]

    operations = [
        migrations.RunPython(convert, migrations.RunPython.noop),
    ]
