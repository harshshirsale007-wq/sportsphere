from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("setup", "0022_team_synthetic_tournament_entry"),
    ]

    operations = [
        migrations.AddField(
            model_name="tournamentregistration",
            name="partner_status",
            field=models.CharField(
                blank=True,
                choices=[
                    ("", "No partner approval required"),
                    ("pending", "Waiting for partner"),
                    ("accepted", "Partner accepted"),
                    ("declined", "Partner declined"),
                ],
                default="",
                max_length=20,
            ),
        ),
    ]
