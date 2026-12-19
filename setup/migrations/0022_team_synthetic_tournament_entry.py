from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("setup", "0021_backfill_sport_team_limits"),
    ]

    operations = [
        migrations.AddField(
            model_name="team",
            name="is_synthetic",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="tournamentregistration",
            name="entry_sport",
            field=models.CharField(blank=True, max_length=20),
        ),
        migrations.AddField(
            model_name="tournamentregistration",
            name="entry_type",
            field=models.CharField(
                choices=[
                    ("team", "Team"),
                    ("singles", "Singles"),
                    ("doubles", "Doubles"),
                ],
                default="team",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="tournamentregistration",
            name="partner",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="tournament_pair_registrations",
                to="setup.userprofile",
            ),
        ),
    ]
