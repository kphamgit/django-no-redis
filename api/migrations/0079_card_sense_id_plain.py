"""Card.sense becomes a plain sense_id number (stage 2: the senses moved to VietDictionary with
their IDs). The column, its values and its index stay; only the foreign-key constraint goes."""
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0078_quiz_timeout"),
    ]

    operations = [
        # Drops the constraint (the column and index stay).
        migrations.AlterField(
            model_name="card",
            name="sense",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name="cards", to="api.sense", db_constraint=False),
        ),
        # Django's view only: the same sense_id column, now a number.
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveField(model_name="card", name="sense"),
                migrations.AddField(model_name="card", name="sense_id",
                                    field=models.BigIntegerField(blank=True, db_index=True, null=True)),
            ],
        ),
    ]
