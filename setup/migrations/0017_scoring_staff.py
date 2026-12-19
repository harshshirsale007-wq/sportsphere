from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("setup", "0016_match_away_source_match_match_home_source_match_and_more"),
    ]

    operations = [
        migrations.AlterField(
            model_name="userprofile",
            name="role",
            field=models.CharField(
                choices=[
                    ("player", "Player"),
                    ("captain", "Team Captain"),
                    ("organizer", "Tournament Organizer"),
                    ("scoring_staff", "Scoring Staff"),
                ],
                default="player",
                max_length=20,
            ),
        ),
        migrations.CreateModel(
            name="MatchScorerAssignment",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("assigned_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="scoring_assignments_created", to="setup.userprofile")),
                ("match", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="scorer_assignment", to="setup.match")),
                ("scorer", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="scoring_assignments", to="setup.userprofile")),
            ],
        ),
        migrations.CreateModel(
            name="ScoreEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("action", models.CharField(max_length=60)),
                ("runs", models.PositiveSmallIntegerField(default=0)),
                ("metadata", models.JSONField(blank=True, default=dict)),
                ("is_correction", models.BooleanField(default=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("actor", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="score_actions", to="setup.userprofile")),
                ("match", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="score_events", to="setup.match")),
                ("team", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="score_events", to="setup.team")),
            ],
            options={"ordering": ["-created_at"]},
        ),
    ]
