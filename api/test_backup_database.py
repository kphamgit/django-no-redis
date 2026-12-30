"""backup_database: dumps, checks and uploads the database; emails on any failure."""
import os
import subprocess
from datetime import datetime, timezone
from io import StringIO
from unittest.mock import MagicMock, patch

from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from api.management.commands import backup_database as cmd

ENV = {
    "DATABASE_URL": "postgresql://postgres.ref:s3cret@pooler.example.com:5432/postgres?sslmode=require",
    "BACKUP_BUCKET": "backups", "BACKUP_NAME": "django", "IAM_PHUYENENGLISH_DB_BACKUP_AWS_ACCESS_KEY": "id", "IAM_PHUYENENGLISH_DB_BACKUP_AWS_SECRET_ACCESS_KEY": "key",
    "BACKUP_AWS_REGION": "us-east-1", "BACKUP_ALERT_EMAIL": "me@example.com",
}
LISTING = "\n".join(f"{i}; 0 0 TABLE DATA public t{i} postgres" for i in range(28))


def fake_run(dump_ok=True, tables=LISTING):
    def run(args, **kwargs):
        if args[0] == "pg_dump":
            if not dump_ok:
                return subprocess.CompletedProcess(args, 1, "", "connection to server failed")
            with open(args[args.index("--file") + 1], "wb") as f:
                f.write(b"PGDMP" + b"x" * 1000)
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 0, tables, "")
    return run


class BackupDatabaseTests(SimpleTestCase):
    def setUp(self):
        for p in (patch.dict(os.environ, ENV), patch.object(cmd.shutil, "which", return_value="/usr/bin/pg_dump")):
            p.start()
            self.addCleanup(p.stop)
        self.s3 = MagicMock()
        p = patch("boto3.client", return_value=self.s3)
        self.client = p.start()
        self.addCleanup(p.stop)

    def run_command(self):
        out = StringIO()
        call_command("backup_database", stdout=out, stderr=StringIO())
        return out.getvalue()

    def test_keys_daily_and_weekly_on_sunday(self):
        self.assertEqual(cmd._keys("django", datetime(2026, 12, 30, tzinfo=timezone.utc)),
                         ["daily/django/2026-12-30.dump"])
        self.assertEqual(cmd._keys("django", datetime(2027, 1, 3, tzinfo=timezone.utc)),
                         ["daily/django/2027-01-03.dump", "weekly/django/2027-01-03.dump"])

    def test_uploads_an_encrypted_dump_with_the_backup_key(self):
        with patch.object(cmd.subprocess, "run", side_effect=fake_run()) as run:
            out = self.run_command()
        dump_args = run.call_args_list[0].args[0]
        self.assertEqual(dump_args[:5], ["pg_dump", "--format=custom", "--schema=public", "--no-owner", "--no-acl"])
        self.assertEqual(self.client.call_args.kwargs["aws_access_key_id"], "id")
        bucket, key = self.s3.upload_file.call_args.args[1:3]
        self.assertEqual(bucket, "backups")
        self.assertRegex(key, r"^daily/django/\d{4}-\d{2}-\d{2}\.dump$")
        self.assertEqual(self.s3.upload_file.call_args.kwargs["ExtraArgs"], {"ServerSideEncryption": "AES256"})
        self.assertIn("Backed up 28 tables", out)
        self.assertEqual(mail.outbox, [])

    def test_a_failed_dump_is_emailed_without_the_password(self):
        with patch.object(cmd.subprocess, "run", side_effect=fake_run(dump_ok=False)), \
                self.assertRaises(CommandError):
            self.run_command()
        self.s3.upload_file.assert_not_called()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["me@example.com"])
        self.assertIn("pg_dump failed", mail.outbox[0].body)

    def test_a_dump_with_too_few_tables_is_not_uploaded(self):
        with patch.object(cmd.subprocess, "run", side_effect=fake_run(tables="1; 0 0 TABLE DATA public t postgres")), \
                self.assertRaises(CommandError):
            self.run_command()
        self.s3.upload_file.assert_not_called()
        self.assertIn("only 1 tables", mail.outbox[0].body)

    def test_missing_settings_are_emailed(self):
        with patch.dict(os.environ, {"BACKUP_BUCKET": ""}), self.assertRaises(CommandError):
            self.run_command()
        self.assertIn("BACKUP_BUCKET", mail.outbox[0].body)

    def test_an_upload_failure_is_emailed(self):
        self.s3.upload_file.side_effect = RuntimeError("Access Denied")
        with patch.object(cmd.subprocess, "run", side_effect=fake_run()), self.assertRaises(CommandError):
            self.run_command()
        self.assertIn("Access Denied", mail.outbox[0].body)

    def test_a_bad_name_is_refused(self):
        with patch.dict(os.environ, {"BACKUP_NAME": "../other"}), self.assertRaises(CommandError):
            self.run_command()
        self.assertIn("BACKUP_NAME", mail.outbox[0].body)
        self.assertIn("../other", mail.outbox[0].subject)

    def test_passwords_are_hidden(self):
        self.assertEqual(cmd._hide_secrets("could not connect to postgresql://u:pw@h:5432/db"),
                         "could not connect to postgresql://u:***@h:5432/db")
