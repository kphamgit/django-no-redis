from django.core.management.base import BaseCommand

from api.playground_views import VOICE_MAX_AGE, delete_old_playground_voices


class Command(BaseCommand):
    help = (f"Delete the students' Playground recordings (S3 audios/playground_voices/) more than "
            f"{VOICE_MAX_AGE.days} days old. Safe to run any time, e.g. from Heroku Scheduler.")

    def handle(self, *args, **options):
        self.stdout.write(f"Deleted {delete_old_playground_voices()} old playground recording(s).")
