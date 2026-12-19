from django.db import migrations


def backfill_sport_team_limits(apps, schema_editor):
    Tournament = apps.get_model("setup", "Tournament")
    for tournament in Tournament.objects.all().iterator():
        limits = dict(tournament.sport_team_limits or {})
        sports = tournament.sports or (
            [tournament.sport] if tournament.sport else []
        )
        changed = False
        for sport in sports:
            if sport not in limits:
                limits[sport] = max(2, min(64, tournament.max_teams or 8))
                changed = True
        if changed:
            tournament.sport_team_limits = limits
            tournament.save(update_fields=["sport_team_limits"])


def reverse_backfill(apps, schema_editor):
    Tournament = apps.get_model("setup", "Tournament")
    Tournament.objects.update(sport_team_limits={})


class Migration(migrations.Migration):

    dependencies = [
        ("setup", "0020_tournament_sport_team_limits"),
    ]

    operations = [
        migrations.RunPython(backfill_sport_team_limits, reverse_backfill),
    ]
