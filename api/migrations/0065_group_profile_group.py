# Adds the Group model and turns Profile.group (a free-text field) into a link to a Group.
# Existing text values are kept: each different value becomes a Group (a number like "1" gives
# group_number 1 and the name "Group 1"), and the profiles that had it are put in it.
from django.db import migrations, models
import django.db.models.deletion


def text_to_groups(apps, schema_editor):
    Group = apps.get_model("api", "Group")
    Profile = apps.get_model("api", "Profile")
    profiles = [p for p in Profile.objects.all() if (p.group or "").strip()]
    values = sorted({p.group.strip() for p in profiles})
    next_number = max([int(v) for v in values if v.isdigit()], default=0) + 1
    groups = {}
    for value in values:
        if value.isdigit():
            groups[value] = Group.objects.create(name=f"Group {value}", group_number=int(value))
        else:
            groups[value] = Group.objects.create(name=value, group_number=next_number)
            next_number += 1
    for profile in profiles:
        profile.group_link = groups[profile.group.strip()]
        profile.save(update_fields=["group_link"])


def groups_to_text(apps, schema_editor):
    Profile = apps.get_model("api", "Profile")
    for profile in Profile.objects.exclude(group_link=None).select_related("group_link"):
        profile.group = profile.group_link.name
        profile.save(update_fields=["group"])


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0064_reviewlog_self_rated"),
    ]

    operations = [
        migrations.CreateModel(
            name="Group",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=100)),
                ("group_number", models.IntegerField()),
            ],
            options={"ordering": ["group_number", "id"]},
        ),
        migrations.AddField(
            model_name="profile",
            name="group_link",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name="+", to="api.group"),
        ),
        migrations.RunPython(text_to_groups, groups_to_text),
        migrations.RemoveField(model_name="profile", name="group"),
        migrations.RenameField(model_name="profile", old_name="group_link", new_name="group"),
        migrations.AlterField(
            model_name="profile",
            name="group",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name="profiles", to="api.group"),
        ),
    ]
