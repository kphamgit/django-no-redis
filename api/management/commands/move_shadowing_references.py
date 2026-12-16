"""Moves the shadowing exercises' reference audio from the old S3 folder audios/temp_shadowing_sentences/
to audios/shadowing_reference_sentences/ (production's and dev/'s, in the same bucket), then deletes
the old folder. Each file is copied, then the old copy deleted; a file already at the new place isn't
copied again, so the command can be run more than once (e.g. again after a deploy, for exercises sent
in between). Migration 0066 points the stored keys at the new folder.

    python manage.py move_shadowing_references --dry-run
    python manage.py move_shadowing_references [--root dev/]
"""

from django.conf import settings
from django.core.management.base import BaseCommand

from api.shadowing_views import _s3

OLD = "audios/temp_shadowing_sentences/"
NEW = "audios/shadowing_reference_sentences/"


class Command(BaseCommand):
    help = "Move the shadowing reference audio to audios/shadowing_reference_sentences/ and delete the old folder."

    def add_arguments(self, parser):
        parser.add_argument("--root", action="append", choices=["", "dev/"],
                            help='"" (production) or "dev/"; both when left out.')
        parser.add_argument("--dry-run", action="store_true", help="Only list what would be moved.")

    def handle(self, *args, root=None, dry_run=False, **options):
        s3 = _s3()
        bucket = settings.AWS_STORAGE_BUCKET_NAME
        for r in root or ["", "dev/"]:
            old, new = r + OLD, r + NEW
            keys = [o["Key"] for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=old)
                    for o in page.get("Contents", [])]
            moved = skipped = 0
            for key in keys:
                if key == old:  # a "folder" placeholder made in the S3 console: nothing to move
                    if not dry_run:
                        s3.delete_object(Bucket=bucket, Key=key)
                    continue
                target = new + key[len(old):]
                if dry_run:
                    self.stdout.write(f"would move {key} -> {target}")
                    moved += 1
                    continue
                try:
                    s3.head_object(Bucket=bucket, Key=target)
                    skipped += 1  # already there
                except Exception:
                    s3.copy_object(Bucket=bucket, Key=target, CopySource={"Bucket": bucket, "Key": key},
                                   MetadataDirective="COPY")
                    moved += 1
                s3.delete_object(Bucket=bucket, Key=key)
            left = s3.list_objects_v2(Bucket=bucket, Prefix=old).get("KeyCount", 0)
            what = "would move" if dry_run else "moved"
            self.stdout.write(f"{old}: {what} {moved}, already there {skipped}, left in the old folder {left}")
