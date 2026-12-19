from django.utils import timezone
from django.utils.dateparse import parse_datetime


def football_clock_state(match, now=None):
    stored = (match.sport_state or {}).get("football_clock") or {}
    phase = stored.get("phase", "first_half")
    if phase not in {"first_half", "half_time", "second_half", "full_time"}:
        phase = "first_half"
    try:
        elapsed_seconds = max(0, int(stored.get("elapsed_seconds", 0)))
    except (TypeError, ValueError):
        elapsed_seconds = 0
    running = bool(stored.get("running")) and phase in {"first_half", "second_half"}
    try:
        started_value = stored.get("started_at", "")
        started_at = (
            parse_datetime(started_value)
            if running and isinstance(started_value, str)
            else None
        )
    except ValueError:
        started_at = None
    if started_at is not None:
        if timezone.is_naive(started_at):
            started_at = timezone.make_aware(started_at, timezone.get_current_timezone())
        elapsed_seconds += max(
            0,
            int(((now or timezone.now()) - started_at).total_seconds()),
        )
    else:
        running = False
    return {
        "phase": phase,
        "elapsed_seconds": elapsed_seconds,
        "running": running,
    }


def store_football_clock(match, phase, running, now=None):
    now = now or timezone.now()
    current = football_clock_state(match, now)
    state = dict(match.sport_state or {})
    state["football_clock"] = {
        "phase": phase,
        "elapsed_seconds": current["elapsed_seconds"],
        "running": running,
        "started_at": now.isoformat() if running else None,
    }
    match.sport_state = state


def football_match_timeline(match):
    timeline = [
        {
            "label": event.event_type,
            "description": event.description,
            "team": "",
            "created_at": event.created_at,
        }
        for event in match.events.all()
    ]
    for event in match.score_events.select_related("team"):
        metadata = event.metadata or {}
        if event.action == "undo":
            label = "Score correction"
            description = (
                f"Corrected {metadata.get('corrected_sport_event') or metadata.get('corrected_action', 'the latest score')}"
            )
            team = metadata.get("corrected_team", "")
        else:
            label = metadata.get(
                "sport_event",
                event.action.replace("_", " ").title(),
            )
            if event.is_correction:
                label = f"{label} · corrected"
            if metadata.get("scorer_name"):
                description = (
                    f"{metadata['scorer_name']} · "
                    f"{metadata.get('goal_minute', '')}'"
                )
            else:
                description = f"{event.runs} point(s) added"
            team = event.team.name if event.team else ""
        timeline.append({
            "label": label,
            "description": description,
            "team": team,
            "created_at": event.created_at,
        })
    return sorted(timeline, key=lambda event: event["created_at"])
