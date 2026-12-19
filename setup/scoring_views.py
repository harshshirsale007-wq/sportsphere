import re

from django.contrib import messages
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from .competition_views import (
    _complete_finished_football_semifinal,
    _maybe_advance_tournament,
    _propagate_match_winner,
    refresh_player_statistics,
)
from .cricket_utils import build_cricket_scoreboard_data
from .football_utils import (
    football_clock_state,
    football_match_timeline,
    store_football_clock,
)
from .models import (
    Match,
    MatchEvent,
    MatchScorerAssignment,
    Notification,
    ScoreEvent,
    TeamMembership,
    UserProfile,
)

CRICKET_RUNS = {
    "run_0": 0,
    "run_1": 1,
    "run_2": 2,
    "run_3": 3,
    "run_4": 4,
    "run_6": 6,
}
CRICKET_WICKET_TYPES = {
    "bowled": True,
    "caught": True,
    "lbw": True,
    "stumped": True,
    "hit_wicket": True,
    "run_out": False,
}
SPORT_SCORING_ACTIONS = {
    "football": [
        {"value": "goal", "label": "Goal", "points": 1, "shortcut": "g"},
        {"value": "penalty_goal", "label": "Penalty", "points": 1, "shortcut": "p"},
    ],
    "basketball": [
        {"value": "free_throw", "label": "Free throw", "points": 1, "shortcut": "1"},
        {"value": "two_point", "label": "2-point basket", "points": 2, "shortcut": "2"},
        {"value": "three_point", "label": "3-point basket", "points": 3, "shortcut": "3"},
    ],
    "volleyball": [
        {"value": "rally_point", "label": "Rally point", "points": 1, "shortcut": "1"},
        {"value": "service_ace", "label": "Service ace", "points": 1, "shortcut": "a"},
        {"value": "block_point", "label": "Block point", "points": 1, "shortcut": "b"},
    ],
    "tennis": [
        {"value": "point", "label": "Point", "points": 1, "shortcut": "1"},
        {"value": "ace", "label": "Ace", "points": 1, "shortcut": "a"},
        {"value": "winner", "label": "Winner", "points": 1, "shortcut": "w"},
    ],
    "pickleball": [
        {"value": "point", "label": "Point", "points": 1, "shortcut": "1"},
        {"value": "ace", "label": "Ace", "points": 1, "shortcut": "a"},
        {"value": "winner", "label": "Winner", "points": 1, "shortcut": "w"},
    ],
    "badminton": [
        {"value": "point", "label": "Point", "points": 1, "shortcut": "1"},
        {"value": "ace", "label": "Ace", "points": 1, "shortcut": "a"},
        {"value": "winner", "label": "Winner", "points": 1, "shortcut": "w"},
    ],
    "table_tennis": [
        {"value": "point", "label": "Point", "points": 1, "shortcut": "1"},
        {"value": "ace", "label": "Ace", "points": 1, "shortcut": "a"},
        {"value": "winner", "label": "Winner", "points": 1, "shortcut": "w"},
    ],
}

SET_SCORING_SPORTS = {
    "volleyball",
    "pickleball",
    "badminton",
    "table_tennis",
    "tennis",
}


def set_sport_rule(sport):
    rules = {
        "volleyball": {"points": 25, "deciding_points": 15, "best_of": 5},
        "pickleball": {"points": 11, "deciding_points": 11, "best_of": 3},
        "badminton": {"points": 21, "deciding_points": 21, "best_of": 3},
        "table_tennis": {"points": 11, "deciding_points": 11, "best_of": 5},
    }
    return rules.get(sport)


def ensure_set_sport_state(match, sport):
    state = dict(match.sport_state or {})
    current = dict(state.get(sport) or {})
    if sport == "tennis":
        if not current:
            current = {
                "sets": [],
                "current": {"home_games": 0, "away_games": 0,
                            "home_points": 0, "away_points": 0,
                            "tie_break": False, "tiebreak_home": 0,
                            "tiebreak_away": 0},
                "sets_home": 0,
                "sets_away": 0,
                "winner_team_id": None,
            }
    else:
        if not current:
            rule = set_sport_rule(sport)
            current = {
                "completed_sets": [],
                "current": {"home": 0, "away": 0},
                "sets_home": 0,
                "sets_away": 0,
                "winner_team_id": None,
                "rule": rule,
            }
    state[sport] = current
    match.sport_state = state
    return current


def tennis_label(points):
    if points == 0:
        return "0"
    if points == 1:
        return "15"
    if points == 2:
        return "30"
    if points == 3:
        return "40"
    return "AD"


def record_tennis_point(match, team_id):
    sport_state = ensure_set_sport_state(match, "tennis")
    if sport_state.get("winner_team_id"):
        raise ValueError("The match is already won. Undo the last action or restart the match.")
    current = dict(sport_state["current"])
    is_home = team_id == match.home_team_id
    if current["tie_break"]:
        key = "tiebreak_home" if is_home else "tiebreak_away"
        current[key] += 1
        own = current[key]
        opponent = current["tiebreak_away" if is_home else "tiebreak_home"]
        if own >= 7 and own - opponent >= 2:
            home_games = current["home_games"]
            away_games = current["away_games"]
            if is_home:
                home_games += 1
            else:
                away_games += 1
            completed = dict(sport_state.get("sets") or {})
            set_number = str(len(completed) + 1)
            completed[set_number] = {
                "home": home_games,
                "away": away_games,
                "tie_break": True,
            }
            sport_state["sets"] = list(completed.values())
            sets_key = "sets_home" if is_home else "sets_away"
            sport_state[sets_key] += 1
            if sport_state[sets_key] >= 2:
                sport_state["winner_team_id"] = team_id
            current = {
                "home_games": 0, "away_games": 0,
                "home_points": 0, "away_points": 0,
                "tie_break": False, "tiebreak_home": 0,
                "tiebreak_away": 0,
            }
    else:
        point_key = "home_points" if is_home else "away_points"
        opponent_key = "away_points" if is_home else "home_points"
        current[point_key] += 1
        own = current[point_key]
        opponent = current[opponent_key]
        if own >= 4 and own - opponent >= 2:
            game_key = "home_games" if is_home else "away_games"
            current[game_key] += 1
            current["home_points"] = 0
            current["away_points"] = 0
            if current["home_games"] >= 6 and current["home_games"] - current["away_games"] >= 2:
                sets_key, loser_games = "sets_home", current["away_games"]
                set_winner = match.home_team_id
            elif current["away_games"] >= 6 and current["away_games"] - current["home_games"] >= 2:
                sets_key, loser_games = "sets_away", current["home_games"]
                set_winner = match.away_team_id
            else:
                sets_key = loser_games = set_winner = None
            if current["home_games"] == 6 and current["away_games"] == 6:
                current["tie_break"] = True
                current["tiebreak_home"] = 0
                current["tiebreak_away"] = 0
            elif set_winner:
                completed = list(sport_state.get("sets") or [])
                completed.append({
                    "home": current["home_games"],
                    "away": current["away_games"],
                    "tie_break": False,
                })
                sport_state["sets"] = completed
                sport_state[sets_key] += 1
                if sport_state[sets_key] >= 2:
                    sport_state["winner_team_id"] = set_winner
                current = {
                    "home_games": 0, "away_games": 0,
                    "home_points": 0, "away_points": 0,
                    "tie_break": False, "tiebreak_home": 0,
                    "tiebreak_away": 0,
                }
    sport_state["current"] = current
    state = dict(match.sport_state or {})
    state["tennis"] = sport_state
    match.sport_state = state
    return tennis_label(current["home_points"] if is_home else current["away_points"])


def record_set_sport_point(match, sport, team_id):
    sport_state = ensure_set_sport_state(match, sport)
    if sport_state.get("winner_team_id"):
        raise ValueError("The match is already won. Undo the last action or restart the match.")
    rule = sport_state["rule"]
    current = dict(sport_state["current"])
    key = "home" if team_id == match.home_team_id else "away"
    opponent_key = "away" if key == "home" else "home"
    current[key] += 1
    set_number = len(sport_state["completed_sets"]) + 1
    deciding_set = set_number >= rule["best_of"]
    target = rule["deciding_points"] if deciding_set else rule["points"]
    if (
        current[key] >= target
        and current[key] - current[opponent_key] >= 2
    ):
        completed = list(sport_state["completed_sets"])
        completed.append({
            "home": current["home"],
            "away": current["away"],
        })
        sport_state["completed_sets"] = completed
        sets_key = "sets_home" if key == "home" else "sets_away"
        sport_state[sets_key] += 1
        if sport_state[sets_key] >= (rule["best_of"] + 1) // 2:
            sport_state["winner_team_id"] = team_id
        current = {"home": 0, "away": 0}
    sport_state["current"] = current
    state = dict(match.sport_state or {})
    state[sport] = sport_state
    match.sport_state = state
FOOTBALL_MINUTE_PATTERN = re.compile(
    r"(?:[1-9]|[1-8]\d|90|1[01]\d|120)(?:\+[1-9]\d?)?"
)


def _team_roster(team):
    profile_ids = set(
        TeamMembership.objects.filter(
            team=team,
            status="approved",
        ).values_list("player_id", flat=True)
    )
    profile_ids.add(team.captain_id)
    if team.vice_captain_id:
        profile_ids.add(team.vice_captain_id)
    return list(
        UserProfile.objects.filter(id__in=profile_ids, is_active=True).order_by("full_name")
    )


def _posted_int(request, field_name):
    try:
        return int(request.POST.get(field_name, ""))
    except (TypeError, ValueError):
        return None


def _staff(request):
    return UserProfile.objects.filter(
        id=request.session.get("user_id"),
        role="scoring_staff",
        is_active=True,
    ).first()


def _scoring_response(request, match_id):
    accepts_json = "application/json" in request.headers.get("accept", "")
    if request.headers.get("x-requested-with") != "XMLHttpRequest" and not accepts_json:
        return redirect("scoring_match", match_id=match_id)

    pending_messages = list(messages.get_messages(request))
    latest_message = pending_messages[-1] if pending_messages else None
    has_errors = latest_message is not None and latest_message.level == messages.ERROR
    return JsonResponse(
        {
            "success": not has_errors,
            "messages": [
                {"text": str(latest_message), "tags": latest_message.tags}
            ] if latest_message else [],
        },
        status=400 if has_errors else 200,
    )


def _can_start_match(match):
    restart_pending_start = bool(
        (match.sport_state or {}).get("restart_pending_start")
    )
    return (
        restart_pending_start
        or timezone.localdate() == timezone.localtime(match.scheduled_at).date()
    )


def _football_goal_lock_message(match, clock_state=None):
    clock_state = clock_state or football_clock_state(match)
    if match.status == "completed" or clock_state["phase"] == "full_time":
        return "Full-time has been recorded. No more goals can be added."
    if match.status == "scheduled":
        return "Start the match before recording a goal."
    if match.status == "postponed":
        return "Resume the match before recording a goal."
    if match.status != "live":
        return "Goals can only be recorded during a live match."
    if clock_state["phase"] == "half_time":
        return "Start the second half before recording a goal."
    if clock_state["phase"] not in {"first_half", "second_half"}:
        return "The match clock is not in an active playing period."
    if not clock_state["running"]:
        return "Resume the football clock before recording a goal."
    return ""


def _football_current_minute(clock_state):
    return clock_state["elapsed_seconds"] // 60 + 1


def _record_cricket_delivery(match, action, request, team, snapshot):
    if action not in {*CRICKET_RUNS, "wide", "no_ball", "bye", "leg_bye", "wicket"}:
        raise ValueError("That cricket scoring action is not available.")

    state = dict(match.sport_state or {})
    cricket_state = dict(state.get("cricket") or {})
    batting_team_id = cricket_state.get("batting_team_id")
    if not all(
        cricket_state.get(key)
        for key in ("striker_id", "non_striker_id", "bowler_id")
    ):
        raise ValueError("Set the batting team, two batters, and bowler before scoring.")
    if team.id != batting_team_id:
        raise ValueError("Score actions must be recorded for the selected batting team.")
    if cricket_state.get("innings_complete"):
        raise ValueError("This innings is complete. Start the next innings or submit the result.")
    if cricket_state.get("awaiting_batter"):
        raise ValueError("Select the incoming batter before recording another delivery.")

    innings_number = int(cricket_state.get("innings_number", 1))
    overs_limit = int(cricket_state.get("overs_limit", 20))
    max_wickets = int(cricket_state.get("max_wickets", 10))
    if not 1 <= overs_limit <= 50:
        raise ValueError("Set a valid innings limit between 1 and 50 overs.")
    statistics_field = "home_statistics" if team.id == match.home_team_id else "away_statistics"
    batting_stats = dict(getattr(match, statistics_field) or {})
    balls_before = int(batting_stats.get("balls", 0))
    wickets_before = int(batting_stats.get("wickets", 0))
    if (
        balls_before
        and balls_before % 6 == 0
        and cricket_state.get("last_over_bowler_id") == cricket_state.get("bowler_id")
    ):
        raise ValueError("Select the next bowler before recording a new over.")
    if balls_before >= overs_limit * 6 or wickets_before >= max_wickets:
        cricket_state["innings_complete"] = True
        state["cricket"] = cricket_state
        match.sport_state = state
        raise ValueError("This innings is complete. Start the next innings or submit the result.")

    striker_id = cricket_state["striker_id"]
    non_striker_id = cricket_state.get("non_striker_id")
    bowler_id = cricket_state["bowler_id"]
    striker_key = str(striker_id)
    batter_scores = dict(cricket_state.get("batter_scores") or {})
    striker_score = dict(batter_scores.get(striker_key) or {})
    if striker_score.get("out"):
        raise ValueError("Select a new striker before recording another delivery.")

    bowler_stats_by_id = dict(cricket_state.get("bowler_stats") or {})
    bowler_key = str(bowler_id)
    bowler_stats = dict(bowler_stats_by_id.get(bowler_key) or {
        "runs_conceded": 0,
        "balls": 0,
        "wickets": 0,
        "innings": innings_number,
    })
    max_bowler_balls = ((overs_limit + 4) // 5) * 6
    if int(bowler_stats.get("balls", 0)) >= max_bowler_balls:
        raise ValueError("This bowler has reached the innings over limit. Select another bowler.")

    extra_runs = 0
    if action in {"wide", "no_ball", "bye", "leg_bye"}:
        raw_extra_runs = request.POST.get("extra_runs", "")
        if raw_extra_runs:
            try:
                extra_runs = int(raw_extra_runs)
            except (TypeError, ValueError):
                raise ValueError("Extra runs must be a whole number from 0 to 6.")
        elif action in {"bye", "leg_bye"}:
            extra_runs = 1
        if not 0 <= extra_runs <= 6:
            raise ValueError("Extra runs must be a whole number from 0 to 6.")
        if action in {"bye", "leg_bye"} and extra_runs == 0:
            extra_runs = 1

    wicket_type = ""
    dismissed_batter_id = None
    if action == "wicket":
        wicket_type = request.POST.get("wicket_type", "bowled")
        dismissed_batter_id = _posted_int(request, "dismissed_batter_id") or striker_id
        if wicket_type not in CRICKET_WICKET_TYPES:
            raise ValueError("Choose a valid dismissal type.")
        if dismissed_batter_id not in {striker_id, non_striker_id}:
            raise ValueError("Choose the striker or non-striker as the dismissed batter.")
        if dict(batter_scores.get(str(dismissed_batter_id)) or {}).get("out"):
            raise ValueError("That batter has already been dismissed.")

    legal_ball = action not in {"wide", "no_ball"}
    counts_as_batter_ball = action != "wide"
    batter_runs = 0
    running_runs = 0
    extra_type = ""
    if action in CRICKET_RUNS:
        team_runs = CRICKET_RUNS[action]
        batter_runs = team_runs
        running_runs = team_runs
        ball_marker = str(team_runs)
    elif action == "wide":
        team_runs = 1 + extra_runs
        running_runs = extra_runs
        extra_type = "wides"
        ball_marker = "Wd" if not extra_runs else f"Wd+{extra_runs}"
    elif action == "no_ball":
        team_runs = 1 + extra_runs
        batter_runs = extra_runs
        running_runs = extra_runs
        extra_type = "no_balls"
        ball_marker = "Nb" if not extra_runs else f"Nb+{extra_runs}"
    elif action in {"bye", "leg_bye"}:
        team_runs = extra_runs
        running_runs = extra_runs
        extra_type = "byes" if action == "bye" else "leg_byes"
        ball_marker = f"B{extra_runs}" if action == "bye" else f"Lb{extra_runs}"
    else:
        team_runs = 0
        ball_marker = "W"

    batting_stats["balls"] = balls_before + int(legal_ball)
    if action == "wicket":
        batting_stats["wickets"] = wickets_before + 1
        striker_score = dict(striker_score or {
            "runs": 0,
            "balls": 0,
            "out": False,
            "innings": innings_number,
        })
        striker_score.setdefault("innings", innings_number)
        striker_score["balls"] = int(striker_score.get("balls", 0)) + int(counts_as_batter_ball)
        batter_scores[striker_key] = striker_score
        dismissed_score = dict(batter_scores.get(str(dismissed_batter_id)) or {
            "runs": 0,
            "balls": 0,
            "out": False,
            "innings": innings_number,
        })
        dismissed_score.setdefault("innings", innings_number)
        dismissed_score["out"] = True
        batter_scores[str(dismissed_batter_id)] = dismissed_score
        cricket_state["awaiting_batter"] = True
        cricket_state["awaiting_batter_id"] = dismissed_batter_id
    elif batter_runs or counts_as_batter_ball:
        striker_score = dict(striker_score or {
            "runs": 0,
            "balls": 0,
            "out": False,
            "innings": innings_number,
        })
        striker_score.setdefault("innings", innings_number)
        striker_score["runs"] = int(striker_score.get("runs", 0)) + batter_runs
        striker_score["balls"] = int(striker_score.get("balls", 0)) + int(counts_as_batter_ball)
        striker_score["fours"] = int(striker_score.get("fours", 0)) + int(batter_runs == 4)
        striker_score["sixes"] = int(striker_score.get("sixes", 0)) + int(batter_runs == 6)
        batter_scores[striker_key] = striker_score

    if extra_type:
        extras_by_type = dict(batting_stats.get("extras_by_type") or {})
        extras_amount = team_runs - batter_runs
        extras_by_type[extra_type] = int(extras_by_type.get(extra_type, 0)) + extras_amount
        batting_stats["extras_by_type"] = extras_by_type
        batting_stats["extras"] = int(batting_stats.get("extras", 0)) + extras_amount

    if team.id == match.home_team_id:
        match.home_score += team_runs
        team_score = match.home_score
    else:
        match.away_score += team_runs
        team_score = match.away_score
    legal_balls = batting_stats["balls"]
    batting_stats["overs"] = f"{legal_balls // 6}.{legal_balls % 6}"
    batting_stats["run_rate"] = round(team_score * 6 / legal_balls, 2) if legal_balls else 0
    setattr(match, statistics_field, batting_stats)

    current_over_balls = cricket_state.get("current_over_balls")
    if current_over_balls is None:
        current_over_balls = ["·"] * (balls_before % 6)
    else:
        current_over_balls = list(current_over_balls)
    current_over_extras = list(cricket_state.get("current_over_extras") or [])
    if len(current_over_balls) >= 6:
        current_over_balls = []
        current_over_extras = []
    if action in {"wide", "no_ball"}:
        current_over_extras.append(ball_marker)
    else:
        current_over_balls.append(ball_marker)
    cricket_state["current_over_balls"] = current_over_balls
    cricket_state["current_over_extras"] = current_over_extras
    recent_deliveries = list(cricket_state.get("recent_deliveries") or [])
    recent_deliveries.append({
        "marker": ball_marker,
        "over": balls_before // 6 + 1,
        "innings": innings_number,
    })
    cricket_state["recent_deliveries"] = recent_deliveries[-100:]
    cricket_state["batter_scores"] = batter_scores

    if running_runs % 2:
        cricket_state["striker_id"], cricket_state["non_striker_id"] = (
            cricket_state.get("non_striker_id"),
            cricket_state.get("striker_id"),
        )
    if legal_ball and legal_balls and legal_balls % 6 == 0:
        cricket_state["striker_id"], cricket_state["non_striker_id"] = (
            cricket_state.get("non_striker_id"),
            cricket_state.get("striker_id"),
        )
        cricket_state["last_over_bowler_id"] = bowler_id

    bowler_runs = team_runs
    if action in {"bye", "leg_bye"}:
        bowler_runs = 0
    bowler_stats["runs_conceded"] = int(bowler_stats.get("runs_conceded", 0)) + bowler_runs
    bowler_stats.setdefault("innings", innings_number)
    bowler_stats["balls"] = int(bowler_stats.get("balls", 0)) + int(legal_ball)
    bowler_stats["economy"] = (
        round(bowler_stats["runs_conceded"] / (bowler_stats["balls"] / 6), 2)
        if bowler_stats["balls"]
        else 0
    )
    if action == "wicket" and CRICKET_WICKET_TYPES[wicket_type]:
        bowler_stats["wickets"] = int(bowler_stats.get("wickets", 0)) + 1
    bowler_stats_by_id[bowler_key] = bowler_stats
    cricket_state["bowler_stats"] = bowler_stats_by_id

    innings_complete = (
        legal_balls >= overs_limit * 6
        or int(batting_stats.get("wickets", 0)) >= max_wickets
        or (
            innings_number == 2
            and cricket_state.get("target")
            and team_score >= int(cricket_state["target"])
        )
    )
    cricket_state["innings_complete"] = innings_complete
    cricket_state["innings_completion_reason"] = (
        "target"
        if innings_number == 2
        and cricket_state.get("target")
        and team_score >= int(cricket_state["target"])
        else "all_out"
        if int(batting_stats.get("wickets", 0)) >= max_wickets
        else "overs"
        if legal_balls >= overs_limit * 6
        else ""
    )
    state["cricket"] = cricket_state
    match.sport_state = state
    metadata = {
        "snapshot": snapshot,
        "batter_id": striker_id,
        "bowler_id": bowler_id,
        "batter_runs": batter_runs,
        "extra_runs": team_runs - batter_runs,
        "legal_ball": legal_ball,
        "innings": innings_number,
    }
    if wicket_type:
        metadata["wicket_type"] = wicket_type
        metadata["dismissed_batter_id"] = dismissed_batter_id
    return team_runs, metadata


def _complete_finished_cricket_match(match, actor):
    with transaction.atomic():
        match = Match.objects.select_for_update().select_related(
            "tournament", "home_team", "away_team",
        ).get(id=match.id)
        cricket_state = (match.sport_state or {}).get("cricket", {})
        if (
            match.status == "completed"
            or (match.sport or match.tournament.sport) != "cricket"
            or int(cricket_state.get("innings_number", 1)) != 2
            or not cricket_state.get("innings_complete")
        ):
            return match

        if match.home_score == match.away_score:
            is_knockout = (
                match.round_name == "Final"
                or match.tournament.format == "knockout"
                or (
                    match.tournament.format == "group_knockout"
                    and match.round_name.startswith(("Semi-final", "Final"))
                )
            )
            if is_knockout:
                return match
            result_summary = "Match tied"
        else:
            winner = match.home_team if match.home_score > match.away_score else match.away_team
            if cricket_state.get("innings_completion_reason") == "target":
                batting_stats = (
                    match.home_statistics if cricket_state.get("batting_team_id") == match.home_team_id
                    else match.away_statistics
                ) or {}
                wickets_remaining = max(
                    0,
                    int(cricket_state.get("max_wickets", 10))
                    - int(batting_stats.get("wickets", 0)),
                )
                wicket_label = "wicket" if wickets_remaining == 1 else "wickets"
                result_summary = f"{winner.name} won by {wickets_remaining} {wicket_label}"
            else:
                run_difference = abs(match.home_score - match.away_score)
                run_label = "run" if run_difference == 1 else "runs"
                result_summary = f"{winner.name} won by {run_difference} {run_label}"

        match.status = "completed"
        match.result_summary = result_summary
        match.save(update_fields=["status", "result_summary"])
        MatchEvent.objects.create(
            match=match,
            actor=actor,
            event_type="Match result",
            description=result_summary,
        )
        refresh_player_statistics()
        _propagate_match_winner(match)
        _maybe_advance_tournament(match.tournament)
        for team in (match.home_team, match.away_team):
            Notification.objects.create(
                recipient=team.captain,
                message=(
                    f"Result posted: {match.home_team.name} "
                    f"{match.home_score} - {match.away_score} {match.away_team.name}."
                ),
                url=f"/matches/{match.id}/",
            )
        return match


def scoring_dashboard(request):
    profile = _staff(request)
    if profile is None:
        messages.error(request, "Please log in with an organizer-issued scoring account.")
        return redirect("login")
    assigned_matches = Match.objects.filter(
        scorer_assignment__scorer=profile,
    )
    for match in assigned_matches.filter(
        status__in=("scheduled", "live", "postponed"),
    ).select_related("tournament", "home_team", "away_team"):
        _complete_finished_cricket_match(match, profile)
    matches = Match.objects.filter(
        scorer_assignment__scorer=profile,
    ).select_related(
        "tournament", "home_team", "away_team", "venue"
    ).order_by("scheduled_at")
    status = request.GET.get("status", "all")
    if status in {"scheduled", "live", "completed", "postponed", "cancelled"}:
        matches = matches.filter(status=status)
    return render(request, "scoring/dashboard.html", {
        "profile": profile,
        "matches": matches,
        "status_filter": status,
        "total_assigned": matches.count(),
        "live_count": matches.filter(status="live").count(),
    })


def scoring_match(request, match_id):
    profile = _staff(request)
    if profile is None:
        return redirect("login")
    assignment = get_object_or_404(
        MatchScorerAssignment.objects.select_related(
            "match", "match__tournament", "match__home_team",
            "match__away_team", "match__venue",
        ),
        match_id=match_id,
        scorer=profile,
    )
    match = assignment.match
    is_group_knockout_semifinal = (
        match.tournament.format == "group_knockout"
        and match.round_name.startswith("Semi-final")
    )
    automatic_semifinal_winner = None
    if request.method == "POST" and match.tournament.status == "completed":
        messages.error(request, "Completed tournaments are read-only.")
        return _scoring_response(request, match.id)
    if request.method == "GET":
        match = _complete_finished_cricket_match(match, profile)
    if request.method == "POST":
        action = request.POST.get("action", "")
        with transaction.atomic():
            match = Match.objects.select_for_update().get(id=match.id)
            if match.status == "completed":
                messages.error(
                    request,
                    "This match is completed. Ask the organizer to correct the result.",
                )
                return _scoring_response(request, match.id)
            sport = match.sport or match.tournament.sport
            state = dict(match.sport_state or {})
            cricket_state = dict(state.get("cricket") or {})
            football_clock = football_clock_state(match)
            if action == "set_cricket_players" and sport == "cricket":
                batting_team_id = _posted_int(request, "batting_team_id")
                striker_id = _posted_int(request, "striker_id")
                non_striker_id = _posted_int(request, "non_striker_id")
                bowler_id = _posted_int(request, "bowler_id")
                overs_limit = _posted_int(request, "overs_limit")
                current_batting_team_id = cricket_state.get("batting_team_id")
                if overs_limit is None:
                    overs_limit = int(cricket_state.get("overs_limit", 20))
                if batting_team_id not in {match.home_team_id, match.away_team_id}:
                    messages.error(request, "Choose one of the teams in this match to bat.")
                    return _scoring_response(request, match.id)
                if not 1 <= overs_limit <= 50:
                    messages.error(request, "The innings limit must be between 1 and 50 overs.")
                    return _scoring_response(request, match.id)
                if (
                    current_batting_team_id
                    and current_batting_team_id != batting_team_id
                ):
                    messages.error(request, "Use Start second innings to switch the batting team.")
                    return _scoring_response(request, match.id)
                bowling_team_id = (
                    match.away_team_id
                    if batting_team_id == match.home_team_id
                    else match.home_team_id
                )
                batting_team = match.home_team if batting_team_id == match.home_team_id else match.away_team
                bowling_team = match.home_team if bowling_team_id == match.home_team_id else match.away_team
                batting_roster_ids = {player.id for player in _team_roster(batting_team)}
                bowling_roster_ids = {player.id for player in _team_roster(bowling_team)}
                if (
                    striker_id not in batting_roster_ids
                    or non_striker_id not in batting_roster_ids
                    or striker_id == non_striker_id
                ):
                    messages.error(request, "Select two different active batters from the batting team's roster.")
                    return _scoring_response(request, match.id)
                if bowler_id not in bowling_roster_ids:
                    messages.error(request, "Select an active bowler from the bowling team's roster.")
                    return _scoring_response(request, match.id)
                batter_scores = cricket_state.get("batter_scores") or {}
                if any(
                    dict(batter_scores.get(str(player_id)) or {}).get("out")
                    for player_id in (striker_id, non_striker_id)
                ):
                    messages.error(request, "Select two batters who have not been dismissed.")
                    return _scoring_response(request, match.id)
                batting_stats = (
                    match.home_statistics if batting_team_id == match.home_team_id
                    else match.away_statistics
                ) or {}
                balls_bowled = int(batting_stats.get("balls", 0))
                if (
                    current_batting_team_id
                    and balls_bowled
                    and overs_limit != int(cricket_state.get("overs_limit", 20))
                ):
                    messages.error(request, "The innings limit cannot change after the first legal ball.")
                    return _scoring_response(request, match.id)
                if (
                    current_batting_team_id
                    and bowler_id != cricket_state.get("bowler_id")
                    and balls_bowled % 6
                ):
                    messages.error(request, "A bowler can only be changed between overs.")
                    return _scoring_response(request, match.id)
                if (
                    current_batting_team_id
                    and balls_bowled % 6 == 0
                    and cricket_state.get("last_over_bowler_id") == bowler_id
                ):
                    messages.error(request, "A bowler cannot bowl consecutive overs.")
                    return _scoring_response(request, match.id)
                max_bowler_balls = ((overs_limit + 4) // 5) * 6
                bowler_stats = (
                    cricket_state.get("bowler_stats") or {}
                ).get(str(bowler_id), {})
                if int(bowler_stats.get("balls", 0)) >= max_bowler_balls:
                    messages.error(request, "This bowler has reached the innings over limit.")
                    return _scoring_response(request, match.id)
                max_wickets = min(10, max(1, len(batting_roster_ids) - 1))
                cricket_state.update({
                    "batting_team_id": batting_team_id,
                    "bowling_team_id": bowling_team_id,
                    "striker_id": striker_id,
                    "non_striker_id": non_striker_id,
                    "bowler_id": bowler_id,
                    "overs_limit": overs_limit,
                    "max_wickets": max_wickets,
                    "innings_number": int(cricket_state.get("innings_number", 1)),
                    "awaiting_batter": False,
                    "awaiting_batter_id": None,
                })
                batting_teams = build_cricket_scoreboard_data(
                    match, cricket_state
                )["batting_team_by_innings"]
                batting_teams[str(cricket_state["innings_number"])] = batting_team_id
                cricket_state["batting_team_by_innings"] = batting_teams
                batting_orders = dict(
                    cricket_state.get("batting_order_by_innings") or {}
                )
                innings_key = str(cricket_state["innings_number"])
                batting_order = list(batting_orders.get(innings_key) or [])
                for player_id in (striker_id, non_striker_id):
                    if player_id not in batting_order:
                        batting_order.append(player_id)
                batting_orders[innings_key] = batting_order
                cricket_state["batting_order_by_innings"] = batting_orders
                if current_batting_team_id is None:
                    cricket_state["current_over_balls"] = []
                    cricket_state["current_over_extras"] = []
                state["cricket"] = cricket_state
                match.sport_state = state
                match.save(update_fields=["sport_state"])
                MatchEvent.objects.create(
                    match=match,
                    actor=profile,
                    event_type="Cricket lineup",
                    description=(
                        f"Batting: {batting_team.name}; bowling: {bowling_team.name}; "
                        f"striker: {UserProfile.objects.get(id=striker_id).full_name}; "
                        f"non-striker: {UserProfile.objects.get(id=non_striker_id).full_name}; "
                        f"bowler: {UserProfile.objects.get(id=bowler_id).full_name}; "
                        f"innings limit: {overs_limit} overs."
                    ),
                )
            elif action == "start_second_innings" and sport == "cricket":
                if (
                    int(cricket_state.get("innings_number", 1)) != 1
                    or not cricket_state.get("innings_complete")
                    or not cricket_state.get("batting_team_id")
                ):
                    messages.error(request, "The first innings must be complete before starting the second.")
                    return _scoring_response(request, match.id)
                first_batting_team_id = cricket_state["batting_team_id"]
                second_batting_team_id = (
                    match.away_team_id
                    if first_batting_team_id == match.home_team_id
                    else match.home_team_id
                )
                first_score = (
                    match.home_score
                    if first_batting_team_id == match.home_team_id
                    else match.away_score
                )
                second_batting_team = (
                    match.home_team
                    if second_batting_team_id == match.home_team_id
                    else match.away_team
                )
                second_batting_roster = _team_roster(second_batting_team)
                cricket_state.update({
                    "innings_number": 2,
                    "batting_team_id": second_batting_team_id,
                    "bowling_team_id": first_batting_team_id,
                    "striker_id": None,
                    "non_striker_id": None,
                    "bowler_id": None,
                    "target": first_score + 1,
                    "max_wickets": min(10, max(1, len(second_batting_roster) - 1)),
                    "innings_complete": False,
                    "innings_completion_reason": "",
                    "awaiting_batter": False,
                    "awaiting_batter_id": None,
                    "current_over_balls": [],
                    "current_over_extras": [],
                    "last_over_bowler_id": None,
                })
                batting_teams = build_cricket_scoreboard_data(
                    match, cricket_state
                )["batting_team_by_innings"]
                batting_teams["1"] = first_batting_team_id
                batting_teams["2"] = second_batting_team_id
                cricket_state["batting_team_by_innings"] = batting_teams
                state["cricket"] = cricket_state
                match.sport_state = state
                match.save(update_fields=["sport_state"])
                MatchEvent.objects.create(
                    match=match,
                    actor=profile,
                    event_type="Cricket innings",
                    description=f"Second innings started. Target: {first_score + 1}.",
                )
            elif action == "restart":
                if match.status not in {"live", "postponed"}:
                    messages.error(request, "Only a live or paused match can be restarted.")
                    return _scoring_response(request, match.id)
                match.home_score = 0
                match.away_score = 0
                match.home_statistics = {}
                match.away_statistics = {}
                match.sport_state = {"restart_pending_start": True}
                match.result_summary = ""
                match.status = "scheduled"
                match.score_events.all().delete()
                match.events.filter(event_type="Football clock").delete()
                match.save(update_fields=[
                    "home_score", "away_score", "home_statistics", "away_statistics",
                    "sport_state", "result_summary", "status",
                ])
                MatchEvent.objects.create(
                    match=match,
                    actor=profile,
                    event_type="Match control",
                    description="Match restarted. Scores, innings state, and scoring history were reset.",
                )
            elif action in {
                "football_clock_pause",
                "football_clock_resume",
                "football_half_time",
                "football_start_second_half",
                "football_full_time",
            } and sport == "football":
                if match.status != "live":
                    messages.error(request, "Football clock controls are available only during a live match.")
                    return _scoring_response(request, match.id)
                now = timezone.now()
                phase = football_clock["phase"]
                running = football_clock["running"]
                if action == "football_clock_pause":
                    if phase not in {"first_half", "second_half"} or not running:
                        messages.error(request, "The football clock is not running.")
                        return _scoring_response(request, match.id)
                    store_football_clock(match, phase, False, now)
                    description = "Football match clock paused."
                elif action == "football_clock_resume":
                    if phase not in {"first_half", "second_half"} or running:
                        messages.error(request, "The football clock cannot be resumed in its current phase.")
                        return _scoring_response(request, match.id)
                    store_football_clock(match, phase, True, now)
                    description = "Football match clock resumed."
                elif action == "football_half_time":
                    if phase != "first_half":
                        messages.error(request, "Half-time can only be recorded during the first half.")
                        return _scoring_response(request, match.id)
                    store_football_clock(match, "half_time", False, now)
                    description = "Half-time. The football clock was stopped."
                elif action == "football_start_second_half":
                    if phase != "half_time":
                        messages.error(request, "The second half can only start after half-time.")
                        return _scoring_response(request, match.id)
                    store_football_clock(match, "second_half", True, now)
                    description = "Second half started. The football clock was resumed."
                else:
                    if phase != "second_half":
                        messages.error(request, "Full-time can only be recorded during the second half.")
                        return _scoring_response(request, match.id)
                    store_football_clock(match, "full_time", False, now)
                    description = "Full-time. The football clock was stopped."
                match.save(update_fields=["sport_state"])
                MatchEvent.objects.create(
                    match=match,
                    actor=profile,
                    event_type="Football clock",
                    minute_or_period=phase.replace("_", " ").title(),
                    description=description,
                )
                if action == "football_full_time" and is_group_knockout_semifinal:
                    automatic_semifinal_winner = (
                        _complete_finished_football_semifinal(match, profile)
                    )
            elif action in {"start", "resume"}:
                required_status = "scheduled" if action == "start" else "postponed"
                if match.status != required_status:
                    messages.error(
                        request,
                        "A match can only be started when scheduled or resumed when paused.",
                    )
                    return _scoring_response(request, match.id)
                scheduled_date = timezone.localtime(match.scheduled_at).date()
                restart_pending_start = bool(
                    (match.sport_state or {}).get("restart_pending_start")
                )
                if (
                    action == "start"
                    and timezone.localdate() != scheduled_date
                    and not restart_pending_start
                ):
                    messages.error(
                        request,
                        f"Match can only be started on {scheduled_date:%b %d, %Y}.",
                    )
                    return _scoring_response(request, match.id)
                match.status = "live"
                update_fields = ["status"]
                if sport == "football":
                    current_phase = football_clock["phase"]
                    if action == "start":
                        current_phase = (
                            current_phase
                            if current_phase in {"first_half", "second_half"}
                            else "first_half"
                        )
                        store_football_clock(match, current_phase, True)
                        update_fields.append("sport_state")
                    elif current_phase in {"first_half", "second_half"}:
                        store_football_clock(match, current_phase, True)
                        update_fields.append("sport_state")
                if restart_pending_start:
                    match.sport_state = dict(match.sport_state or {})
                    match.sport_state.pop("restart_pending_start", None)
                    if "sport_state" not in update_fields:
                        update_fields.append("sport_state")
                match.save(update_fields=update_fields)
                MatchEvent.objects.create(
                    match=match,
                    actor=profile,
                    event_type="Match control",
                    description="Match started." if action == "start" else "Match resumed.",
                )
            elif action == "pause":
                if match.status != "live":
                    messages.error(request, "Only a live match can be paused.")
                    return _scoring_response(request, match.id)
                match.status = "postponed"
                update_fields = ["status"]
                if sport == "football" and football_clock["running"]:
                    store_football_clock(match, football_clock["phase"], False)
                    update_fields.append("sport_state")
                match.save(update_fields=update_fields)
                MatchEvent.objects.create(
                    match=match,
                    actor=profile,
                    event_type="Match control",
                    description="Match paused.",
                )
            elif action == "next_period" and sport == "basketball":
                if match.status != "live":
                    messages.error(request, "Basketball period controls require a live match.")
                    return _scoring_response(request, match.id)
                state = dict(match.sport_state or {})
                basketball = dict(state.get("basketball") or {})
                period = int(basketball.get("period", 1))
                if period < 4:
                    period += 1
                    period_label = f"Quarter {period}"
                else:
                    overtime = int(basketball.get("overtime", 0)) + 1
                    basketball["overtime"] = overtime
                    period_label = f"Overtime {overtime}"
                basketball["period"] = period
                state["basketball"] = basketball
                match.sport_state = state
                match.save(update_fields=["sport_state"])
                MatchEvent.objects.create(
                    match=match,
                    actor=profile,
                    event_type="Basketball period",
                    minute_or_period=period_label,
                    description=f"{period_label} started.",
                )
            elif action == "undo":
                event = match.score_events.filter(is_correction=False).first()
                if not event:
                    messages.error(request, "There is no scoring action to undo.")
                    return _scoring_response(request, match.id)
                event_metadata = event.metadata or {}
                snapshot = event_metadata.get("snapshot", {})
                match.home_score = snapshot.get("home_score", match.home_score)
                match.away_score = snapshot.get("away_score", match.away_score)
                match.home_statistics = snapshot.get("home_statistics", {})
                match.away_statistics = snapshot.get("away_statistics", {})
                match.sport_state = snapshot.get("sport_state", {})
                match.save(update_fields=[
                    "home_score", "away_score",
                    "home_statistics", "away_statistics", "sport_state",
                ])
                event.is_correction = True
                event.save(update_fields=["is_correction"])
                ScoreEvent.objects.create(
                    match=match,
                    actor=profile,
                    action="undo",
                    is_correction=True,
                    metadata={
                        "snapshot": snapshot,
                        "corrected_event_id": event.id,
                        "corrected_action": event.action,
                        "corrected_team": event.team.name if event.team else "",
                        "corrected_wicket_type": event_metadata.get("wicket_type", ""),
                        "corrected_sport_event": event_metadata.get("sport_event", ""),
                    },
                )
            else:
                if sport == "football" and football_clock["phase"] == "full_time":
                    messages.error(request, "Full-time has been recorded. Ask the organizer to submit the official result.")
                    return _scoring_response(request, match.id)
                snapshot = {
                    "home_score": match.home_score,
                    "away_score": match.away_score,
                    "home_statistics": dict(match.home_statistics or {}),
                    "away_statistics": dict(match.away_statistics or {}),
                    "sport_state": dict(match.sport_state or {}),
                }
                team_id = _posted_int(request, "team_id")
                team = match.home_team if team_id == match.home_team_id else (
                    match.away_team if team_id == match.away_team_id else None
                )
                if team is None:
                    messages.error(request, "Choose a valid team.")
                    return _scoring_response(request, match.id)
                metadata = {"snapshot": snapshot}
                if sport == "cricket":
                    try:
                        runs, metadata = _record_cricket_delivery(
                            match, action, request, team, snapshot
                        )
                    except ValueError as error:
                        messages.error(request, str(error))
                        return _scoring_response(request, match.id)
                elif sport == "football":
                    if action not in {"football_goal", "goal", "penalty_goal"}:
                        messages.error(request, "Choose Record goal to add a football goal.")
                        return _scoring_response(request, match.id)
                    goal_lock_message = _football_goal_lock_message(
                        match,
                        football_clock,
                    )
                    if goal_lock_message:
                        messages.error(request, goal_lock_message)
                        return _scoring_response(request, match.id)
                    goal_type = request.POST.get("goal_type", "").strip()
                    if not goal_type and action == "penalty_goal":
                        goal_type = "penalty"
                    if goal_type not in {"goal", "penalty", "own_goal"}:
                        messages.error(request, "Choose a valid goal type.")
                        return _scoring_response(request, match.id)
                    minute = request.POST.get("minute", "").strip()
                    if not FOOTBALL_MINUTE_PATTERN.fullmatch(minute):
                        messages.error(
                            request,
                            "Enter a valid match minute from 1 to 120, such as 45+2.",
                        )
                        return _scoring_response(request, match.id)
                    minute_parts = minute.split("+", 1)
                    goal_minute_number = int(minute_parts[0]) + (
                        int(minute_parts[1]) if len(minute_parts) == 2 else 0
                    )
                    current_minute = _football_current_minute(football_clock)
                    if goal_minute_number > current_minute:
                        messages.error(
                            request,
                            f"The goal minute cannot be ahead of the match clock "
                            f"(currently in minute {current_minute}).",
                        )
                        return _scoring_response(request, match.id)
                    scorer_id = _posted_int(request, "scorer_id")
                    scorer_team = (
                        match.away_team
                        if team.id == match.home_team_id
                        else match.home_team
                    ) if goal_type == "own_goal" else team
                    scorer = next(
                        (
                            player for player in _team_roster(scorer_team)
                            if player.id == scorer_id
                        ),
                        None,
                    )
                    if scorer is None:
                        scorer_message = (
                            "For an own goal, choose a player from the opposing team."
                            if goal_type == "own_goal"
                            else "Choose an active goal scorer from the team receiving the goal."
                        )
                        messages.error(request, scorer_message)
                        return _scoring_response(request, match.id)
                    goal_labels = {
                        "goal": ("Goal", "goal"),
                        "penalty": ("Penalty goal", "penalty_goal"),
                        "own_goal": ("Own goal", "own_goal"),
                    }
                    label, statistic_key = goal_labels[goal_type]
                    action = "football_goal"
                    runs = 1
                    if team.id == match.home_team_id:
                        match.home_score += runs
                        statistics_field = "home_statistics"
                    else:
                        match.away_score += runs
                        statistics_field = "away_statistics"
                    team_statistics = dict(getattr(match, statistics_field) or {})
                    event_counts = dict(team_statistics.get("scoring_events") or {})
                    event_counts[statistic_key] = int(event_counts.get(statistic_key, 0)) + 1
                    team_statistics["scoring_events"] = event_counts
                    setattr(match, statistics_field, team_statistics)
                    metadata.update({
                        "sport_event": label,
                        "goal_type": goal_type,
                        "scorer_id": scorer.id,
                        "scorer_name": scorer.full_name,
                        "scorer_team": scorer_team.name,
                        "goal_minute": minute,
                        "points": runs,
                    })
                else:
                    sport_actions = {
                        item["value"]: item
                        for item in SPORT_SCORING_ACTIONS.get(sport, [])
                    }
                    if action == "add_point":
                        action_details = {
                            "value": "add_point",
                            "label": "Point",
                            "points": 1,
                        }
                    else:
                        action_details = sport_actions.get(action)
                    if action_details is None:
                        messages.error(request, "That scoring action is not available for this sport.")
                        return _scoring_response(request, match.id)
                    runs = int(action_details["points"])
                    if sport == "tennis":
                        if match.status != "live":
                            messages.error(request, "Tennis scoring requires a live match.")
                            return _scoring_response(request, match.id)
                        try:
                            tennis_label_used = record_tennis_point(match, team.id)
                        except ValueError as error:
                            messages.error(request, str(error))
                            return _scoring_response(request, match.id)
                        tennis_state = match.sport_state["tennis"]
                        match.home_score = int(tennis_state["sets_home"])
                        match.away_score = int(tennis_state["sets_away"])
                        metadata["sport_event"] = f"Tennis point ({tennis_label_used})"
                        metadata["set_state"] = dict(tennis_state)
                    elif sport in SET_SCORING_SPORTS:
                        if match.status != "live":
                            messages.error(request, "Set scoring requires a live match.")
                            return _scoring_response(request, match.id)
                        try:
                            record_set_sport_point(match, sport, team.id)
                        except ValueError as error:
                            messages.error(request, str(error))
                            return _scoring_response(request, match.id)
                        set_state = match.sport_state[sport]
                        match.home_score = int(set_state["sets_home"])
                        match.away_score = int(set_state["sets_away"])
                        metadata["sport_event"] = action_details["label"]
                        metadata["set_state"] = dict(set_state)
                    else:
                        if team.id == match.home_team_id:
                            match.home_score += runs
                        else:
                            match.away_score += runs
                        if sport == "basketball":
                            state = dict(match.sport_state or {})
                            basketball = dict(state.get("basketball") or {})
                            basketball.setdefault("period", 1)
                            state["basketball"] = basketball
                            match.sport_state = state
                        if sport not in SET_SCORING_SPORTS and sport != "tennis":
                            statistics_field = (
                                "home_statistics"
                                if team.id == match.home_team_id
                                else "away_statistics"
                            )
                            team_statistics = dict(getattr(match, statistics_field) or {})
                            event_counts = dict(team_statistics.get("scoring_events") or {})
                            event_counts[action] = int(event_counts.get(action, 0)) + 1
                            team_statistics["scoring_events"] = event_counts
                            setattr(match, statistics_field, team_statistics)
                    if sport not in SET_SCORING_SPORTS and sport != "tennis":
                        metadata["sport_event"] = action_details["label"]
                        metadata["points"] = runs
                match.save(update_fields=[
                    "home_score", "away_score",
                    "home_statistics", "away_statistics", "sport_state",
                ])
                ScoreEvent.objects.create(
                    match=match,
                    actor=profile,
                    action=action,
                    team=team,
                    runs=runs,
                    metadata=metadata,
                )
                if sport == "cricket":
                    match = _complete_finished_cricket_match(match, profile)
        success_message = {
            "set_cricket_players": "Batting and bowling lineup saved.",
            "start_second_innings": "Second innings started. Set the new batting lineup.",
            "restart": "Match reset. Start the match when ready.",
            "start": "Match started.",
            "resume": "Match resumed.",
            "pause": "Match paused.",
            "football_clock_pause": "Football clock paused.",
            "football_clock_resume": "Football clock resumed.",
            "football_goal": "Goal recorded with scorer and match minute.",
            "football_half_time": "Half-time recorded. The clock is paused.",
            "football_start_second_half": "Second half started.",
            "football_full_time": "Full-time recorded. Ask the organizer to submit the official result.",
            "next_period": "Basketball period advanced.",
            "undo": "Last scoring action undone.",
        }.get(action, "Live score updated.")
        if automatic_semifinal_winner is not None:
            success_message = (
                f"Semifinal completed. {automatic_semifinal_winner.name} advanced "
                "to the final; assign final staff from the tournament page."
            )
        elif action == "football_full_time" and is_group_knockout_semifinal:
            messages.warning(
                request,
                "The semifinal ended level. Resolve the score before a winner can advance to the final.",
            )
            success_message = ""
        if success_message:
            messages.success(request, success_message)
        return _scoring_response(request, match.id)

    sport = match.sport or match.tournament.sport
    set_sport_state = (
        ensure_set_sport_state(match, sport)
        if sport in SET_SCORING_SPORTS
        else None
    )
    basketball_state = (
        dict((match.sport_state or {}).get("basketball") or {})
        if sport == "basketball"
        else {}
    )
    sport_rule_summary = {
        "volleyball": "Best of 5 sets · 25 points · deciding set to 15 · win by 2",
        "pickleball": "Best of 3 games · 11 points · win by 2",
        "badminton": "Best of 3 games · 21 points · win by 2",
        "table_tennis": "Best of 5 games · 11 points · win by 2",
        "tennis": "Best of 3 sets · first to 6 games · tie-break at 6-6",
        "basketball": "Four quarters · overtime periods if level",
    }.get(sport, "")
    football_clock = football_clock_state(match) if sport == "football" else {}
    football_goal_lock_message = (
        _football_goal_lock_message(match, football_clock)
        if sport == "football"
        else ""
    )
    football_finished = bool(
        sport == "football"
        and (match.status == "completed" or football_clock["phase"] == "full_time")
    )
    match_display_status = (
        "Winner: " + match.winner.name
        if match.winner
        else "Ended" if football_finished
        else match.get_status_display()
    )
    football_winner = match.winner if sport == "football" else None
    if football_finished and football_winner is None:
        if match.home_score > match.away_score:
            football_winner = match.home_team
        elif match.away_score > match.home_score:
            football_winner = match.away_team
    home_players = _team_roster(match.home_team) if match.home_team_id else []
    away_players = _team_roster(match.away_team) if match.away_team_id else []
    cricket_state = (match.sport_state or {}).get("cricket", {})
    innings_scoreboard_data = build_cricket_scoreboard_data(match, cricket_state)
    players_by_id = {player.id: player for player in home_players + away_players}
    batter_scores = cricket_state.get("batter_scores", {})
    batter_lines = []
    for role, player_id in (
        ("Striker", cricket_state.get("striker_id")),
        ("Non-striker", cricket_state.get("non_striker_id")),
    ):
        player = players_by_id.get(player_id)
        if player:
            batter_lines.append({
                "role": role,
                "player": player,
                "stats": batter_scores.get(str(player.id), {}),
            })
    current_bowler = players_by_id.get(cricket_state.get("bowler_id"))
    bowler_stats = (
        cricket_state.get("bowler_stats", {}).get(str(current_bowler.id), {})
        if current_bowler else {}
    )
    batting_team_id = cricket_state.get("batting_team_id")
    home_team_role = (
        "Batting team" if batting_team_id == match.home_team_id
        else "Bowling team" if cricket_state.get("bowling_team_id") == match.home_team_id
        else ""
    )
    away_team_role = (
        "Batting team" if batting_team_id == match.away_team_id
        else "Bowling team" if cricket_state.get("bowling_team_id") == match.away_team_id
        else ""
    )
    batting_stats = (
        match.home_statistics if batting_team_id == match.home_team_id
        else match.away_statistics if batting_team_id == match.away_team_id
        else {}
    )
    home_cricket_statistics = dict(match.home_statistics or {})
    away_cricket_statistics = dict(match.away_statistics or {})
    current_over_balls = cricket_state.get("current_over_balls")
    if current_over_balls is None:
        current_over_balls = ["·"] * (int((batting_stats or {}).get("balls", 0)) % 6)
    else:
        current_over_balls = list(current_over_balls)
    current_over_extras = list(cricket_state.get("current_over_extras") or [])
    over_ball_count = min(len(current_over_balls), 6)
    total_legal_balls = int((batting_stats or {}).get("balls", 0))
    awaiting_bowler = bool(
        total_legal_balls
        and total_legal_balls % 6 == 0
        and cricket_state.get("last_over_bowler_id") == cricket_state.get("bowler_id")
        and not cricket_state.get("innings_complete")
    )
    current_over_number = (
        max(1, (total_legal_balls + 5) // 6)
        if over_ball_count == 6
        else total_legal_balls // 6 + 1
    )
    delivery_slots = [
        delivery.get("marker", "") if isinstance(delivery, dict) else delivery
        for delivery in reversed(cricket_state.get("recent_deliveries") or [])
    ][:6]
    home_cricket_statistics = dict(match.home_statistics or {})
    away_cricket_statistics = dict(match.away_statistics or {})
    home_score_display = (
        f"{match.home_score}/{home_cricket_statistics.get('wickets', 0)}"
        if "balls" in home_cricket_statistics or "wickets" in home_cricket_statistics
        else str(match.home_score)
    )
    away_score_display = (
        f"{match.away_score}/{away_cricket_statistics.get('wickets', 0)}"
        if "balls" in away_cricket_statistics or "wickets" in away_cricket_statistics
        else str(match.away_score)
    )
    batting_team_name = (
        match.home_team.name if batting_team_id == match.home_team_id
        else match.away_team.name if batting_team_id == match.away_team_id
        else ""
    )
    bowling_team_id = cricket_state.get("bowling_team_id")
    bowling_team_name = (
        match.home_team.name if bowling_team_id == match.home_team_id
        else match.away_team.name if bowling_team_id == match.away_team_id
        else ""
    )
    striker_stats = (
        batter_scores.get(str(cricket_state.get("striker_id")), {})
        if cricket_state.get("striker_id") else {}
    )
    striker = players_by_id.get(cricket_state.get("striker_id"))
    non_striker = players_by_id.get(cricket_state.get("non_striker_id"))
    bowler_balls = int(bowler_stats.get("balls", 0))
    bowler_economy = bowler_stats.get(
        "economy",
        round(int(bowler_stats.get("runs_conceded", 0)) / (bowler_balls / 6), 2)
        if bowler_balls else 0,
    )
    return render(request, "scoring/match.html", {
        "profile": profile,
        "match": match,
        "sport": sport,
        "set_sport_state": set_sport_state,
        "basketball_state": basketball_state,
        "sport_rule_summary": sport_rule_summary,
        "show_scoring_controls": sport == "cricket",
        "sport_scoring_actions": SPORT_SCORING_ACTIONS.get(sport, []),
        "extra_run_options": range(7),
        "max_bowler_overs": max(
            1, (int(cricket_state.get("overs_limit", 20)) + 4) // 5
        ),
        "can_start_second_innings": bool(
            sport == "cricket"
            and int(cricket_state.get("innings_number", 1)) == 1
            and cricket_state.get("innings_complete")
        ),
        "can_start_match": (
            _can_start_match(match)
        ),
        "football_clock": football_clock,
        "can_record_football_goal": bool(
            sport == "football" and not football_goal_lock_message
        ),
        "football_goal_lock_message": football_goal_lock_message,
        "football_finished": football_finished,
        "football_winner": football_winner,
        "match_display_status": match_display_status,
        "can_undo_score": match.score_events.filter(is_correction=False).exists(),
        "home_players": home_players,
        "away_players": away_players,
        "football_goal_sides": [
            (
                match.home_team,
                match.away_team,
                home_players,
                away_players,
                "home",
            ),
            (
                match.away_team,
                match.home_team,
                away_players,
                home_players,
                "away",
            ),
        ] if sport == "football" else [],
        "cricket_state": cricket_state,
        "batter_lines": batter_lines,
        "striker": striker,
        "striker_stats": striker_stats,
        "non_striker": non_striker,
        "non_striker_stats": batter_scores.get(str(cricket_state.get("non_striker_id")), {}),
        "current_bowler": current_bowler,
        "bowler_stats": bowler_stats,
        "bowler_overs": f"{bowler_balls // 6}.{bowler_balls % 6}",
        "bowler_economy": bowler_economy,
        "batting_stats": batting_stats,
        "home_team_role": home_team_role,
        "away_team_role": away_team_role,
        **innings_scoreboard_data,
        "home_cricket_statistics": home_cricket_statistics,
        "away_cricket_statistics": away_cricket_statistics,
        "home_score_display": home_score_display,
        "away_score_display": away_score_display,
        "batting_team_name": batting_team_name,
        "bowling_team_name": bowling_team_name,
        "delivery_slots": delivery_slots,
        "recent_deliveries": cricket_state.get("recent_deliveries", []),
        "over_ball_count": over_ball_count,
        "over_pending_count": 6 - over_ball_count,
        "current_over_number": current_over_number,
        "current_over_extras": current_over_extras,
        "awaiting_bowler": awaiting_bowler,
        "can_record_cricket_score": bool(
            cricket_state.get("batting_team_id")
            and cricket_state.get("striker_id")
            and cricket_state.get("non_striker_id")
            and cricket_state.get("bowler_id")
            and not striker_stats.get("out")
            and not cricket_state.get("awaiting_batter")
            and not awaiting_bowler
            and not cricket_state.get("innings_complete")
        ),
        "history": match.score_events.select_related("actor", "team")[:30],
    })


def score_api(request, match_id):
    match = get_object_or_404(
        Match.objects.select_related("home_team", "away_team", "tournament"),
        id=match_id,
    )
    cricket_state = (match.sport_state or {}).get("cricket", {})
    cricket_player_ids = {
        cricket_state.get("striker_id"),
        cricket_state.get("non_striker_id"),
        cricket_state.get("bowler_id"),
    }
    for stats_by_player in (
        cricket_state.get("batter_scores") or {},
        cricket_state.get("bowler_stats") or {},
    ):
        for player_id in stats_by_player:
            try:
                cricket_player_ids.add(int(player_id))
            except (TypeError, ValueError):
                continue
    for batting_order in (cricket_state.get("batting_order_by_innings") or {}).values():
        for player_id in batting_order:
            try:
                cricket_player_ids.add(int(player_id))
            except (TypeError, ValueError):
                continue
    cricket_player_ids.discard(None)
    cricket_players = {
        str(player.id): player.full_name
        for player in UserProfile.objects.filter(id__in=cricket_player_ids)
    } if cricket_player_ids else {}
    batting_team_id = cricket_state.get("batting_team_id")
    batting_statistics = (
        match.home_statistics if batting_team_id == match.home_team_id
        else match.away_statistics if batting_team_id == match.away_team_id
        else {}
    ) or {}
    current_over_balls = cricket_state.get("current_over_balls")
    if current_over_balls is None:
        current_over_balls = ["·"] * (int(batting_statistics.get("balls", 0)) % 6)
    innings_number = int(cricket_state.get("innings_number", 1))
    target = int(cricket_state.get("target") or 0)
    batting_team_score = (
        match.home_score if batting_team_id == match.home_team_id
        else match.away_score if batting_team_id == match.away_team_id
        else 0
    )
    balls_remaining = max(
        int(cricket_state.get("overs_limit", 20)) * 6
        - int(batting_statistics.get("balls", 0)),
        0,
    )
    required_run_rate = None
    if (
        innings_number == 2
        and target > batting_team_score
        and balls_remaining
        and not cricket_state.get("innings_complete")
    ):
        required_run_rate = round(
            (target - batting_team_score) * 6 / balls_remaining,
            2,
        )
    winner = match.winner
    sport = match.sport or match.tournament.sport
    football_clock = football_clock_state(match) if sport == "football" else None
    football_goal_lock_message = (
        _football_goal_lock_message(match, football_clock)
        if football_clock is not None
        else ""
    )
    return JsonResponse({
        "status": match.status,
        "status_display": match.get_status_display(),
        "set_sport_state": (
            (match.sport_state or {}).get(sport)
            if sport in SET_SCORING_SPORTS
            else None
        ),
        "basketball_state": (
            (match.sport_state or {}).get("basketball")
            if sport == "basketball"
            else None
        ),
        "football_clock": football_clock,
        "can_record_football_goal": bool(
            sport == "football" and not football_goal_lock_message
        ),
        "football_goal_lock_message": football_goal_lock_message,
        "football_timeline": (
            football_match_timeline(match) if sport == "football" else []
        ),
        "winner": winner.name if winner else "",
        "can_start_match": (
            _can_start_match(match)
        ),
        "can_undo": match.score_events.filter(is_correction=False).exists(),
        "home_score": match.home_score,
        "away_score": match.away_score,
        "home_statistics": match.home_statistics,
        "away_statistics": match.away_statistics,
        "sport_state": match.sport_state,
        "batting_team_by_innings": build_cricket_scoreboard_data(
            match, cricket_state
        )["batting_team_by_innings"],
        "cricket_players": cricket_players,
        "current_over_balls": list(current_over_balls)[:6],
        "current_over_extras": cricket_state.get("current_over_extras", []),
        "recent_deliveries": cricket_state.get("recent_deliveries", []),
        "required_run_rate": required_run_rate,
        "events": [
            {
                "action": event.action,
                "team": event.team.name if event.team else "",
                "created_at": event.created_at.isoformat(),
                "is_correction": event.action == "undo",
                "was_corrected": event.is_correction and event.action != "undo",
                "correction_action": (event.metadata or {}).get("corrected_action", ""),
                "correction_team": (event.metadata or {}).get("corrected_team", ""),
                "correction_wicket_type": (event.metadata or {}).get("corrected_wicket_type", ""),
                "correction_sport_event": (event.metadata or {}).get("corrected_sport_event", ""),
                "sport_event": (event.metadata or {}).get("sport_event", ""),
                "scorer_name": (event.metadata or {}).get("scorer_name", ""),
                "scorer_team": (event.metadata or {}).get("scorer_team", ""),
                "goal_minute": (event.metadata or {}).get("goal_minute", ""),
                "goal_type": (event.metadata or {}).get("goal_type", ""),
                "wicket_type": (event.metadata or {}).get("wicket_type", ""),
                "runs": event.runs,
            }
            for event in match.score_events.select_related("team")[:20]
        ],
    })
