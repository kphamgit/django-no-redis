"""IPA Cloze questions (format 16): the student types a word's sounds in shorthand, between slashes.

Shorthand (api/ipa_aliases.json): vowel sounds and some consonants are spelled with the list's keys
("ee" = iː, "sh" = ʃ), and the consonant letters in CONSONANTS stand for themselves. An entry that
maps an IPA symbol to itself ("ɪ": "ɪ") lets that symbol be typed as is, with a button for it. So "piːs"
(piece) is written /pees/. Nothing else may be typed, apart from spaces (ignored) and stress marks
(' or ˈ, ˌ). Keys are matched longest first, and case matters.

Content: the English sentence, with each blank's word and its answer in square brackets, separated
by "|", slashes included:
    "I [miss | /mɪs/] my family."
Students see the sentence ("I miss my family.") with a box under "miss" for its sounds. A blank may
list several right answers with "*": "[piece | /pees/*/peez/]".

The answer key is made from the content when the question is saved (QuestionSerializer), never
typed: the blanks' answers, as written, joined with "|" ("/mɪs/|/sheep/"). The student app sends the
answers the same way ("|" can't be typed into a blank).

Grading, per blank (5 points each): the student's answer and the key are both turned into IPA
(`to_ipa`) and compared, so two spellings of the same sounds are both right. The slashes are
required ("pees" is wrong), stress marks must match the key, and an answer that isn't valid
shorthand is wrong.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

IPA_CLOZE_FORMAT = 16
SEPARATOR = "|"
ALTERNATIVES = "*"
POINTS_PER_BLANK = 5

ALIASES_PATH = Path(__file__).with_name("ipa_aliases.json")
# Consonant letters that are their own IPA symbol (g is IPA ɡ). Not c, q, x, y: they'd be ambiguous.
CONSONANTS = {**{c: c for c in "bdfhjklmnprstvwz"}, "g": "ɡ"}
STRESS = {"'": "ˈ", "’": "ˈ", "ˈ": "ˈ", "ˌ": "ˌ"}

_BLANK = re.compile(r"\[([^\[\]]*)\]")
_aliases_cache: tuple[float, dict[str, str]] | None = None


def aliases() -> dict[str, str]:
    """The shorthand list, read again when the file changes."""
    global _aliases_cache
    mtime = ALIASES_PATH.stat().st_mtime
    if _aliases_cache is None or _aliases_cache[0] != mtime:
        raw = json.loads(ALIASES_PATH.read_text(encoding="utf-8"))
        table = {
            unicodedata.normalize("NFC", k): "".join(v) if isinstance(v, list) else str(v)
            for k, v in raw.items() if not k.startswith("_")
        }
        _aliases_cache = (mtime, table)
    return _aliases_cache[1]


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
    keys = sorted(table, key=len, reverse=True)
    out, i = [], 0
    while i < len(text):
        if text[i].isspace():
            i += 1
            continue
        key = next((k for k in keys if text.startswith(k, i)), None)
        if key:
            out.append(table[key])
            i += len(key)
        elif text[i] in CONSONANTS:
            out.append(CONSONANTS[text[i]])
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
    """The answer key stored with the question: the blanks, as written, joined with "|"."""
    return SEPARATOR.join(blanks(content))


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
        right = {_ipa_or_none(a) for a in expected.split(ALTERNATIVES)} - {None}
        ok = bool(right) and _ipa_or_none(given) in right
        results.append({
            "user_answer": given.strip(),
            "answer_key": expected.split(ALTERNATIVES)[0].strip(),
            "error_flag": not ok,
            "score": POINTS_PER_BLANK if ok else 0,
            "note": None if ok else answer_note(given),  # why it couldn't be read, e.g. "i" for ɪ
        })
    return {
        "error_flag": any(r["error_flag"] for r in results),
        "score": sum(r["score"] for r in results),
        "cloze_question_results": results,
    }


def symbol_buttons() -> list[str]:
    """What can be a button, in the list's order: the IPA symbols typed as is (entries that map a
    symbol to itself, "ɪ": "ɪ") and the multi-letter shorthand (digraphs and diphthongs: "ee", "sh",
    "ay"…). A button types its text. The teacher form shows them all; each question's students see
    the ones the teacher ticked (clean_options)."""
    return [k for k, v in aliases().items() if k == v or len(k) > 1]


def clean_options(options) -> dict:
    """A question's scoring_options as saved: {"ipa_buttons": [...]}, the symbol buttons its students
    see, kept only if the list lets them be typed as is (symbol_buttons), in the order chosen."""
    chosen = (options or {}).get("ipa_buttons") if isinstance(options, dict) else None
    allowed = set(symbol_buttons())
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
        "aliases": aliases(),
        "consonants": "".join(CONSONANTS),
        "buttons": symbol_buttons(),
    }


def buttons_with_ipa() -> dict:
    """{buttons, ipa}: the buttons (symbol_buttons) and what each stands for, for hover hints."""
    table = aliases()
    buttons = symbol_buttons()
    return {"buttons": buttons, "ipa": {b: table[b] for b in buttons}}
