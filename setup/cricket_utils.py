def build_cricket_scoreboard_data(match, cricket_state):
    team_ids = {match.home_team_id, match.away_team_id}
    batting_teams = {}
    saved_batting_teams = cricket_state.get("batting_team_by_innings") or {}
    if isinstance(saved_batting_teams, dict):
        for innings, team_id in saved_batting_teams.items():
            try:
                innings_number = int(innings)
                team_id = int(team_id)
            except (TypeError, ValueError):
                continue
            if innings_number in (1, 2) and team_id in team_ids:
                batting_teams[str(innings_number)] = team_id

    current_innings = int(cricket_state.get("innings_number", 1))
    current_batting_team = cricket_state.get("batting_team_id")
    try:
        current_batting_team = int(current_batting_team)
    except (TypeError, ValueError):
        current_batting_team = None

    if current_innings in (1, 2) and current_batting_team in team_ids:
        batting_teams.setdefault(str(current_innings), current_batting_team)
        other_team = (
            match.away_team_id
            if current_batting_team == match.home_team_id
            else match.home_team_id
        )
        batting_teams.setdefault(str(3 - current_innings), other_team)

    innings_scoreboards = []
    for innings_number, ordinal in ((1, "1st"), (2, "2nd")):
        team_id = batting_teams.get(str(innings_number))
        team = (
            match.home_team if team_id == match.home_team_id
            else match.away_team if team_id == match.away_team_id
            else None
        )
        team_statistics = (
            match.home_statistics if team_id == match.home_team_id
            else match.away_statistics if team_id == match.away_team_id
            else {}
        ) or {}
        team_score = (
            match.home_score if team_id == match.home_team_id
            else match.away_score if team_id == match.away_team_id
            else 0
        )
        score_display = (
            f"{team_score}/{team_statistics.get('wickets', 0)}"
            if team and ("balls" in team_statistics or "wickets" in team_statistics)
            else str(team_score) if team else "—"
        )
        innings_scoreboards.append({
            "number": innings_number,
            "ordinal": ordinal,
            "team": team,
            "team_name": team.name if team else "Batting team not selected",
            "score_display": score_display,
            "overs": team_statistics.get("overs", "0.0") if team else "—",
            "wickets": team_statistics.get("wickets", 0) if team else "—",
            "extras": team_statistics.get("extras", 0) if team else "—",
            "run_rate": team_statistics.get("run_rate", "—") if team else "—",
            "is_started": bool(team and current_innings >= innings_number),
            "is_complete": bool(
                team and (
                    current_innings > innings_number
                    or (
                        current_innings == innings_number
                        and cricket_state.get("innings_complete")
                    )
                )
            ),
        })

    home_innings_number = next(
        (
            int(innings)
            for innings, team_id in batting_teams.items()
            if team_id == match.home_team_id
        ),
        None,
    )
    away_innings_number = next(
        (
            int(innings)
            for innings, team_id in batting_teams.items()
            if team_id == match.away_team_id
        ),
        None,
    )
    return {
        "batting_team_by_innings": batting_teams,
        "innings_scoreboards": innings_scoreboards,
        "home_innings_number": home_innings_number,
        "away_innings_number": away_innings_number,
    }
