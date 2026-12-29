"""IPA Cloze questions (format 16): the student types a word's sounds in shorthand, between slashes.

Shorthand: the teacher app's one list of phoneme forms (Utils → Phoneme Aliases, api/phoneme_aliases.py),
the same forms students see and teachers type in IPA Training ("ee" = iː, "sh" = ʃ; a lower-case form
in any case, one with a capital as written: "TH" = ð). Each sound's IPA symbol can be typed as is too
("ɪ"), with a button for it, and g stands for ɡ. So "piːs" (piece) is written /pees/. Nothing else may
be typed, apart from spaces (ignored) and stress marks (' or ˈ, ˌ). Forms are matched longest first.

Content: the English sentence, with each blank's word and its answer in square brackets, separated
by "|", slashes included:
    "I [miss | /mɪs/] my family."
Students see the sentence ("I miss my family.") with a box under "miss" for its sounds. A blank may
list several right answers with "*": "[piece | /pees/*/peez/]".

The answer key is made from the content when the question is saved (QuestionSerializer), never
typed: the blanks' answers in plain IPA, joined with "|" ("/mɪs/|/piːs/*/piːz/"). So renaming a form
in the list later can't change a saved question: it only changes what students type. The student app
sends the answers the same way ("|" can't be typed into a blank).

Grading, per blank (5 points each): the student's answer is turned into IPA (`to_ipa`) and compared
with the key's, so two spellings of the same sounds are both right. The slashes are required ("pees"
is wrong), stress marks must match the key, and an answer that isn't valid shorthand is wrong. The
right answer shown to the student is the key written in today's forms (`display_form`).
"""

from __future__ import annotations

import re
import unicodedata

IPA_CLOZE_FORMAT = 16
SEPARATOR = "|"
ALTERNATIVES = "*"
POINTS_PER_BLANK = 5

# Keyboard letters for consonants are their own IPA symbol (each sound's symbol can be typed as is);
# g is IPA ɡ. Listed for the teacher form's note. r and y aren't here: they're forms in the list (ɹ, j).
CONSONANTS = {**{c: c for c in "bdfhjklmnpstvwz"}, "g": "ɡ"}
STRESS = {"'": "ˈ", "’": "ˈ", "ˈ": "ˈ", "ˌ": "ˌ"}

_BLANK = re.compile(r"\[([^\[\]]*)\]")


def _sounds():
    """The list's rows, in its order: (ipa, label, extra shorthands)."""
    from .models import PhonemeForm
    return [(r.ipa, r.label, list(r.shorthands)) for r in PhonemeForm.objects.all()]


def aliases() -> dict[str, str]:
    """What can be typed -> its IPA: every sound's IPA symbol, and every form (label and extras)."""
    table = {}
    for ipa, label, shorthands in _sounds():
        table.setdefault(ipa, ipa)
        for form in [label, *shorthands]:
            if form:
                table[unicodedata.normalize("NFC", form)] = ipa
    return table


def _matches(text: str, i: int, key: str) -> bool:
    """A form with a capital matches as written; one in lower case, in any case."""
    piece = text[i:i + len(key)]
    return piece == key if key != key.lower() else piece.lower() == key


class ShorthandError(ValueError):
    def __init__(self, message: str, char: str | None = None):
        super().__init__(message)
        self.char = char  # the character that isn't allowed, if that's the problem


# Keyboard letters students type for an IPA symbol they look like. When such a letter isn't allowed
# and its symbol can be typed as is (the list maps it to itself, "ɪ": "ɪ"), the feedback names the symbol.
# Only clear-cut ones: "u", say, could be meant as ʊ or uː.
LOOK_ALIKES = {"i": "ɪ", "I": "ɪ", ":": "ː"}


def to_ipa(shorthand: str) -> str:
    """The sounds between the slashes, as IPA ("pees" -> "piːs"). Spaces are dropped. Raises
    ShorthandError on anything that isn't in the shorthand."""
    text = unicodedata.normalize("NFC", shorthand)
    table = aliases()
    # longest first; at the same length, a form with a capital ("TH") before one matching any case ("th")
    keys = sorted(table, key=lambda k: (-len(k), k == k.lower()))
    out, i = [], 0
    while i < len(text):
        if text[i].isspace():
            i += 1
            continue
        key = next((k for k in keys if _matches(text, i, k)), None)
        if key:
            out.append(table[key])
            i += len(key)
        elif text[i].lower() in CONSONANTS:
            out.append(CONSONANTS[text[i].lower()])
            i += 1
        elif text[i] in STRESS:
            out.append(STRESS[text[i]])
            i += 1
        else:
            raise ShorthandError(f'"{text[i]}" isn\'t in the shorthand list', char=text[i])
    return "".join(out)


def answer_to_ipa(answer: str) -> str:
    """A whole answer, slashes required: "/pees/" -> "/piːs/". Raises ShorthandError."""
    text = (answer or "").strip()
    if len(text) < 2 or not (text.startswith("/") and text.endswith("/")):
        raise ShorthandError("it must start and end with /")
    sounds = to_ipa(text[1:-1])
    if not sounds:
        raise ShorthandError("there's nothing between the slashes")
    return f"/{sounds}/"


def blank_parts(blank: str) -> tuple[str | None, str]:
    """A blank's word and its answer(s): "miss | /mɪs/" -> ("miss", "/mɪs/"). With no "|" (a mistake,
    caught by content_problem): (None, the whole blank)."""
    if SEPARATOR in blank:
        word, answers = blank.split(SEPARATOR, 1)
        return word.strip(), answers.strip()
    return None, blank.strip()


def blanks(content: str) -> list[str]:
    """Each blank's answer(s), as written (without its word), in order."""
    return [blank_parts(b)[1] for b in _BLANK.findall(content or "")]


def blank_words(content: str) -> list[str | None]:
    """Each blank's English word, in order."""
    return [blank_parts(b)[0] for b in _BLANK.findall(content or "")]


def content_problem(content: str) -> str | None:
    """Why the content can't be an IPA Cloze question, or None."""
    raw = [b.strip() for b in _BLANK.findall(content or "")]
    if not raw:
        return "Put each word and its answer in square brackets, e.g. I [miss | /mɪs/] my family."
    for i, whole in enumerate(raw, 1):
        word, blank = blank_parts(whole)
        if word is None:
            return f'Blank {i} ("{whole}"): put the English word, then "|", then its answer, e.g. [miss | /mɪs/].'
        if not word:
            return f'Blank {i} ("{whole}"): put the English word before the "|", e.g. [miss | /mɪs/].'
        if SEPARATOR in blank:
            return f'Blank {i} ("{whole}"): use one "|", between the word and its answer.'
        for answer in blank.split(ALTERNATIVES):
            if not answer.strip():
                return f"Blank {i} is empty: type its answer between the brackets."
            try:
                answer_to_ipa(answer)
            except ShorthandError as e:
                return f'Blank {i} ("{answer.strip()}"): {e}.'
    return None


def answer_key(content: str) -> str:
    """The answer key stored with the question: the blanks' answers in plain IPA, slashes kept,
    alternatives joined with "*" and blanks with "|" ("/mɪs/|/piːs/*/piːz/"). The content must be
    valid (content_problem)."""
    return SEPARATOR.join(
        ALTERNATIVES.join(answer_to_ipa(a) for a in blank.split(ALTERNATIVES)) for blank in blanks(content))


def display_form(ipa_answer: str) -> str:
    """A key's answer in today's forms, as students would type it: "/piːs/" -> "/pees/". A sound
    without a label stays its IPA symbol."""
    labels = {ipa: label for ipa, label, _ in _sounds() if label}
    symbols = sorted({ipa for ipa, _, _ in _sounds()}, key=len, reverse=True)
    text, out, i = unicodedata.normalize("NFC", ipa_answer.strip().strip("/")), [], 0
    while i < len(text):
        symbol = next((s for s in symbols if text.startswith(s, i)), None)
        if symbol:
            out.append(labels.get(symbol, symbol))
            i += len(symbol)
        else:
            out.append(text[i])
            i += 1
    return f"/{''.join(out)}/"


def answer_note(answer: str) -> str | None:
    """Why an answer can't be read, for the student's feedback, or None if it can."""
    if not (answer or "").strip():
        return None
    try:
        answer_to_ipa(answer)
        return None
    except ShorthandError as e:
        if e.char is None:  # no slashes, or nothing between them
            return "Put your answer between slashes, e.g. /.../." if "must" in str(e) else "There's nothing between the slashes."
        symbol = LOOK_ALIKES.get(e.char)
        if symbol and aliases().get(symbol) == symbol:
            return f'"{e.char}" isn\'t allowed: use the IPA symbol {symbol} instead.'
        return f'"{e.char}" isn\'t allowed in an answer.'


def _ipa_or_none(answer: str) -> str | None:
    try:
        return answer_to_ipa(answer)
    except ShorthandError:
        return None


def check_ipa_cloze(user_answer: str, key: str) -> dict:
    """Grades the student's answers ("|"-joined, one per blank) against the key. Same shape as a
    Cloze's results, so the result views can treat both alike."""
    keys = (key or "").split(SEPARATOR)
    answers = (user_answer or "").split(SEPARATOR)
    answers += [""] * (len(keys) - len(answers))  # a blank left empty
    results = []
    for given, expected in zip(answers, keys):
        # the key is plain IPA (answer_key)
        right = [unicodedata.normalize("NFC", a.strip()) for a in expected.split(ALTERNATIVES) if a.strip()]
        ok = bool(right) and _ipa_or_none(given) in right
        answers = [display_form(a) for a in right]
        results.append({
            "user_answer": given.strip(),
            "answer_key": answers[0] if answers else "",
            "answers": answers,  # every right answer, in today's forms
            "error_flag": not ok,
            "score": POINTS_PER_BLANK if ok else 0,
            "note": None if ok else answer_note(given),  # why it couldn't be read, e.g. "i" for ɪ
        })
    return {
        "error_flag": any(r["error_flag"] for r in results),
        "score": sum(r["score"] for r in results),
        "cloze_question_results": results,
    }


def symbol_buttons() -> list[dict]:
    """What can be a button, in the list's order: each sound that can't be typed as a single keyboard
    letter ({"ipa": "ʃ", "text": "sh"}, {"ipa": "ɪ", "text": "ɪ"}). A button types its text (the
    sound's label, else its IPA symbol). The teacher form shows them all; each question's students see
    the ones the teacher ticked (clean_options), saved by sound so a renamed form stays ticked."""
    buttons = []
    for ipa, label, _ in _sounds():
        text = label or ipa
        if not (len(text) == 1 and text.isascii() and text.isalpha()):
            buttons.append({"ipa": ipa, "text": text})
    return buttons


def clean_options(options) -> dict:
    """A question's scoring_options as saved: {"ipa_buttons": [...]}, the sounds (IPA) whose buttons its
    students see, kept only if they can be buttons (symbol_buttons), in the order chosen."""
    chosen = (options or {}).get("ipa_buttons") if isinstance(options, dict) else None
    allowed = {b["ipa"] for b in symbol_buttons()}
    buttons = [b for b in chosen if isinstance(b, str) and b in allowed] if isinstance(chosen, list) else []
    return {"ipa_buttons": list(dict.fromkeys(buttons))}


def preview(content: str) -> dict:
    """For the teacher form: the problem (or None), the key, and each blank in IPA."""
    problem = content_problem(content)
    return {
        "problem": problem,
        "answer_key": None if problem else answer_key(content),
        "blanks": [] if problem else [
            {"word": w, "shorthand": b, "ipa": [answer_to_ipa(a) for a in b.split(ALTERNATIVES)]}
            for w, b in zip(blank_words(content), blanks(content))
        ],
        "aliases": {k: v for k, v in aliases().items() if k != v},  # the forms (not the symbols as is)
        "consonants": "".join(CONSONANTS),
        "buttons": symbol_buttons(),
    }


def buttons_with_ipa() -> dict:
    """{buttons: [{ipa, text}]}: the buttons (symbol_buttons), for the forms and the student view."""
    return {"buttons": symbol_buttons()}
