"""Nightly backup of Django's database (Supabase since 2026-12-30: its free tier keeps no backups).

    python manage.py backup_database

Dumps the public schema (Django's tables) with pg_dump in its compressed custom format, checks the
file can be read back, and uploads it to the private backup bucket, which holds the backups of
several apps' databases, each under its own name (BACKUP_NAME):
    daily/<name>/YYYY-MM-DD.dump     every run (the bucket's lifecycle rule deletes them after 30 days)
    weekly/<name>/YYYY-MM-DD.dump    also on Sundays (UTC) (deleted after 6 months)
The retention folder comes first so that two lifecycle rules (daily/, weekly/) cover every app.
On any failure it emails BACKUP_ALERT_EMAIL and exits with an error. Run from Heroku Scheduler (its
dynos have pg_dump 18), not from the Mac: see the memory note on uploads to Supabase.

Settings (env vars), kept apart from the app's own S3 key so it can't touch the backups:
    BACKUP_BUCKET          the private bucket's name
    BACKUP_NAME            this app's folder in it, e.g. django (letters, digits, - and _)
    BACKUP_AWS_REGION      the bucket's region, e.g. us-east-1
    BACKUP_ALERT_EMAIL     where failures are emailed
    IAM_PHUYENENGLISH_DB_BACKUP_AWS_ACCESS_KEY, IAM_PHUYENENGLISH_DB_BACKUP_AWS_SECRET_ACCESS_KEY
                           the IAM user's key, which may only add objects to this app's folders

Restore (into an empty database), e.g. from a Heroku one-off dyno:
    pg_restore --no-owner --no-acl --schema=public --single-transaction -d "$TARGET_URL" FILE.dump
"""
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone

from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand, CommandError

SETTINGS = ["BACKUP_BUCKET", "BACKUP_NAME", "BACKUP_AWS_REGION",
            "IAM_PHUYENENGLISH_DB_BACKUP_AWS_ACCESS_KEY", "IAM_PHUYENENGLISH_DB_BACKUP_AWS_SECRET_ACCESS_KEY"]
MIN_TABLES = 20  # Django has 28 tables: a dump with far fewer is wrong (e.g. the wrong database)
TIMEOUT = 15 * 60  # seconds, for pg_dump and pg_restore


def _keys(name, now):
    """The object keys for app NAME's backup made at NOW: the daily one, plus the weekly one on
    Sundays."""
    day = now.strftime("%Y-%m-%d")
    keys = [f"daily/{name}/{day}.dump"]
    if now.weekday() == 6:
        keys.append(f"weekly/{name}/{day}.dump")
    return keys


def _tables_in(path):
    """How many tables' data the dump holds (pg_restore --list). Raises CommandError if it can't
    be read."""
    try:
        listing = subprocess.run(["pg_restore", "--list", path], capture_output=True, text=True,
                                 timeout=TIMEOUT, check=True).stdout
    except subprocess.CalledProcessError as e:
        raise CommandError(f"The dump can't be read back: {e.stderr.strip()[:500]}") from e
    return sum(1 for line in listing.splitlines() if " TABLE DATA " in line)


def _hide_secrets(text):
    """TEXT without database passwords (postgres://user:password@host)."""
    return re.sub(r"(postgres(?:ql)?://[^:/\s]+:)[^@\s]+@", r"\1***@", text)


class Command(BaseCommand):
    help = "Back up the database to the private backup bucket (daily, plus weekly on Sundays); emails on failure."

    def handle(self, *args, **options):
        try:
            message = self.backup()
        except Exception as e:
            error = _hide_secrets(str(e)) or type(e).__name__
            self.alert(error)
            raise CommandError(f"Backup failed: {error}") from e
        self.stdout.write(message)

    def backup(self):
        missing = [name for name in SETTINGS if not os.environ.get(name)]
        if missing:
            raise CommandError(f"Not set: {', '.join(missing)}.")
        name = os.environ["BACKUP_NAME"]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise CommandError(f"BACKUP_NAME {name!r} may only have letters, digits, - and _.")
        url = os.environ.get("DATABASE_URL", "")
        if not url:
            raise CommandError("DATABASE_URL isn't set.")
        if not shutil.which("pg_dump"):
            raise CommandError("pg_dump isn't installed here.")

        import boto3

        now = datetime.now(timezone.utc)
        keys = _keys(name, now)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "backup.dump")
            result = subprocess.run(
                ["pg_dump", "--format=custom", "--schema=public", "--no-owner", "--no-acl", "--file", path, url],
                capture_output=True, text=True, timeout=TIMEOUT,
            )
            if result.returncode != 0:
                raise CommandError(f"pg_dump failed: {result.stderr.strip()[:500]}")
            tables = _tables_in(path)
            if tables < MIN_TABLES:
                raise CommandError(f"The dump holds only {tables} tables (expected about 28).")
            size = os.path.getsize(path)

            s3 = boto3.client(
                "s3",
                aws_access_key_id=os.environ["IAM_PHUYENENGLISH_DB_BACKUP_AWS_ACCESS_KEY"],
                aws_secret_access_key=os.environ["IAM_PHUYENENGLISH_DB_BACKUP_AWS_SECRET_ACCESS_KEY"],
                region_name=os.environ["BACKUP_AWS_REGION"],
            )
            for key in keys:
                s3.upload_file(path, os.environ["BACKUP_BUCKET"], key,
                               ExtraArgs={"ServerSideEncryption": "AES256"})
        return f"Backed up {tables} tables ({size / 1e6:.1f} MB) to {', '.join(keys)}."

    def alert(self, error):
        """Emails the failure to BACKUP_ALERT_EMAIL (printed only when that or the mail fails)."""
        to = os.environ.get("BACKUP_ALERT_EMAIL", "")
        if not to:
            self.stderr.write("BACKUP_ALERT_EMAIL isn't set: no failure email sent.")
            return
        try:
            send_mail(
                f"Database backup FAILED ({os.environ.get('BACKUP_NAME') or 'unnamed app'})",
                f"The nightly backup of {os.environ.get('BACKUP_NAME') or 'the'} database failed at "
                f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC:\n\n{error}\n\n"
                f"Run it again with: heroku run -a django-no-redis python manage.py backup_database",
                settings.DEFAULT_FROM_EMAIL,
                [to],
            )
        except Exception as e:
            self.stderr.write(f"The failure email couldn't be sent: {e}")
