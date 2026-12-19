from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("setup", "0019_match_sport_state"),
    ]

    operations = [
        migrations.AddField(
            model_name="tournament",
            name="sport_team_limits",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
