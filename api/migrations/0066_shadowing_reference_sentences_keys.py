# The S3 folder audios/temp_shadowing_sentences/ (dev/audios/... locally) was renamed to
# audios/shadowing_reference_sentences/ (its files are moved by `manage.py move_shadowing_references`):
# point the takes' stored reference keys at the new folder.
from django.db import migrations
from django.db.models import F, Func, Value

OLD = "audios/temp_shadowing_sentences/"
NEW = "audios/shadowing_reference_sentences/"


def _rename(apps, old, new):
    StudentShadowing = apps.get_model("api", "StudentShadowing")
    for root in ("", "dev/"):
        StudentShadowing.objects.filter(reference_s3_key__startswith=root + old).update(
            reference_s3_key=Func(F("reference_s3_key"), Value(root + old), Value(root + new), function="replace")
        )


def forwards(apps, schema_editor):
    _rename(apps, OLD, NEW)


def backwards(apps, schema_editor):
    _rename(apps, NEW, OLD)


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0065_group_profile_group"),
    ]

    operations = [migrations.RunPython(forwards, backwards)]
