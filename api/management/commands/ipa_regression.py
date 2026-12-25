"""manage.py ipa_regression: score the teacher's saved IPA tests again and show what changed.

The tests are takes the teacher saved from the IPA tab's former "Test it myself" (no new ones are made):
the recording, what the app said then, and optionally how the teacher said each item (right, or
wrong on purpose). A run:

1. Copies the tests not copied yet from S3 (audios/teacher_ipa_tests/, dev/... for development)
   into <archive>/<production|dev>/ipa_tests/, so they're on this computer.
2. Scores each again with the scorer as it is now (VoiceAnalyzer must be running).
3. Reports, item by item, the score then and now, every pass/fail that changed, and how often the
   app agrees with the teacher's "what I actually said", then and now.

    python manage.py ipa_regression                 # production tests
    python manage.py ipa_regression --root dev/     # tests saved in development
    python manage.py ipa_regression --no-fetch      # only what's already copied
    python manage.py ipa_regression --test 20261218 # only the tests whose name contains this

Use it before and after a change to the IPA scorer: what moved, and whether it moved the right way.
A pass is 70 or more (the IPA drill's own pass mark). With a target sound only the items that
have it are judged; the others are practice and left out.
"""

from __future__ import annotations

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from api import phonics_views as pv

TESTS_FOLDER = "audios/teacher_ipa_tests/"
PASS_SCORE = 70.0


def items_of(result):
    """{index: (target, score, passed, counts)} from an IPA reply (missing items: score None)."""
    out = {}
    for o in (result or {}).get("occurrences") or []:
        if not isinstance(o, dict) or not isinstance(o.get("index"), int):
            continue
        missing = bool(o.get("missing"))
        score = None if missing else o.get("score")
        passed = score is not None and score >= PASS_SCORE
        out[o["index"]] = (str(o.get("target") or ""), score, passed, o.get("counts") is not False)
    return out


def compare(test, now):
    """Rows for one test: (index, target, then, now, expected) per judged item, where then/now are
    (score, passed) or None (not in that result) and expected is the teacher's True/False/None."""
    then_items = items_of(test.get("result"))
    now_items = items_of(now)
    expected = {e["index"]: e["said_correctly"] for e in test.get("expected") or []}
    rows = []
    for index in sorted(set(then_items) | set(now_items)):
        t, n = then_items.get(index), now_items.get(index)
        if not (t and t[3]) and not (n and n[3]):  # practice both times
            continue
        rows.append((index, (n or t)[0], t and (t[1], t[2]), n and (n[1], n[2]), expected.get(index)))
    return rows


def rescore(test, audio):
    form = {"target": test["target"]}
    if test.get("target_sound"):
        form["target_sound"] = test["target_sound"]
    result, error = pv._analyser("POST", "/api/v1/phonics/ipa/score", data=form,
                                 files={"audio": ("recording.wav", audio, "audio/wav")})
    if error:
        raise RuntimeError(json.loads(error.content).get("error") or "scoring failed")
    return result


def _cell(v):
    if v is None:
        return "—"
    score, passed = v
    return "not heard ✗" if score is None else f"{score:5.1f} {'✓' if passed else '✗'}"


class Command(BaseCommand):
    help = "Score the teacher's saved IPA tests again and show what changed (see the module doc)."

    def add_arguments(self, parser):
        parser.add_argument("--root", choices=["", "dev/"], default="",
                            help='S3 root: "" (production, the default) or "dev/".')
        parser.add_argument("--archive", default=str(Path(settings.BASE_DIR) / "verdict_archive"),
                            help="Where the tests are copied (default: verdict_archive/ in this project).")
        parser.add_argument("--no-fetch", action="store_true", help="Don't read S3: only what's copied.")
        parser.add_argument("--test", help="Only the tests whose name contains this.")

    def handle(self, *args, root, archive, no_fetch, test, **options):
        folder = Path(archive) / ("dev" if root else "production") / "ipa_tests"
        folder.mkdir(parents=True, exist_ok=True)
        out = self.stdout.write
        if not no_fetch:
            listed, copied = self.fetch(root + TESTS_FOLDER, folder)
            out(f"IPA tests in S3 ({root or 'production'}): {listed}, {copied} new copied to {folder}")

        tests = sorted(p for p in folder.glob("*.json") if not test or test in p.stem)
        if not tests:
            out("No saved IPA tests" + (f' matching "{test}"' if test else "") + ".")
            return

        changed, agree_then, agree_now, judged, moves, problems = [], 0, 0, 0, [], []
        for path in tests:
            record = json.loads(path.read_text(encoding="utf-8"))
            wav = path.with_name(path.stem + ".wav")
            head = f'\n{path.stem} · "{record.get("target")}"'
            head += f' · target /{record["target_sound"]}/' if record.get("target_sound") else ""
            head += f" · {record['note']}" if record.get("note") else ""
            out(head)
            try:
                now = rescore(record, wav.read_bytes())
            except (OSError, RuntimeError) as e:
                problems.append(f"{path.stem}: {e}")
                out(f"  can't score it now: {e}")
                continue
            then_overall = (record.get("result") or {}).get("overall_score")
            out(f"  overall {then_overall} → {now.get('overall_score')}")
            for index, target, t, n, expected in compare(record, now):
                flag = ""
                if t and n and t[1] != n[1]:
                    changed.append(f'{path.stem} #{index} "{target}": {_cell(t)} → {_cell(n)}')
                    flag = "  CHANGED"
                if t and n and t[0] is not None and n[0] is not None:
                    moves.append(abs(n[0] - t[0]))
                said = "" if expected is None else f"  you: {'right' if expected else 'wrong'}"
                if expected is not None and t and n:
                    judged += 1
                    agree_then += t[1] == expected
                    agree_now += n[1] == expected
                    if n[1] != expected:
                        flag += "  APP DISAGREES"
                out(f"  #{index} {target:<14} then {_cell(t)}   now {_cell(n)}{said}{flag}")

        out("\nSummary")
        out(f"  tests: {len(tests)}" + (f", {len(problems)} couldn't be scored" if problems else ""))
        if moves:
            out(f"  score change per item: mean {sum(moves) / len(moves):.1f}, largest {max(moves):.1f}")
        out(f"  pass/fail changed: {len(changed)}")
        for line in changed:
            out(f"    {line}")
        if judged:
            out(f"  agrees with how you said it: then {agree_then} of {judged}, now {agree_now} of {judged}")
        for line in problems:
            out(f"  not scored: {line}")

    def fetch(self, prefix, folder):
        """Copies the tests (.json and .wav) not copied yet. Returns (tests listed, copied)."""
        s3, bucket = pv._s3(), settings.AWS_STORAGE_BUCKET_NAME
        keys = [o["Key"] for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
                for o in page.get("Contents") or []]
        tests = [k for k in keys if k.endswith(".json")]
        copied = 0
        for key in tests:
            base = key[: -len(".json")]
            name = base.rsplit("/", 1)[-1]
            if (folder / f"{name}.json").exists():
                continue
            for ext in (".wav", ".json"):  # the recording first: a test is complete once its .json is there
                body = s3.get_object(Bucket=bucket, Key=base + ext)["Body"].read()
                (folder / f"{name}{ext}").write_bytes(body)
            copied += 1
        return len(tests), copied
