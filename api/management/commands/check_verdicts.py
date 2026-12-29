"""Checks the app's scoring against the teacher's verdicts (teacher app: Utils → Live Recordings and
Quiz Question Recordings).

1. Collect: copies every judged take from S3 (the recording, the app's result, the teacher's verdict
   and, for Shadowing, the reference audio) into a local archive, so the takes outlive S3's 30-day
   rule. A verdict changed since the last run is fetched again. Nothing in S3 changes.
2. Compare: for every check the teacher judged (a Phonics item; a Shadowing take's melody and each
   targeted link; a Slow Speaking take's words ending with the target sound and each break), whether the app said the same, as it scored the take then and, with --rescore,
   as the scorers score it now (PhonicsAnalyser / VoiceAnalyzer at VOICE_ANALYZER_URL, as Django
   uses them). The report gives the agreement per source and per check, then every disagreement.
3. History: each run adds a line to <archive>/history.jsonl; the report ends with the earlier runs,
   to see the agreement go up (or down) as the scorers change.

    python manage.py check_verdicts                # production's takes (S3 root ""), as scored then
    python manage.py check_verdicts --rescore      # and as the scorers score them now
    python manage.py check_verdicts --root dev/    # the takes made locally
    python manage.py check_verdicts --no-fetch     # only the archive, without reading S3
    python manage.py check_verdicts --source live_phonics --source phonics_questions
    python manage.py check_verdicts --source live_vn_phonics --root dev/   # only Vietnamese Phonics
    python manage.py check_verdicts --source slow_speaking_questions       # only Slow Speaking questions
    python manage.py check_verdicts --source live_slow_speaking            # only live Slow Speaking

The archive holds students' recordings: it's kept out of git (.gitignore) and stays on this computer.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone as dt_timezone
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from api import ipa_views as iv
from api import phonics_views as pv
from api import shadowing_views as sv
from api import slow_speaking_views as ssv

JUDGEMENT = ".judgement.json"


def _relative(prefix):
    """A prefix as defined in the views (with this server's root), without the root."""
    root = settings.SHADOWING_S3_ROOT
    return prefix[len(root):] if root and prefix.startswith(root) else prefix


# name: (label, S3 folder without the root)
SOURCES = {
    "phonics_questions": ("Phonics quiz questions", _relative(pv.STUDENT_PHONICS_QUESTION_RECORDINGS_PREFIX)),
    "live_phonics": ("Live Phonics", _relative(pv.STUDENT_RECORDINGS_PREFIX)),
    "live_vn_phonics": ("Live VN Phonics", _relative(pv.STUDENT_RECORDINGS_PREFIX)),
    "shadowing_questions": ("Shadowing quiz questions", _relative(sv.STUDENT_SHADOWING_QUESTION_RECORDINGS_PREFIX)),
    "live_shadowing": ("Live Shadowing", _relative(sv.STUDENT_RECORDINGS_PREFIX)),
    "live_ipa": ("Live IPA", _relative(iv.STUDENT_IPA_RECORDINGS_PREFIX)),
    "slow_speaking_questions": ("Slow Speaking quiz questions",
                                _relative(ssv.STUDENT_SLOW_SPEAKING_QUESTION_RECORDINGS_PREFIX)),
    "live_slow_speaking": ("Live Slow Speaking", _relative(ssv.STUDENT_RECORDINGS_PREFIX)),
}
SLOW_SPEAKING_SOURCES = {"slow_speaking_questions", "live_slow_speaking"}
# Live English and Vietnamese Phonics takes share one S3 folder: each source keeps only its own
# language's, by the voice the exercise was sent with (older takes, without it, are English).
LIVE_PHONICS_SOURCES = {"live_phonics", "live_vn_phonics"}


def is_vietnamese_take(record):
    return ((record or {}).get("exercise") or {}).get("voice") == "voiced_vietnamese"


def belongs_to(name, record):
    """Whether a take (its .json record, None if not kept) belongs to source `name`."""
    if name not in LIVE_PHONICS_SOURCES:
        return True
    return is_vietnamese_take(record) == (name == "live_vn_phonics")


PHONICS_RIGHT_SCORE = 70  # a live Phonics sound counts as said right from 70 (Good), as on the review page


@dataclass
class Check:
    source: str
    take: str            # the take's file name in the archive, without extension
    who: str
    what: str            # e.g. '"is"', "melody", "link make_it"
    teacher: bool
    then: bool | None    # the app, as it scored the take (None: it didn't check this)
    now: bool | None     # the app now (--rescore), None otherwise or when it didn't check it
    detail_then: str
    detail_now: str
    comment: str


def _ok(value):
    return {True: "right", False: "wrong", None: "not checked"}[value]


# --- the app's checks, from a result ----------------------------------------------------------------

def phonics_question_checks(result):
    """{index: (passed, detail)} for the scored items of a Phonics question's result."""
    out = {}
    for it in (result or {}).get("items") or []:
        if not it.get("counts"):
            continue
        heard = "nothing" if it.get("missing") or not it.get("heard_phonemes") else "/" + " ".join(it["heard_phonemes"]) + "/"
        out[it.get("index")] = (bool(it.get("passed")), f"heard {heard}")
    return out


def slow_speaking_checks(result):
    """The app's checks of a Slow Speaking result: {("word", index): (passed, detail)} for each word
    ending with a target sound, and {("break", index): (separated, detail)} for each target break it
    could judge (one it couldn't tell, verdict null, isn't a check; nor is a break that isn't a
    target, counts false)."""
    out = {}
    for it in (result or {}).get("items") or []:
        if not it.get("counts"):
            continue
        heard = it.get("target_heard")
        detail = ("not heard" if it.get("missing") else "no ending" if heard == ""
                  else f"heard /{heard}/" if heard else "")
        out[("word", it.get("index"))] = (bool(it.get("passed")), detail)
    for b in (result or {}).get("breaks") or []:
        if b.get("verdict") not in ("separated", "joined") or b.get("counts") is False:
            continue
        ms = b.get("break_ms")
        detail = b["verdict"] + (f", {round(ms)} ms" if isinstance(ms, (int, float)) else "")
        out[("break", b.get("index"))] = (b["verdict"] == "separated", detail)
    return out


def live_phonics_checks(score):
    """{index (1-based): (right, detail)} from a live take's score summary (see _score_summary). With
    a target sound (the take was scored as a question) the question's pass/fail decides, and the
    practice items (counts False) aren't checked."""
    out = {}
    for i, s in enumerate((score or {}).get("sounds") or [], start=1):
        if s.get("counts") is False:
            continue
        n = s.get("score")
        right = (not s.get("missing") and n is not None
                 and (s["passed"] if isinstance(s.get("passed"), bool) else n >= PHONICS_RIGHT_SCORE))
        out[i] = (right, "not heard" if s.get("missing") or n is None else f"{round(n)} ({s.get('grade')})")
    return out


_LINK_LINE = re.compile(r"^(\S+): (linked|not linked)(?: \((.*)\))?$")


def shadowing_checks(melody_pct, links_text):
    """({"melody": (good, detail)} + {"link <pair>": (linked, detail)}) as the review pages read them:
    the melody is good from 50%, a link as the linking text says."""
    out = {}
    if melody_pct is not None:
        out["melody"] = (melody_pct >= 50, f"{round(melody_pct)}%")
    for line in (links_text or "").splitlines():
        m = _LINK_LINE.match(line.strip())
        if m:
            out[f"link {m.group(1)}"] = (m.group(2) == "linked", m.group(3) or m.group(2))
    return out


def shadowing_evaluation_checks(evaluation):
    melody = (evaluation.get("word_stress_check") or {}).get("pitch_direction_score_pct")
    return shadowing_checks(melody, sv._link_assessment(evaluation))


def teacher_shadowing(verdict):
    out = {}
    if verdict.get("melody") is not None:
        out["melody"] = verdict["melody"]
    for link in verdict.get("links") or []:
        if link.get("linked") is not None:
            out[f"link {link['pair']}"] = link["linked"]
    return out


# --- rescoring ---------------------------------------------------------------------------------------

def _error_text(response):
    try:
        return json.loads(response.content).get("error") or str(response.status_code)
    except ValueError:
        return str(response.status_code)


def rescore_phonics_question(record, audio):
    form = {"target": pv.question_target(record["content"]), "target_sound": record.get("target_sound") or pv.DEFAULT_TARGET_SOUND}
    result, error = pv._analyser("POST", "/api/v1/phonics/score-question", data=form,
                                 files={"audio": ("recording.wav", audio, "audio/wav")})
    if error:
        raise RuntimeError(_error_text(error))
    return phonics_question_checks(result)


def live_phonics_request(exercise):
    """(drill type, form) as the student app's scorePhonicsTake sends a live take."""
    letters = exercise.get("letters") or []
    voices = [(exercise.get("voices") or [None] * len(letters))[i] or exercise.get("voice") for i in range(len(letters))]
    if exercise.get("target_sound"):
        target = ", ".join(f"{l}{pv.VOICELESS_MARKER}" if v == "voiceless" else l for l, v in zip(letters, voices))
        return "question", {"target": target, "target_sound": exercise["target_sound"]}
    if letters and all(v == "vietnamese_clipped" for v in voices):
        return "viet_clipped", {"target": ", ".join(letters)}  # Vietnamese Phonics: "t" said "tờ"
    all_voiceless = all(v == "voiceless" for v in voices)
    has_voiceless = any(v == "voiceless" for v in voices)
    several = len(letters) > 1
    all_words = several and not has_voiceless and not any(pv._is_letter_or_digraph(l) for l in letters)
    target = ", ".join(f"{l}{pv.VOICELESS_MARKER}" if v == "voiceless" else l for l, v in zip(letters, voices)) \
        if has_voiceless and not all_voiceless else ", ".join(letters)
    drill = ("voiceless_repeat" if several else "voiceless") if all_voiceless else \
        "word_drill" if all_words else "repeat" if several else "single"
    form = {"target": target}
    if drill == "single":
        form["mode"] = "auto"
    return drill, form


def rescore_live_phonics(record, audio):
    exercise = record.get("exercise") or {}
    if not exercise.get("letters"):
        raise RuntimeError("what was sent wasn't kept")
    drill, form = live_phonics_request(exercise)
    result, error = pv._analyser("POST", pv._DRILL_ENDPOINTS[drill], data=form,
                                 files={"audio": ("recording.wav", audio, "audio/wav")})
    if error:
        raise RuntimeError(_error_text(error))
    if drill == "question":
        result = pv.question_as_drill(result)
    return live_phonics_checks(pv._score_summary(json.dumps(result)))


def rescore_live_ipa(record, audio):
    """As the student app scores a live IPA take: the items sent, joined, and the target sound.
    Takes kept since 2026-12-28 also have the items in plain IPA (exact_items: "ʃ-iː-p"), which
    read the same whatever the alias list says; those are used when every item has one, else the
    items as the teacher typed them (read with today's alias list)."""
    exercise = record.get("exercise") or {}
    if not exercise.get("items"):
        raise RuntimeError("what was sent wasn't kept")
    exact = exercise.get("exact_items") or []
    items = exact if exact and len(exact) == len(exercise["items"]) and all(exact) else exercise["items"]
    form = {"target": ", ".join(items)}
    if exercise.get("target_sound"):
        form["target_sound"] = exercise["target_sound"]
    result, error = pv._analyser("POST", "/api/v1/phonics/ipa/score", data=form,
                                 files={"audio": ("recording.wav", audio, "audio/wav")})
    if error:
        raise RuntimeError(_error_text(error))
    return live_phonics_checks(pv._score_summary(json.dumps(result)))


def live_slow_speaking_result(score):
    """A live take's score summary (slow_speaking_views.score_summary: words and breaks in order,
    without indexes) as a result: words numbered from 1, breaks from 0 (the word each follows), as
    VoiceAnalyzer numbers them and the teacher's verdicts do."""
    score = score or {}
    breaks = []
    for i, b in enumerate(score.get("breaks") or []):
        word1, _, word2 = str(b.get("pair") or "").partition("_")
        breaks.append({**b, "index": i, "word1": word1, "word2": word2})
    return {"items": [{**w, "index": i} for i, w in enumerate(score.get("words") or [], start=1)], "breaks": breaks}


def slow_speaking_form(name, record):
    """The sentence and target sound(s) a take was scored with, and for a live take its target breaks
    (none kept: every break counts): a question's, or what was sent live."""
    if name == "live_slow_speaking":
        exercise = record.get("exercise") or {}
        form = {"sentence": exercise.get("sentence") or "", "target_sound": exercise.get("target_sound") or ""}
        if isinstance(exercise.get("target_breaks"), list):
            form["target_breaks"] = ",".join(str(i) for i in exercise["target_breaks"])
        return form
    form = {"sentence": record.get("content") or "", "target_sound": record.get("target_sound") or ""}
    targets = (record.get("scoring_options") or {}).get("target_breaks")
    if isinstance(targets, list):
        form["target_breaks"] = ",".join(str(i) for i in targets)
    return form


def rescore_slow_speaking(form, audio):
    """As Django scores a Slow Speaking take: the sentence and its target sound(s)."""
    if not form["sentence"] or not form["target_sound"]:
        raise RuntimeError("what was sent wasn't kept")
    result, error = pv._analyser("POST", "/api/v1/slow-speaking/score", data=form,
                                 files={"audio": ("recording.wav", audio, "audio/wav")})
    if error:
        raise RuntimeError(_error_text(error))
    return slow_speaking_checks(result)


def rescore_shadowing(sentence, options, reference, reference_key, audio):
    name = "reference.wav" if reference_key.endswith(".wav") else "reference.mp3"
    evaluation, error = sv._evaluate(sentence, options, reference, name, audio)
    if error:
        raise RuntimeError(_error_text(error))
    return shadowing_evaluation_checks(evaluation)


# --- the command -------------------------------------------------------------------------------------

class Command(BaseCommand):
    help = "Check the app's Phonics, Shadowing and Slow Speaking scoring against the teacher's verdicts."

    def add_arguments(self, parser):
        parser.add_argument("--root", choices=["", "dev/"], default="",
                            help='S3 root: "" (production, the default) or "dev/".')
        parser.add_argument("--archive", default=str(Path(settings.BASE_DIR) / "verdict_archive"),
                            help="Where the judged takes are kept (default: verdict_archive/ in this project).")
        parser.add_argument("--source", action="append", choices=list(SOURCES),
                            help="Only these sources (all when left out).")
        parser.add_argument("--no-fetch", action="store_true", help="Don't read S3: only what's archived.")
        parser.add_argument("--rescore", action="store_true",
                            help="Also score every take with the scorers as they are now.")
        parser.add_argument("--no-history", action="store_true", help="Don't add this run to history.jsonl.")

    def handle(self, *args, root, archive, source, no_fetch, rescore, no_history, **options):
        self.root = root
        self.base = Path(archive) / (root.rstrip("/") or "production")
        self.base.mkdir(parents=True, exist_ok=True)
        sources = source or list(SOURCES)
        when = datetime.now(dt_timezone.utc)
        self.stdout.write(f"Verdict check: {'production' if not root else root} takes, "
                          f"{when.astimezone():%d %b %Y %H:%M}. Archive: {self.base}")

        if not no_fetch:
            for name in sources:
                self.fetch(name)

        checks, problems, counts = [], [], {}
        for name in sources:
            c, p, n = self.compare(name, rescore)
            checks += c
            problems += p
            counts[name] = n
        self.report(sources, checks, problems, counts, rescore)

        if not no_history:
            self.add_history(when, sources, checks, counts, rescore)
        self.show_history()

    # 1. collect

    def fetch(self, name):
        label, folder = SOURCES[name]
        prefix = self.root + folder
        s3, bucket = sv._s3(), settings.AWS_STORAGE_BUCKET_NAME
        verdicts = [o for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
                    for o in page.get("Contents", []) if o["Key"].endswith(JUDGEMENT)]
        new = updated = failed = other = 0
        for o in verdicts:
            rel = o["Key"][len(prefix):-len(JUDGEMENT)]
            local = self.base / name / rel
            verdict_file = local.with_name(local.name + JUDGEMENT)
            try:
                if name in LIVE_PHONICS_SOURCES:
                    # The other language's take: left to its own source.
                    kept = local.with_name(local.name + ".json")
                    record = json.loads(kept.read_text()) if kept.exists() else self.record_from_s3(s3, f"{prefix}{rel}.json")
                    if not belongs_to(name, record):
                        other += 1
                        continue
                local.parent.mkdir(parents=True, exist_ok=True)
                if not local.with_name(local.name + ".wav").exists():
                    self.download(s3, f"{prefix}{rel}.wav", local.with_name(local.name + ".wav"))
                    new += 1
                record_file = local.with_name(local.name + ".json")
                if not record_file.exists():
                    record = self.record_from_s3(s3, f"{prefix}{rel}.json") or (
                        self.live_shadowing_row(f"{prefix}{rel}.wav") if name == "live_shadowing" else None)
                    if record is not None:
                        record_file.write_text(json.dumps(record, ensure_ascii=False, indent=2, default=str))
                stamp = o["LastModified"].isoformat()
                stamp_file = local.with_name(local.name + ".judged_at")
                if not verdict_file.exists() or (stamp_file.read_text() if stamp_file.exists() else "") != stamp:
                    if verdict_file.exists():
                        updated += 1
                    self.download(s3, o["Key"], verdict_file)
                    stamp_file.write_text(stamp)
                if "shadowing" in name:
                    self.fetch_reference(s3, record_file)
            except Exception as e:
                failed += 1
                self.stderr.write(f"  {label}: can't copy {prefix}{rel}: {e}")
        self.stdout.write(f"  {label}: {len(verdicts) - other} judged in S3, {new} new copied, {updated} verdicts updated"
                          + (f", {failed} failed" if failed else ""))

    @staticmethod
    def download(s3, key, path):
        body = s3.get_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=key)["Body"].read()
        path.write_bytes(body)

    @staticmethod
    def record_from_s3(s3, key):
        try:
            return json.loads(s3.get_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=key)["Body"].read())
        except Exception:  # not there (an older take): tried again next run
            return None

    def live_shadowing_row(self, recording_key):
        """A live Shadowing take saved before its .json was: its students_shadowing row (only found
        when this database is the one the take was made with)."""
        from api.models import StudentShadowing

        row = StudentShadowing.objects.filter(recording_s3_key=recording_key).first()
        if row is None:
            return None
        evaluation = row.evaluation or {}
        return {
            "saved_at": row.created_at.isoformat(), "recording": recording_key, "take_id": row.pk,
            "user_name": row.user_name, "shadowing_id": row.shadowing_id, "attempt": row.attempt,
            "sentence": row.sentence, "reference_s3_key": row.reference_s3_key, "options": row.options,
            "melody_score_pct": row.melody_score_pct,
            "words_link_assessment": row.words_link_assessment or sv._link_assessment(evaluation),
            "heard_transcript": (evaluation.get("summary") or {}).get("heard_transcript") or "",
            "evaluation": evaluation,
        }

    def fetch_reference(self, s3, record_file):
        if not record_file.exists():
            return
        key = json.loads(record_file.read_text()).get("reference_s3_key") or ""
        if not key:
            return
        path = self.base / "references" / key
        if path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.download(s3, key, path)
        except Exception as e:  # gone (S3's rule): the take can still be compared, not rescored
            self.stderr.write(f"  can't copy the reference {key}: {e}")

    # 2. compare

    def compare(self, name, rescore):
        """(checks, problems, number of judged takes) for one source, from the archive."""
        label = SOURCES[name][0]
        checks, problems, takes = [], [], 0
        for verdict_file in sorted((self.base / name).rglob("*" + JUDGEMENT)):
            stem = verdict_file.name[:-len(JUDGEMENT)]
            record_file = verdict_file.with_name(stem + ".json")
            take = str(verdict_file.relative_to(self.base / name))[:-len(JUDGEMENT)]
            verdict = json.loads(verdict_file.read_text())
            if not record_file.exists():
                problems.append(f"{label} {take}: the app's result wasn't kept, nothing to compare")
                continue
            record = json.loads(record_file.read_text())
            if not belongs_to(name, record):
                continue  # archived before the languages were split: the other source's
            takes += 1
            audio_file = verdict_file.with_name(stem + ".wav")
            try:
                then, mine, who, rescorer = self.take_checks(name, record, verdict)
            except Exception as e:
                problems.append(f"{label} {take}: can't read it ({e})")
                continue
            now = {}
            if rescore:
                try:
                    now = rescorer(audio_file.read_bytes())
                except Exception as e:
                    problems.append(f"{label} {take}: rescoring failed: {e}")
                self.stdout.write(f"  rescored {label} {take}", ending="\r")
            for what, teacher in mine.items():
                t, n = then.get(what), now.get(what)
                checks.append(Check(
                    source=name, take=take, who=who, what=what, teacher=teacher,
                    then=None if t is None else t[0], now=None if n is None else n[0],
                    detail_then="" if t is None else t[1], detail_now="" if n is None else n[1],
                    comment=(verdict.get("comment") or "").strip(),
                ))
        return checks, problems, takes

    def take_checks(self, name, record, verdict):
        """(the app's checks then, the teacher's, who, a function that rescores the recording).
        Checks are keyed by what's checked: '#2 "is"' for a Phonics item, "melody" or "link make_it",
        '#2 "is"' or 'break "he | is"' for Slow Speaking."""
        if name in SLOW_SPEAKING_SOURCES:
            live = name == "live_slow_speaking"
            result = live_slow_speaking_result(record.get("score")) if live else record.get("result") or {}
            form = slow_speaking_form(name, record)
            words = {it.get("index"): (it.get("target") or "").lower() for it in result.get("items") or []}
            pairs = {b.get("index"): f'{(b.get("word1") or "").lower()} | {(b.get("word2") or "").lower()}'
                     for b in result.get("breaks") or []}
            if live and not pairs:  # handed in without a score: the breaks between the words sent
                sent = [w.lower() for w in (record.get("exercise") or {}).get("words") or []]
                pairs = {i: f"{a} | {b}" for i, (a, b) in enumerate(zip(sent, sent[1:]))}
            # Only the target breaks are checks (takes sent or saved before target breaks: every break).
            targets = ((record.get("exercise") or {}) if live else (record.get("scoring_options") or {})).get("target_breaks")
            counted = set(targets) if isinstance(targets, list) else set(pairs)

            def key(check):
                kind, i = check
                return f'#{i} "{words.get(i, "")}"' if kind == "word" else f'break "{pairs.get(i, "")}"'
            app = slow_speaking_checks(result)
            then = {key(k): v for k, v in app.items()}
            mine = {key(("word", w["index"])): w["said_correctly"] for w in verdict.get("words") or []
                    if w.get("said_correctly") is not None and ("word", w.get("index")) in app}
            mine.update({key(("break", b["index"])): b["separated"] for b in verdict.get("breaks") or []
                         if b.get("separated") is not None and b.get("index") in pairs
                         and b.get("index") in counted})  # also one the app couldn't tell
            heard = {key(("word", w["index"])): w.get("heard") for w in verdict.get("words") or [] if w.get("heard")}
            if heard:
                verdict["comment"] = "; ".join([f"{k} you heard {v}" for k, v in heard.items()]
                                               + ([verdict.get("comment")] if verdict.get("comment") else []))
            who = record.get("user_name", "?") if live else record.get("student", {}).get("username", "?")

            def rescored(audio):
                return {key(k): v for k, v in rescore_slow_speaking(form, audio).items()}
            return then, mine, f"{who} · {form['sentence'][:50]}", rescored

        if name in ("phonics_questions", "live_ipa") or name in LIVE_PHONICS_SOURCES:
            if name == "phonics_questions":
                items = {it.get("index"): it.get("target") for it in (record.get("result") or {}).get("items") or []}
                app = phonics_question_checks(record.get("result"))
                who = record.get("student", {}).get("username", "?")
                rescorer = lambda audio: phonics_question_checks_now(record, audio)  # noqa: E731
            else:
                sounds = (record.get("score") or {}).get("sounds") or []
                items = {i: s.get("target") for i, s in enumerate(sounds, start=1)}
                app = live_phonics_checks(record.get("score"))
                who = record.get("user_name", "?")
                rescore_live = rescore_live_ipa if name == "live_ipa" else rescore_live_phonics
                rescorer = lambda audio: rescore_live(record, audio)  # noqa: E731

            def key(i):
                return f'#{i} "{(items.get(i) or "").lower()}"'
            then = {key(i): v for i, v in app.items()}
            mine = {key(w["index"]): w["said_correctly"] for w in verdict.get("words") or []
                    if w.get("said_correctly") is not None and w.get("index") in app}
            heard = {key(w["index"]): w.get("heard") for w in verdict.get("words") or [] if w.get("heard")}
            if heard:
                verdict["comment"] = "; ".join([f"{k} you heard {v}" for k, v in heard.items()]
                                               + ([verdict.get("comment")] if verdict.get("comment") else []))

            def rescored(audio):
                return {key(i): v for i, v in rescorer(audio).items()}
            return then, mine, who, rescored

        # Shadowing
        if name == "shadowing_questions":
            sentence = sv._clean_sentence(record.get("content") or "")
            options = sv._options_from(record.get("scoring_options") or {})
            who = record.get("student", {}).get("username", "?")
        else:
            sentence = record.get("sentence") or ""
            options = record.get("options") or {}
            who = record.get("user_name", "?")
        ref_key = record.get("reference_s3_key") or ""
        then = shadowing_checks(record.get("melody_score_pct"), record.get("words_link_assessment"))
        mine = {k: v for k, v in teacher_shadowing(verdict).items() if k in then}

        def rescored(audio):
            reference = None
            if ref_key:
                path = self.base / "references" / ref_key
                if not path.exists():
                    raise RuntimeError("its reference audio wasn't kept")
                reference = path.read_bytes()
            return rescore_shadowing(sentence, options, reference, ref_key, audio)
        return then, mine, f"{who} · {sentence[:50]}", rescored

    # 3. report

    def report(self, sources, checks, problems, counts, rescore):
        self.stdout.write("\n" + " " * 80, ending="\r")

        def agreed(cs, attr):
            scored = [c for c in cs if getattr(c, attr) is not None]
            same = sum(getattr(c, attr) == c.teacher for c in scored)
            return f"{same} of {len(scored)}" + (f" ({round(100 * same / len(scored))}%)" if scored else "")

        head = f"{'':26}{'takes':>6}{'checks':>8}   {'app agreed (as scored)':<24}" + ("app agreed (rescored now)" if rescore else "")
        self.stdout.write(self.style.MIGRATE_HEADING("\nAgreement with your verdicts"))
        self.stdout.write(head)
        for name in sources + ["all"]:
            cs = checks if name == "all" else [c for c in checks if c.source == name]
            takes = sum(counts.values()) if name == "all" else counts[name]
            label = "All" if name == "all" else SOURCES[name][0]
            self.stdout.write(f"{label:26}{takes:>6}{len(cs):>8}   {agreed(cs, 'then'):<24}"
                              + (agreed(cs, "now") if rescore else ""))

        self.stdout.write(self.style.MIGRATE_HEADING("\nBy check"))
        groups = {}
        for c in checks:
            what = re.sub(r"^#\d+ ", "", c.what)  # Phonics: by word, wherever it is in the take
            groups.setdefault((c.source, what), []).append(c)
        for (source, what), cs in sorted(groups.items()):
            self.stdout.write(f"  {SOURCES[source][0]:26}{what:24}{agreed(cs, 'then'):<16}"
                              + (agreed(cs, "now") if rescore else ""))

        attr = "now" if rescore else "then"
        wrong = [c for c in checks if getattr(c, attr) is not None and getattr(c, attr) != c.teacher]
        self.stdout.write(self.style.MIGRATE_HEADING(
            f"\nDisagreements ({'as rescored now' if rescore else 'as scored'}): {len(wrong)}"))
        for c in wrong:
            detail = c.detail_now if rescore else c.detail_then
            changed = "" if not rescore or c.then == c.now else f" (then: {_ok(c.then)})"
            self.stdout.write(f"  {SOURCES[c.source][0]} · {c.take} · {c.who}\n"
                              f"    {c.what}: you said {_ok(c.teacher)}, the app {_ok(getattr(c, attr))}"
                              f" ({detail}){changed}" + (f"\n    comment: {c.comment}" if c.comment else ""))
        if rescore:
            fixed = [c for c in checks if c.then is not None and c.now is not None and c.then != c.teacher and c.now == c.teacher]
            broken = [c for c in checks if c.then is not None and c.now is not None and c.then == c.teacher and c.now != c.teacher]
            self.stdout.write(f"\nSince the takes were scored: {len(fixed)} checks now agree that didn't, "
                              f"{len(broken)} no longer agree.")
        if problems:
            self.stdout.write(self.style.MIGRATE_HEADING(f"\nNot compared: {len(problems)}"))
            for p in problems:
                self.stdout.write(f"  {p}")

    def add_history(self, when, sources, checks, counts, rescore):
        def tally(cs, attr):
            scored = [c for c in cs if getattr(c, attr) is not None]
            return {"agreed": sum(getattr(c, attr) == c.teacher for c in scored), "checks": len(scored)}
        line = {
            "run_at": when.isoformat(),
            "rescored": rescore,
            "sources": {name: {"takes": counts[name],
                               "then": tally([c for c in checks if c.source == name], "then"),
                               **({"now": tally([c for c in checks if c.source == name], "now")} if rescore else {})}
                        for name in sources},
        }
        with open(self.base / "history.jsonl", "a") as f:
            f.write(json.dumps(line) + "\n")

    def show_history(self):
        path = self.base / "history.jsonl"
        if not path.exists():
            return
        runs = [json.loads(l) for l in path.read_text().splitlines() if l.strip()][-10:]
        self.stdout.write(self.style.MIGRATE_HEADING("\nRuns (newest last)"))
        for run in runs:
            parts = []
            for name, s in run["sources"].items():
                r = s.get("now") or s["then"]
                if r["checks"]:
                    parts.append(f"{SOURCES[name][0]} {r['agreed']}/{r['checks']}")
            when = datetime.fromisoformat(run["run_at"]).astimezone()
            self.stdout.write(f"  {when:%d %b %Y %H:%M} {'rescored' if run['rescored'] else 'as scored'}: "
                              + (", ".join(parts) or "nothing judged"))


def phonics_question_checks_now(record, audio):
    try:
        return rescore_phonics_question(record, audio)
    except ValueError as e:  # the question's content can't be scored any more
        raise RuntimeError(str(e)) from e
