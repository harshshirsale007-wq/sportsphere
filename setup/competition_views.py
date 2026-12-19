import hashlib
import hmac
import itertools
import json
import logging
import base64
import random
import secrets
import html
import re
import xml.etree.ElementTree as ET
from urllib.parse import quote_plus
from email.utils import parsedate_to_datetime
from io import BytesIO
from datetime import datetime, time, timedelta
from decimal import Decimal

import qrcode
import requests
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.contrib import messages
from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import Count, Prefetch, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.utils import timezone

from .forms import (
    DirectTournamentEntryForm,
    MatchForm,
    MatchScheduleForm,
    MatchScoreForm,
    OrganizerTournamentForm,
    TeamForm,
    TournamentTeamSelectionForm,
)
from .cricket_utils import build_cricket_scoreboard_data
from .football_utils import football_clock_state, football_match_timeline
from .models import (
    Match,
    MatchEvent,
    MatchScorerAssignment,
    Notification,
    PlayerStatistic,
    ScoreEvent,
    SportsNews,
    RegistrationPayment,
    Team,
    TeamMembership,
    Tournament,
    TournamentRegistration,
    UserProfile,
)
from .payments import (
    PaymentGatewayError,
    create_demo_registration_order,
    create_registration_order,
    refund_registration_payment,
    verify_and_capture_payment,
)


logger = logging.getLogger(__name__)


def _current_profile(request):
    user_id = request.session.get("user_id")
    if not user_id:
        messages.info(request, "Please log in to continue.")
        return None
    profile = UserProfile.objects.filter(id=user_id, is_active=True).first()
    if profile is None:
        request.session.pop("user_id", None)
        messages.error(request, "Your account is unavailable. Please log in again.")
    return profile


def _sport_reserved_team_count(tournament, sport):
    return TournamentRegistration.objects.filter(
        tournament=tournament,
        team__sport=sport,
    ).filter(
        Q(status="approved")
        | Q(status="pending", payment_status="paid")
    ).count()


def _sport_team_limit_reached(tournament, sport, exclude_registration_id=None):
    registrations = TournamentRegistration.objects.filter(
        tournament=tournament,
        team__sport=sport,
    ).filter(
        Q(status="approved")
        | Q(status="pending", payment_status="paid")
    )
    if exclude_registration_id:
        registrations = registrations.exclude(id=exclude_registration_id)
    return registrations.count() >= tournament.team_limit_for_sport(sport)


def _all_sport_team_limits_filled(tournament):
    return all(
        _sport_reserved_team_count(tournament, sport)
        >= tournament.team_limit_for_sport(sport)
        for sport in tournament.sport_codes
    )


def _review_tournament_registration(organizer, registration_id, action):
    if action not in {"approve", "reject"}:
        raise ValueError("That registration action is not available.")
    tournament_id = TournamentRegistration.objects.filter(
        id=registration_id,
        tournament__organizer=organizer,
    ).values_list("tournament_id", flat=True).first()
    if tournament_id is None:
        raise TournamentRegistration.DoesNotExist

    with transaction.atomic():
        tournament = Tournament.objects.select_for_update().get(
            id=tournament_id,
            organizer=organizer,
        )
        if tournament.status == "completed":
            raise ValueError("Completed tournaments are read-only.")
        registration = TournamentRegistration.objects.select_for_update().select_related(
            "team",
            "team__captain",
        ).get(id=registration_id, tournament=tournament)
        if registration.status != "pending":
            raise ValueError("This registration has already been reviewed.")

        if action == "approve":
            if _sport_team_limit_reached(
                tournament,
                registration.team.sport,
                exclude_registration_id=registration.id,
            ):
                sport_label = dict(UserProfile.SPORT_CHOICES).get(
                    registration.team.sport,
                    registration.team.sport,
                )
                raise ValueError(
                    f"The {sport_label} division has no available team places."
                )
            registration.status = "approved"
            message = (
                f"{registration.team.name} was approved for {tournament.name}. "
                "Complete the entry fee payment from My Registrations."
                if tournament.registration_fee > 0
                else f"{registration.team.name} was approved for {tournament.name}."
            )
        else:
            registration.status = "rejected"
            message = f"{registration.team.name}'s registration for {tournament.name} was rejected."
        registration.save(update_fields=["status"])
        Notification.objects.create(
            recipient=registration.team.captain,
            message=message,
            url="/my-registrations/",
        )


def _posted_id(request, field_name):
    try:
        identifier = int(request.POST.get(field_name, ""))
    except (TypeError, ValueError):
        return None
    return identifier if identifier > 0 else None


def _is_match_today(match):
    return timezone.localtime(match.scheduled_at).date() == timezone.localdate()


def _fetch_live_world_scores(limit=24):
    cache_key = "sportsphere_live_world_scores"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    scoreboards = [
        ("Football", "soccer", "eng.1"),
        ("Football", "soccer", "uefa.champions"),
        ("Football", "football", "nfl"),
        ("Basketball", "basketball", "nba"),
        ("Baseball", "baseball", "mlb"),
        ("Hockey", "hockey", "nhl"),
        ("Cricket", "cricket", "ipl"),
        ("Tennis", "tennis", "atp"),
    ]
    scores = []
    seen = set()

    for sport_label, sport, league in scoreboards:
        url = f"https://site.api.espn.com/apis/site/v2/sports/{sport}/{league}/scoreboard"
        try:
            response = requests.get(url, timeout=7)
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError):
            continue

        for event in payload.get("events", []):
            competition = (event.get("competitions") or [{}])[0]
            competitors = competition.get("competitors") or []
            if len(competitors) < 2:
                continue
            left = competitors[0]
            right = competitors[1]

            def team_data(team):
                team_info = team.get("team") or {}
                logo = ""
                logos = team_info.get("logos") or []
                if logos:
                    logo = logos[0].get("href", "")
                return {
                    "name": (team_info.get("abbreviation") or team_info.get("shortDisplayName") or team_info.get("displayName") or "TBD"),
                    "logo": logo,
                    "score": str(team.get("score", "0")),
                }

            status = event.get("status") or {}
            status_type = status.get("type") or {}
            status_label = (
                status_type.get("shortDetail")
                or status_type.get("detail")
                or status_type.get("description")
                or "Scheduled"
            )
            status_state = status_type.get("state", "")
            left_team = team_data(left)
            right_team = team_data(right)
            event_links = event.get("links") or []
            event_url = event_links[0].get("href", "") if event_links else ""
            match_key = (
                left_team["name"].casefold(),
                right_team["name"].casefold(),
                str(event.get("date", "")),
            )
            if match_key in seen:
                continue
            seen.add(match_key)
            scores.append({
                "sport": sport_label,
                "league": (event.get("league") or {}).get("abbreviation")
                    or league.upper(),
                "status": status_label,
                "status_state": status_state,
                "home": left_team,
                "away": right_team,
                "url": event_url,
            })

    scores.sort(
        key=lambda row: (
            0 if row["status_state"] == "in" else 1,
            row["sport"],
        )
    )
    scores = scores[:limit]
    cache.set(cache_key, scores, timeout=2 * 60)
    return scores


def home_dashboard(request):
    if request.session.get("user_id"):
        profile = _current_profile(request)
        if profile is not None and profile.role == "organizer":
            return redirect("organizer_dashboard")
        if profile is not None and profile.role == "scoring_staff":
            return redirect("scoring_dashboard")
    match_base = Match.objects.select_related(
        "tournament", "tournament__venue", "venue", "home_team", "away_team"
    )
    match_cards_base = match_base.filter(
        home_team__isnull=False, away_team__isnull=False
    )
    featured_live_match = match_cards_base.filter(status="live").order_by(
        "scheduled_at", "id"
    ).first()
    featured_recent_match = match_cards_base.filter(status="completed").order_by(
        "-scheduled_at", "-id"
    ).first()
    featured_upcoming_matches = list(
        match_cards_base.filter(
            status="scheduled",
            scheduled_at__gte=timezone.now(),
        ).order_by("scheduled_at", "id")[:2]
    )
    recent_completed_matches = list(
        match_cards_base.filter(status="completed").order_by(
            "-scheduled_at", "-id"
        )[:6]
    )
    ticket_matches = list(
        match_cards_base.filter(
            status="scheduled",
            scheduled_at__gte=timezone.now(),
        ).order_by("scheduled_at", "id")[:4]
    )
    approved_memberships = TeamMembership.objects.filter(
        status="approved"
    ).select_related("player", "team").order_by("player__full_name")
    home_players_by_id = {}
    for membership in approved_memberships:
        player = membership.player
        if not player or player.id in home_players_by_id:
            continue
        career = PlayerStatistic.objects.filter(
            player=player,
            tournament__isnull=True,
        ).first()
        home_players_by_id[player.id] = {
            "player": player,
            "team": membership.team,
            "matches": career.matches_played if career else 0,
            "wins": career.wins if career else 0,
            "runs": 0,
            "points": 0,
            "goals": 0,
            "wickets": 0,
        }
    cricket_state_matches = match_base.filter(status="completed")
    for match in cricket_state_matches:
        cricket_state = (match.sport_state or {}).get("cricket") or {}
        for player_id_text, batter in (cricket_state.get("batter_scores") or {}).items():
            if not isinstance(batter, dict):
                continue
            row = home_players_by_id.get(int(player_id_text)) if str(player_id_text).isdigit() else None
            if row:
                row["runs"] += int(batter.get("runs", 0) or 0)
        for player_id_text, bowler in (cricket_state.get("bowler_stats") or {}).items():
            if not isinstance(bowler, dict):
                continue
            row = home_players_by_id.get(int(player_id_text)) if str(player_id_text).isdigit() else None
            if row:
                row["wickets"] += int(bowler.get("wickets", 0) or 0)
    for event in ScoreEvent.objects.select_related("match", "team").filter(
        match__status="completed"
    ):
        metadata = event.metadata or {}
        scorer_id = metadata.get("scorer_id")
        if scorer_id:
            row = home_players_by_id.get(int(scorer_id)) if str(scorer_id).isdigit() else None
            if row:
                row["goals"] += int(metadata.get("points", 1) or 1)
        elif event.actor_id:
            row = home_players_by_id.get(event.actor_id)
            if row:
                row["points"] += int(event.runs or 0)
    home_players = sorted(
        home_players_by_id.values(),
        key=lambda row: (
            -row["wins"],
            -(row["runs"] + row["points"] + row["goals"]),
            row["player"].full_name.casefold(),
        ),
    )[:8]
    featured_home_match = featured_live_match or featured_recent_match
    active_team_count = Team.objects.filter(is_synthetic=False).count()
    active_sport_codes = sorted(set(
        Team.objects.filter(is_synthetic=False).exclude(sport="").values_list("sport", flat=True)
    ) | set(
        Tournament.objects.exclude(sport="").values_list("sport", flat=True)
    ))
    sport_labels = dict(UserProfile.SPORT_CHOICES)
    active_sports = [sport_labels.get(code, code) for code in active_sport_codes]
    return render(request, "index.html", {
        "featured_tournaments": Tournament.objects.filter(
            status__in=["registration", "in_progress"]
        ).select_related("venue")[:4],
        "home_match_cards": [
            {
                "title": "LIVE MATCH" if featured_live_match else "LAST MATCH",
                "match": featured_home_match,
                "empty_message": "No live or recent matches yet.",
            },
            {
                "title": "NEXT MATCH",
                "match": featured_upcoming_matches[0] if featured_upcoming_matches else None,
                "empty_message": "No upcoming matches scheduled.",
            },
            {
                "title": "UPCOMING MATCH",
                "match": featured_upcoming_matches[1] if len(featured_upcoming_matches) > 1 else None,
                "empty_message": "Browse the fixture list for upcoming matches.",
            },
        ],
        "featured_matches": match_base.filter(
            Q(status="live")
            | Q(status="scheduled", scheduled_at__gte=timezone.now())
        ).order_by("scheduled_at", "id")[:6],
        "recent_completed_matches": recent_completed_matches,
        "ticket_matches": ticket_matches,
        "home_players": home_players,
        "featured_news": _fetch_live_sports_news(limit=6),
        "site_team_count": Team.objects.count(),
        "active_team_count": active_team_count,
        "live_world_scores": _fetch_live_world_scores(),
        "active_sports": active_sports,
        "active_sport_count": len(active_sports),
        "active_tournament_count": Tournament.objects.filter(
            status__in=["registration", "in_progress"]
        ).count(),
        "completed_match_count": match_base.filter(status="completed").count(),
        "live_match_count": match_base.filter(status="live").count(),
        "upcoming_match_count": match_base.filter(
            status="scheduled",
            scheduled_at__gte=timezone.now(),
        ).count(),
        "ranked_teams": Team.objects.filter(
            is_synthetic=False
        ).annotate(
            approved_member_count=Count(
                "memberships",
                filter=Q(memberships__status="approved"),
            )
        ).select_related("captain").order_by(
            "-approved_member_count", "name"
        )[:5],
    })


def organizer_dashboard(request):
    profile = _current_profile(request)
    if profile is None:
        return redirect("login")
    if profile.role != "organizer":
        messages.error(request, "The organizer dashboard is only available to tournament organizers.")
        return redirect("home")

    if request.method == "POST" and request.POST.get("registration_action"):
        try:
            registration_id = _posted_id(request, "registration_id")
            if registration_id is None:
                raise TournamentRegistration.DoesNotExist
            _review_tournament_registration(
                profile,
                registration_id,
                request.POST["registration_action"],
            )
        except TournamentRegistration.DoesNotExist:
            messages.error(request, "That registration is not available to you.")
        except ValueError as error:
            messages.error(request, str(error))
        else:
            messages.success(
                request,
                "Registration approved. The captain can now pay the entry fee."
                if request.POST["registration_action"] == "approve"
                else "Registration rejected.",
            )
        return redirect("organizer_dashboard")

    form = OrganizerTournamentForm(
        request.POST or None,
        organizer=profile,
    )
    if request.method == "POST" and form.is_valid():
        tournament = form.save(commit=False)
        tournament.organizer = profile
        tournament.save()
        messages.success(request, f"{tournament.name} is ready to manage.")
        return redirect("organizer_dashboard")

    tournaments = Tournament.objects.filter(organizer=profile).annotate(
        pending_registration_count=Count(
            "registrations",
            filter=Q(
                registrations__status="pending",
                registrations__withdrawal_request_status="",
            ),
        ),
        approved_team_count=Count(
            "registrations",
            filter=Q(
                registrations__status="approved",
                registrations__payment_status="paid",
            ),
        ),
    )
    registrations = TournamentRegistration.objects.filter(
        tournament__organizer=profile,
    )
    registration_counts = registrations.aggregate(
        total=Count("id"),
        pending=Count(
            "id",
            filter=Q(status="pending", withdrawal_request_status="")
            & ~Q(partner_status="pending"),
        ),
        reviewed=Count("id", filter=~Q(status="pending")),
        withdrawal_requests=Count(
            "id",
            filter=Q(withdrawal_request_status="requested"),
        ),
    )
    return render(request, "organizer/dashboard.html", {
        "profile": profile,
        "active_nav": "overview",
        "form": form,
        "tournaments": tournaments,
        "pending_registration_count": registration_counts["pending"],
        "registration_counts": registration_counts,
        "withdrawal_requests": registrations.filter(
            withdrawal_request_status="requested",
            status__in=["pending", "approved"],
        ).select_related(
            "tournament", "team", "team__captain", "registered_by", "partner",
        ).order_by("registered_at"),
        "pending_registrations": registrations.filter(
            status="pending",
            withdrawal_request_status="",
        ).exclude(partner_status="pending").select_related(
            "tournament", "team", "team__captain", "registered_by", "partner",
        ).order_by("registered_at"),
        "reviewed_registrations": registrations.exclude(
            status="pending",
        ).exclude(partner_status="pending").select_related(
            "tournament", "team", "team__captain", "registered_by", "partner",
        ).prefetch_related("payment_attempts").order_by("-registered_at", "-id"),
        "total_matches": Match.objects.filter(tournament__organizer=profile).count(),
    })


def tournament_list(request):
    profile = _current_profile(request) if request.session.get("user_id") else None
    if request.method == "POST" and profile is None:
        return redirect("login")

    form = (
        OrganizerTournamentForm(organizer=profile)
        if profile is not None and profile.role == "organizer"
        else None
    )
    if request.method == "POST":
        if profile.role != "organizer":
            messages.error(request, "Only tournament organizers can create tournaments.")
            return redirect("tournament_list")
        form = OrganizerTournamentForm(request.POST, organizer=profile)
        if form.is_valid():
            tournament = form.save(commit=False)
            tournament.organizer = profile
            tournament.save()
            messages.success(request, "Tournament created. Teams can now register.")
            return redirect("organizer_dashboard")

    tournaments = Tournament.objects.select_related("organizer", "venue").annotate(
        approved_team_count=Count(
            "registrations",
            filter=Q(
                registrations__status="approved",
                registrations__payment_status="paid",
            ),
        ),
        reserved_team_count=Count(
            "registrations",
            filter=Q(
                registrations__status="approved",
            ) | Q(
                registrations__status="pending",
                registrations__payment_status="paid",
            ),
        )
    )
    if profile is None or profile.role != "organizer":
        tournaments = tournaments.filter(registration_status__in=["open", "closed"])
    sport = request.GET.get("sport", "")
    if sport in dict(UserProfile.SPORT_CHOICES):
        tournaments = tournaments.filter(
            Q(sport=sport) | Q(sports__contains=[sport])
        )
    tournaments = list(tournaments)
    _attach_completed_tournament_champions(tournaments)
    if profile is not None and profile.role == "captain":
        approved_tournament_ids = set(
            TournamentRegistration.objects.filter(
                team__captain=profile,
                status="approved",
            ).values_list("tournament_id", flat=True)
        )
        captain_team_sports = set(
            Team.objects.filter(captain=profile).values_list("sport", flat=True)
        )
        for tournament in tournaments:
            tournament.captain_has_approved_registration = (
                tournament.id in approved_tournament_ids
            )
            available_sports = [
                sport for sport in tournament.sport_codes
                if sport in captain_team_sports
                and not _sport_team_limit_reached(tournament, sport)
            ]
            tournament.can_accept_team_requests = (
                _can_register(tournament)
                and bool(available_sports)
            )

    return render(request, "tournaments.html", {
        "layout_template": (
            "organizer/base.html"
            if profile is not None and profile.role == "organizer"
            else "base.html"
        ),
        "active_nav": "tournaments",
        "tournaments": tournaments,
        "form": form,
        "profile": profile,
        "selected_sport": sport,
        "sports": UserProfile.SPORT_CHOICES,
    })


def create_team(request):
    profile = _current_profile(request) if request.session.get("user_id") else None
    if profile is None:
        return redirect("login")
    if profile.role != "captain":
        messages.error(request, "Only team captains can create teams.")
        return redirect("home")

    form = TeamForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        team = form.save(commit=False)
        team.captain = profile
        try:
            with transaction.atomic():
                team.save()
                TeamMembership.objects.create(
                    team=team,
                    player=profile,
                    status="approved",
                )
        except IntegrityError:
            form.add_error("name", "A team with this name already exists for that sport.")
        else:
            messages.success(request, f"{team.name} has been created.")
            return redirect("team_detail", team_id=team.id)

    return render(request, "create_team.html", {
        "layout_template": "base.html",
        "profile": profile,
        "form": form,
    })


def register_team(request, tournament_id):
    profile = _current_profile(request) if request.session.get("user_id") else None
    if profile is None:
        return redirect("login")
    if profile.role not in {"player", "captain"}:
        messages.error(request, "Only players and team captains can register for tournaments.")
        return redirect("tournament_detail", tournament_id=tournament_id)
    tournament = get_object_or_404(
        Tournament.objects.select_related("organizer", "venue"),
        id=tournament_id,
    )
    if TournamentRegistration.objects.filter(
        tournament=tournament,
        team__captain=profile,
        status="approved",
    ).exists():
        messages.info(
            request,
            "Your team is already approved for this tournament. Check My Registrations for any payment due.",
        )
        return redirect("tournament_detail", tournament_id=tournament.id)
    if not _can_register(tournament):
        messages.error(request, "Team registration is closed for this tournament.")
        return redirect("tournament_detail", tournament_id=tournament.id)

    selection_form = TournamentTeamSelectionForm(
        request.POST if request.method == "POST" else None,
        captain=profile,
        tournament=tournament,
    )
    direct_form = DirectTournamentEntryForm(
        request.POST if request.method == "POST" and "entry_type" in request.POST else None,
        player=profile,
        tournament=tournament,
    )
    if request.method == "POST":
        is_direct_submission = "entry_type" in request.POST
        active_form = direct_form if is_direct_submission else selection_form
        if active_form.is_valid():
            try:
                with transaction.atomic():
                    locked_tournament = Tournament.objects.select_for_update().get(
                        id=tournament.id
                    )
                    if not _can_register(locked_tournament):
                        raise ValueError("Team registration is closed for this tournament.")
                    partner = None
                    entry_type = "team"
                    if is_direct_submission:
                        sport = direct_form.cleaned_data["sport"]
                        entry_type = direct_form.cleaned_data["entry_type"]
                        partner = direct_form.cleaned_data.get("partner")
                        if sport not in locked_tournament.sport_codes:
                            raise ValueError("Choose a sport included in this tournament.")
                        if entry_type == "doubles" and partner is None:
                            raise ValueError("Choose a doubles partner.")
                        active_direct_entries = TournamentRegistration.objects.filter(
                            tournament=locked_tournament,
                            entry_sport=sport,
                            status__in=["pending", "approved"],
                        ).filter(
                            Q(registered_by=profile)
                            | Q(partner=profile)
                            | (
                                Q(registered_by=partner)
                                | Q(partner=partner)
                            ) if partner is not None else Q(pk__in=[])
                        )
                        if active_direct_entries.exists():
                            raise ValueError(
                                "You or your partner already have an active entry "
                                "for this sport."
                            )
                        if entry_type == "doubles":
                            pair_names = sorted([profile.full_name, partner.full_name])
                            pair_name = f"{pair_names[0]} / {pair_names[1]} - Doubles"
                        else:
                            pair_name = f"{profile.full_name} - Singles"
                        pair_name = pair_name[:120]
                        team, _ = Team.objects.get_or_create(
                            name=pair_name,
                            sport=sport,
                            defaults={
                                "captain": profile,
                                "vice_captain": partner if entry_type == "doubles" else None,
                                "is_synthetic": True,
                            },
                        )
                        team.is_synthetic = True
                        team.captain = profile
                        team.vice_captain = partner if entry_type == "doubles" else None
                        team.save(update_fields=["is_synthetic", "captain", "vice_captain"])
                        TeamMembership.objects.update_or_create(
                            team=team,
                            player=profile,
                            defaults={"status": "approved"},
                        )
                        if partner is not None:
                            TeamMembership.objects.update_or_create(
                                team=team,
                                player=partner,
                                defaults={"status": "approved"},
                            )
                    else:
                        team = selection_form.cleaned_data["team"]
                        sport = team.sport
                        if team.captain_id != profile.id or sport not in locked_tournament.sport_codes:
                            raise ValueError("Choose a team you captain that matches this tournament's sport.")
                    if _sport_team_limit_reached(locked_tournament, team.sport):
                        sport_label = dict(UserProfile.SPORT_CHOICES).get(team.sport, team.sport)
                        raise ValueError(
                            f"The {sport_label} division has reached its team limit."
                        )
                    if entry_type == "team":
                        _validate_team_squad(team, locked_tournament)

                    existing_registration = TournamentRegistration.objects.filter(
                        tournament=locked_tournament,
                        team=team,
                    ).first()
                    if existing_registration and existing_registration.status in {
                        "pending",
                        "approved",
                    }:
                        raise ValueError("This team already has an active registration for the tournament.")
                    if existing_registration:
                        existing_registration.registered_by = profile
                        existing_registration.status = "pending"
                        existing_registration.payment_status = (
                            "unpaid" if locked_tournament.registration_fee > 0 else "paid"
                        )
                        existing_registration.withdrawal_request_status = ""
                        existing_registration.group_name = ""
                        existing_registration.partner = partner
                        existing_registration.entry_sport = sport
                        existing_registration.entry_type = entry_type
                        existing_registration.partner_status = (
                            "pending" if entry_type == "doubles" else ""
                        )
                        existing_registration.save(update_fields=[
                            "registered_by",
                            "status",
                            "payment_status",
                            "withdrawal_request_status",
                            "group_name",
                            "partner",
                            "entry_sport",
                            "entry_type",
                            "partner_status",
                        ])
                    else:
                        existing_registration = TournamentRegistration.objects.create(
                            tournament=locked_tournament,
                            team=team,
                            registered_by=profile,
                            partner=partner,
                            entry_sport=sport,
                            entry_type=entry_type,
                            partner_status="pending" if entry_type == "doubles" else "",
                            status="pending",
                            payment_status=(
                                "unpaid" if locked_tournament.registration_fee > 0 else "paid"
                            ),
                        )
                    Notification.objects.create(
                        recipient=locked_tournament.organizer,
                        message=f"{team.name} requested a place in {locked_tournament.name} and is awaiting your review.",
                        url="/organizer/registrations/",
                    )
                    if partner is not None:
                        Notification.objects.create(
                            recipient=partner,
                            message=(
                                f"{profile.full_name} invited you to a doubles entry "
                                f"for {locked_tournament.name}. Accept or decline the invitation."
                            ),
                            url="/my-registrations/",
                        )
            except ValueError as error:
                messages.error(request, str(error))
            except IntegrityError:
                messages.error(request, "This team already has a registration for the tournament.")
            else:
                messages.success(
                    request,
                    "Registration submitted. It is now pending organizer review.",
                )
                return redirect("my_registrations")

    return render(request, "register_team.html", {
        "layout_template": "base.html",
        "profile": profile,
        "tournament": tournament,
        "selection_form": selection_form,
        "direct_form": direct_form,
        "sport_settings_by_sport": _tournament_sport_settings(tournament),
        "captain_teams": Team.objects.filter(
            captain=profile,
            sport__in=tournament.sport_codes,
        ).prefetch_related("memberships__player").order_by("name"),
    })


def registration_payment(request, registration_id):
    profile = _current_profile(request) if request.session.get("user_id") else None
    if profile is None:
        return redirect("login")
    if profile.role not in {"player", "captain"}:
        messages.error(request, "Only players and team captains can pay tournament registration fees.")
        return redirect("home")
    registration = get_object_or_404(
        TournamentRegistration.objects.select_related(
            "tournament", "team", "registered_by", "partner",
        ).filter(
            Q(team__captain=profile)
            | Q(registered_by=profile)
            | Q(partner=profile)
        ),
        id=registration_id,
    )
    if registration.payment_status == "paid":
        messages.info(request, "This tournament registration has already been paid.")
        return redirect("my_registrations")
    if registration.status != "approved":
        messages.info(request, "Payment will be available after the organizer approves your request.")
        return redirect("my_registrations")
    payment_method = request.GET.get("method", "online")
    if payment_method not in {"online", "card"}:
        messages.error(request, "Choose a valid payment method and try again.")
        return redirect("my_registrations")
    payment_mode = settings.REGISTRATION_PAYMENT_MODE
    if payment_mode not in {"demo", "razorpay"}:
        logger.error("Unsupported registration payment mode: %s", payment_mode)
        messages.error(request, "Tournament payment mode is not configured correctly.")
        return redirect("my_registrations")
    if payment_mode == "razorpay" and (
        not settings.RAZORPAY_KEY_ID or not settings.RAZORPAY_KEY_SECRET
    ):
        messages.error(request, "Online payments are not configured. Please contact the tournament organizer.")
        return redirect("my_registrations")
    payments = registration.payment_attempts.filter(
        status="created",
        amount=registration.tournament.registration_fee,
    )
    if payment_mode == "demo":
        payments = payments.filter(provider_order_id__startswith="demo_order_")
    else:
        payments = payments.exclude(provider_order_id__startswith="demo_order_")
    payment = payments.first()
    if payment is None:
        messages.error(request, "No active payment order is available. Please retry payment.")
        return redirect("my_registrations")

    checkout_data = {
        "mode": payment_mode,
        "amount": int(payment.amount * 100),
        "currency": payment.currency,
    }
    if payment_mode == "demo":
        payment_token = signing.dumps(
            {"payment_id": payment.id},
            salt="setup.registration-demo-payment",
        )
        base_url = (
            settings.DEMO_PAYMENT_PUBLIC_BASE_URL
            or request.build_absolute_uri("/").rstrip("/")
        )
        phone_payment_url = (
            f"{base_url}{reverse('demo_registration_payment', args=[payment_token])}"
        )
        qr_image = qrcode.make(phone_payment_url)
        qr_buffer = BytesIO()
        qr_image.save(qr_buffer, format="PNG")
        checkout_data.update({
            "phone_payment_url": phone_payment_url,
            "qr_code": (
                "data:image/png;base64,"
                + base64.b64encode(qr_buffer.getvalue()).decode("ascii")
            ),
            "status_url": reverse(
                "demo_registration_payment_status",
                args=[payment.id],
            ),
        })
    else:
        checkout_data.update({
            "key": settings.RAZORPAY_KEY_ID,
            "order_id": payment.provider_order_id,
            "name": "Sportsphere",
            "description": f"{registration.tournament.name} team entry",
            "prefill": {
                "name": profile.full_name,
                "email": profile.email,
                "contact": profile.phone,
            },
            "callback_url": reverse(
                "verify_registration_payment",
                args=[registration.id],
            ),
        })

    response = render(request, "registration_payment.html", {
        "layout_template": "base.html",
        "profile": profile,
        "registration": registration,
        "payment": payment,
        "payment_mode": payment_mode,
        "payment_method": payment_method,
        "checkout_data": checkout_data,
    })
    if payment_mode == "demo":
        response["Cache-Control"] = "no-store"
        response["Referrer-Policy"] = "no-referrer"
    return response


@ensure_csrf_cookie
def demo_registration_payment(request, token):
    if settings.REGISTRATION_PAYMENT_MODE != "demo":
        raise Http404
    try:
        token_data = signing.loads(
            token,
            salt="setup.registration-demo-payment",
            max_age=900,
        )
        payment_id = int(token_data["payment_id"])
    except (signing.BadSignature, KeyError, TypeError, ValueError):
        return HttpResponse(
            "This demo payment link is invalid or has expired. Ask the captain to reopen checkout.",
            status=410,
        )

    payment = get_object_or_404(
        RegistrationPayment.objects.select_related(
            "registration",
            "registration__tournament",
            "registration__team",
        ),
        id=payment_id,
        provider_order_id__startswith="demo_order_",
    )
    notice = (
        "This demo payment has already been completed."
        if payment.status == "paid"
        else ""
    )
    response_status = 200
    if request.method == "POST":
        if payment.status == "paid":
            notice = "This demo payment has already been completed."
        elif payment.status != "created":
            notice = "This demo payment is no longer available."
            response_status = 409
        elif (
            payment.registration.status != "approved"
            or payment.registration.payment_status != "unpaid"
        ):
            notice = "This registration is no longer waiting for payment."
            response_status = 409
        else:
            try:
                entered_amount = Decimal(request.POST.get("amount", ""))
            except (ArithmeticError, TypeError, ValueError):
                entered_amount = None
            if (
                entered_amount is None
                or not entered_amount.is_finite()
                or entered_amount != payment.amount
            ):
                notice = "Enter the exact demo amount shown to continue."
                response_status = 400
            else:
                demo_payment_id = f"demo_pay_{secrets.token_hex(12)}"
                try:
                    result = _settle_registration_payment(payment.id, demo_payment_id)
                except (PaymentGatewayError, RegistrationPayment.DoesNotExist,
                        Tournament.DoesNotExist, TournamentRegistration.DoesNotExist):
                    logger.exception("Unable to complete a demo registration payment.")
                    notice = "The demo payment could not be completed. Reopen checkout and try again."
                    response_status = 503
                else:
                    payment.refresh_from_db()
                    if result == "paid":
                        notice = "Demo payment complete. No money was transferred."
                    else:
                        notice = "Demo payment was not accepted because the registration is no longer available."
                        response_status = 409

    response = render(request, "demo_registration_payment.html", {
        "payment": payment,
        "registration": payment.registration,
        "notice": notice,
    }, status=response_status)
    response["Cache-Control"] = "no-store"
    response["Referrer-Policy"] = "no-referrer"
    return response


def demo_registration_payment_status(request, payment_id):
    profile = _current_profile(request) if request.session.get("user_id") else None
    if profile is None:
        return JsonResponse({"error": "Login required."}, status=401)
    if profile.role not in {"player", "captain"} or settings.REGISTRATION_PAYMENT_MODE != "demo":
        return JsonResponse({"error": "Demo payment status is unavailable."}, status=403)
    payment = get_object_or_404(
        RegistrationPayment.objects.select_related(
            "registration",
            "registration__team",
            "registration__registered_by",
            "registration__partner",
        ).filter(
            Q(registration__team__captain=profile)
            | Q(registration__registered_by=profile)
            | Q(registration__partner=profile)
        ),
        id=payment_id,
        provider_order_id__startswith="demo_order_",
    )
    return JsonResponse({
        "payment_status": payment.status,
        "registration_status": payment.registration.payment_status,
    })


def retry_registration_payment(request, registration_id):
    profile = _current_profile(request) if request.session.get("user_id") else None
    if profile is None:
        return redirect("login")
    if profile.role not in {"player", "captain"}:
        messages.error(request, "Only players and team captains can pay tournament registration fees.")
        return redirect("home")
    if request.method != "POST":
        return redirect("my_registrations")
    payment_method = request.POST.get("payment_method", "online")
    if payment_method not in {"online", "card"}:
        messages.error(request, "Choose a valid payment method and try again.")
        return redirect("my_registrations")
    registration = get_object_or_404(
        TournamentRegistration.objects.select_related(
            "tournament", "team", "registered_by", "partner",
        ).filter(
            Q(team__captain=profile)
            | Q(registered_by=profile)
            | Q(partner=profile)
        ),
        id=registration_id,
    )
    if (
        registration.status != "approved"
        or registration.payment_status == "paid"
        or registration.tournament.registration_fee <= 0
    ):
        messages.error(request, "This registration does not need a payment.")
        return redirect("my_registrations")
    if (
        payment_method == "card"
        and settings.REGISTRATION_PAYMENT_MODE == "demo"
        and request.POST.get("demo_card_validated") != "1"
    ):
        messages.error(request, "Complete the demo card validation before continuing.")
        return redirect("my_registrations")
    payments = registration.payment_attempts.filter(
        status="created",
        amount=registration.tournament.registration_fee,
    )
    if settings.REGISTRATION_PAYMENT_MODE == "demo":
        payments = payments.filter(provider_order_id__startswith="demo_order_")
    else:
        payments = payments.exclude(provider_order_id__startswith="demo_order_")
    payment = payments.first()
    if payment is None:
        try:
            with transaction.atomic():
                locked_tournament = Tournament.objects.select_for_update().get(
                    id=registration.tournament_id,
                )
                locked_registration = TournamentRegistration.objects.select_for_update().get(
                    id=registration.id,
                    team__captain=profile,
                )
                if locked_registration.payment_status == "paid":
                    messages.info(request, "This registration has already been paid.")
                    return redirect("my_registrations")
                if locked_registration.status != "approved":
                    raise ValueError("The organizer must approve this registration before payment.")
                active_payments = locked_registration.payment_attempts.filter(
                    status="created",
                    amount=locked_tournament.registration_fee,
                )
                if settings.REGISTRATION_PAYMENT_MODE == "demo":
                    active_payments = active_payments.filter(
                        provider_order_id__startswith="demo_order_",
                    )
                else:
                    active_payments = active_payments.exclude(
                        provider_order_id__startswith="demo_order_",
                    )
                payment = active_payments.first()
                if payment is None:
                    if settings.REGISTRATION_PAYMENT_MODE == "demo":
                        payment = create_demo_registration_order(locked_registration)
                    elif settings.REGISTRATION_PAYMENT_MODE == "razorpay":
                        payment = create_registration_order(locked_registration)
                    else:
                        raise PaymentGatewayError(
                            "Tournament payment mode is not configured correctly."
                        )
        except ValueError as error:
            messages.error(request, str(error))
            return redirect("my_registrations")
        except PaymentGatewayError as error:
            logger.warning("Unable to retry a tournament registration payment: %s", error)
            messages.error(request, str(error))
            return redirect("my_registrations")
    if payment_method == "card" and settings.REGISTRATION_PAYMENT_MODE == "demo":
        is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
        try:
            result = _settle_registration_payment(
                payment.id,
                f"demo_pay_{secrets.token_hex(12)}",
            )
        except (
            PaymentGatewayError,
            RegistrationPayment.DoesNotExist,
            Tournament.DoesNotExist,
            TournamentRegistration.DoesNotExist,
        ):
            logger.exception("Unable to complete a demo card registration payment.")
            if is_ajax:
                return JsonResponse(
                    {"status": "error", "message": "The demo card payment could not be completed. Please try again."},
                    status=503,
                )
            messages.error(request, "The demo card payment could not be completed. Please try again.")
            return redirect("my_registrations")
        if result == "paid":
            if is_ajax:
                return JsonResponse({
                    "status": "paid",
                    "message": "Demo card payment complete. No money was transferred.",
                })
            messages.success(
                request,
                "Demo card payment complete. No money was transferred, and card details were not sent or stored.",
            )
        else:
            if is_ajax:
                return JsonResponse(
                    {"status": "error", "message": "This demo payment was not accepted because the registration is no longer available."},
                    status=409,
                )
            messages.error(
                request,
                "This demo payment was not accepted because the registration is no longer available.",
            )
        return redirect("my_registrations")

    payment_url = reverse("registration_payment", args=[registration.id])
    return redirect(f"{payment_url}?method={payment_method}")


def _settle_registration_payment(registration_payment_id, provider_payment_id):
    with transaction.atomic():
        registration_id = RegistrationPayment.objects.values_list(
            "registration_id",
            flat=True,
        ).get(id=registration_payment_id)
        tournament_id = TournamentRegistration.objects.values_list(
            "tournament_id",
            flat=True,
        ).get(id=registration_id)
        tournament = Tournament.objects.select_for_update().get(
            id=tournament_id
        )
        registration = TournamentRegistration.objects.select_for_update().select_related(
            "team",
        ).get(id=registration_id)
        payment = RegistrationPayment.objects.select_for_update().get(
            id=registration_payment_id,
            registration=registration,
        )

        if payment.status == "refunded":
            return "refunded"
        if payment.status == "paid":
            if payment.provider_payment_id == provider_payment_id:
                return "paid"
            if not payment.provider_order_id.startswith("demo_order_"):
                refund_registration_payment(
                    provider_payment_id,
                    payment.amount,
                    payment.currency,
                )
            return "refunded"
        if payment.provider_payment_id and payment.provider_payment_id != provider_payment_id:
            raise PaymentGatewayError(
                "Another payment was already captured for this order. Please contact support."
            )

        payment.provider_payment_id = provider_payment_id
        if registration.payment_status == "paid" or registration.status != "approved":
            if not payment.provider_order_id.startswith("demo_order_"):
                refund_registration_payment(
                    provider_payment_id,
                    payment.amount,
                    payment.currency,
                )
            if payment.status != "paid":
                payment.status = "refunded"
                payment.save(update_fields=["status", "provider_payment_id"])
            return "refunded"

        if _sport_team_limit_reached(
            tournament,
            registration.team.sport,
            exclude_registration_id=registration.id,
        ):
            if not payment.provider_order_id.startswith("demo_order_"):
                refund_registration_payment(
                    provider_payment_id,
                    payment.amount,
                    payment.currency,
                )
            payment.status = "refunded"
            payment.save(update_fields=["status", "provider_payment_id"])
            return "refunded"

        payment.status = "paid"
        payment.paid_at = timezone.now()
        payment.save(update_fields=["status", "provider_payment_id", "paid_at"])
        registration.payment_status = "paid"
        registration.save(update_fields=["payment_status"])
        Notification.objects.create(
            recipient=tournament.organizer,
            message=f"{registration.team.name} completed payment for {tournament.name}; the team is confirmed.",
            url=f"/tournaments/{tournament.id}/",
        )
        return "paid"


def remove_approved_registration(request, registration_id):
    profile = _current_profile(request) if request.session.get("user_id") else None
    if profile is None:
        return redirect("login")
    if profile.role != "organizer":
        messages.error(request, "Only tournament organizers can remove approved teams.")
        return redirect("home")
    if request.method != "POST":
        return redirect("organizer_registrations")


    tournament_id = TournamentRegistration.objects.filter(
        id=registration_id,
        tournament__organizer=profile,
    ).values_list("tournament_id", flat=True).first()
    if tournament_id is None:
        messages.error(request, "That registration is not available to you.")
        return redirect("organizer_registrations")

    demo_refund = False
    try:
        with transaction.atomic():
            tournament = Tournament.objects.select_for_update().get(
                id=tournament_id,
                organizer=profile,
            )
            if tournament.status == "completed":
                raise ValueError("Completed tournaments are read-only.")
            registration = TournamentRegistration.objects.select_for_update().select_related(
                "team",
            ).get(id=registration_id, tournament=tournament)
            if registration.status != "approved":
                raise ValueError("Only an approved team can be removed with this action.")

            paid_payments = list(registration.payment_attempts.filter(status="paid"))
            demo_refund = any(
                payment.provider_order_id.startswith("demo_order_")
                for payment in paid_payments
            )
            for payment in paid_payments:
                if not payment.provider_order_id.startswith("demo_order_"):
                    refund_registration_payment(
                        payment.provider_payment_id,
                        payment.amount,
                        payment.currency,
                    )
                payment.status = "refunded"
                payment.save(update_fields=["status"])

            registration.status = "withdrawn"
            if paid_payments:
                registration.payment_status = "refunded"
            registration.save(update_fields=["status", "payment_status"])
            tournament.matches.filter(
                Q(home_team=registration.team) | Q(away_team=registration.team),
                status="scheduled",
            ).update(
                status="cancelled",
                result_summary="Team withdrawn by tournament organizer.",
            )
            Notification.objects.create(
                recipient=registration.team.captain,
                message=(
                    f"{registration.team.name} was removed from {tournament.name} "
                    "by the organizer."
                ),
                url=f"/tournaments/{tournament.id}/",
            )
    except TournamentRegistration.DoesNotExist:
        messages.error(request, "That registration is no longer available.")
        return redirect("organizer_registrations")
    except PaymentGatewayError as error:
        logger.error("Unable to refund an approved tournament registration: %s", error)
        messages.error(request, str(error))
        return redirect("organizer_registrations")
    except ValueError as error:
        messages.error(request, str(error))
        return redirect("organizer_registrations")

    if paid_payments and demo_refund:
        messages.success(
            request,
            f"{registration.team.name} was removed from {tournament.name}. "
            "Its demo payment was marked refunded in Sportsphere; no money was transferred.",
        )
    elif paid_payments:
        messages.success(
            request,
            f"{registration.team.name} was removed from {tournament.name}; "
            "the entry fee was refunded.",
        )
    else:
        messages.success(
            request,
            f"{registration.team.name} was removed from {tournament.name}.",
        )
    return redirect("organizer_registrations")


def _resolve_captain_withdrawal_request(organizer, registration_id, approve):
    tournament_id = TournamentRegistration.objects.filter(
        id=registration_id,
        tournament__organizer=organizer,
    ).values_list("tournament_id", flat=True).first()
    if tournament_id is None:
        raise TournamentRegistration.DoesNotExist

    with transaction.atomic():
        tournament = Tournament.objects.select_for_update().get(
            id=tournament_id,
            organizer=organizer,
        )
        if tournament.status == "completed":
            raise ValueError("Completed tournaments are read-only.")
        registration = TournamentRegistration.objects.select_for_update().select_related(
            "team",
            "team__captain",
        ).get(id=registration_id, tournament=tournament)
        if (
            registration.withdrawal_request_status != "requested"
            or registration.status not in {"pending", "approved"}
        ):
            raise ValueError("This withdrawal request is no longer waiting for review.")

        if approve:
            paid_payments = list(registration.payment_attempts.filter(status="paid"))
            for payment in paid_payments:
                if not payment.provider_order_id.startswith("demo_order_"):
                    refund_registration_payment(
                        payment.provider_payment_id,
                        payment.amount,
                        payment.currency,
                    )
                payment.status = "refunded"
                payment.save(update_fields=["status"])

            registration.status = "withdrawn"
            registration.withdrawal_request_status = ""
            if paid_payments:
                registration.payment_status = "refunded"
            registration.save(update_fields=[
                "status",
                "payment_status",
                "withdrawal_request_status",
            ])
            tournament.matches.filter(
                Q(home_team=registration.team) | Q(away_team=registration.team),
                status="scheduled",
            ).update(
                status="cancelled",
                result_summary="Team withdrawn at the captain's request.",
            )
            message = (
                f"Your withdrawal request for {registration.team.name} from "
                f"{tournament.name} was approved."
            )
            if paid_payments:
                message += " The entry fee was refunded."
        else:
            paid_payments = []
            registration.withdrawal_request_status = "declined"
            registration.save(update_fields=["withdrawal_request_status"])
            message = (
                f"Your withdrawal request for {registration.team.name} from "
                f"{tournament.name} was declined by the organizer."
            )

        Notification.objects.create(
            recipient=registration.team.captain,
            message=message,
            url=f"/tournaments/{tournament.id}/",
        )
        return registration, tournament, paid_payments


def verify_registration_payment(request, registration_id):
    profile = _current_profile(request) if request.session.get("user_id") else None
    if profile is None:
        return redirect("login")
    if request.method != "POST":
        return redirect("my_registrations")
    if profile.role not in {"player", "captain"}:
        messages.error(request, "Only players and team captains can verify tournament payments.")
        return redirect("home")

    order_id = request.POST.get("razorpay_order_id", "")
    payment_id = request.POST.get("razorpay_payment_id", "")
    signature = request.POST.get("razorpay_signature", "")
    if (
        not order_id.startswith("order_")
        or not payment_id.startswith("pay_")
        or len(order_id) > 64
        or len(payment_id) > 64
        or not order_id[6:].replace("_", "").isascii()
        or not order_id[6:].replace("_", "").isalnum()
        or not payment_id[4:].replace("_", "").isascii()
        or not payment_id[4:].replace("_", "").isalnum()
        or len(signature) != 64
        or any(character not in "0123456789abcdef" for character in signature)
    ):
        messages.error(request, "The payment provider returned invalid or incomplete payment details.")
        return redirect("my_registrations")

    payment = get_object_or_404(
        RegistrationPayment.objects.select_related(
            "registration",
            "registration__tournament",
            "registration__team",
            "registration__registered_by",
            "registration__partner",
        ).filter(
            Q(registration__team__captain=profile)
            | Q(registration__registered_by=profile)
            | Q(registration__partner=profile)
        ),
        provider_order_id=order_id,
        registration_id=registration_id,
    )
    if payment.status == "paid":
        if payment.provider_payment_id == payment_id:
            messages.success(request, "Your registration payment is confirmed.")
        else:
            messages.error(request, "A different payment has already been confirmed for this registration.")
        return redirect("my_registrations")
    if payment.status == "refunded":
        messages.info(request, "This payment has already been refunded.")
        return redirect("my_registrations")
    try:
        verify_and_capture_payment(payment, payment_id, signature)
    except PaymentGatewayError as error:
        logger.warning("Tournament registration payment verification failed: %s", error)
        messages.error(request, str(error))
        return redirect("my_registrations")

    try:
        settlement = _settle_registration_payment(payment.id, payment_id)
    except PaymentGatewayError as error:
        logger.exception("Unable to refund an unavailable tournament registration payment.")
        messages.error(request, str(error))
        return redirect("my_registrations")
    except (RegistrationPayment.DoesNotExist, Tournament.DoesNotExist, TournamentRegistration.DoesNotExist):
        messages.error(request, "This registration is no longer available.")
        return redirect("my_registrations")

    if settlement == "refunded":
        messages.error(
            request,
            "The tournament registration could not accept this payment. Your payment has been refunded.",
        )
        return redirect("my_registrations")
    messages.success(request, "Payment successful. Your approved team is now registered for the tournament.")
    return redirect("my_registrations")


@csrf_exempt
def razorpay_webhook(request):
    if request.method != "POST":
        return HttpResponse(status=405)
    if not settings.RAZORPAY_WEBHOOK_SECRET:
        logger.error("Razorpay webhook secret is not configured.")
        return HttpResponse(status=503)

    signature = request.headers.get("X-Razorpay-Signature", "")
    expected_signature = hmac.new(
        settings.RAZORPAY_WEBHOOK_SECRET.encode("utf-8"),
        request.body,
        hashlib.sha256,
    ).hexdigest()
    if not signature or not hmac.compare_digest(expected_signature, signature):
        return HttpResponse(status=400)
    try:
        event = json.loads(request.body)
    except json.JSONDecodeError:
        return HttpResponse(status=400)
    if not isinstance(event, dict):
        return HttpResponse(status=400)
    if event.get("event") != "payment.captured":
        return HttpResponse(status=200)

    payload = event.get("payload")
    payment_payload = payload.get("payment") if isinstance(payload, dict) else None
    entity = payment_payload.get("entity") if isinstance(payment_payload, dict) else None
    if not isinstance(entity, dict):
        return HttpResponse(status=400)
    provider_order_id = entity.get("order_id")
    provider_payment_id = entity.get("id")
    if (
        entity.get("status") != "captured"
        or not isinstance(provider_order_id, str)
        or not isinstance(provider_payment_id, str)
    ):
        return HttpResponse(status=400)

    payment = RegistrationPayment.objects.select_related("registration").filter(
        provider_order_id=provider_order_id,
    ).first()
    if payment is None:
        logger.warning("Received a captured Razorpay payment for an unknown order.")
        return HttpResponse(status=200)
    expected_amount = int(payment.amount * 100)
    if (
        entity.get("amount") != expected_amount
        or entity.get("currency") != payment.currency
    ):
        logger.error("Razorpay webhook amount or currency did not match the stored order.")
        return HttpResponse(status=400)

    try:
        _settle_registration_payment(payment.id, provider_payment_id)
    except (PaymentGatewayError, RegistrationPayment.DoesNotExist, Tournament.DoesNotExist, TournamentRegistration.DoesNotExist):
        logger.exception("Unable to process a captured Razorpay registration payment.")
        return HttpResponse(status=503)
    return HttpResponse(status=200)


def my_registrations(request):
    profile = _current_profile(request) if request.session.get("user_id") else None
    if profile is None:
        return redirect("login")
    if profile.role not in {"player", "captain"}:
        messages.error(request, "Only players and team captains can view registrations.")
        return redirect("home")

    if request.method == "POST":
        action = request.POST.get("action")
        if action not in {"withdraw", "accept_partner", "decline_partner"}:
            messages.error(request, "That registration action is not available.")
            return redirect("my_registrations")
        try:
            with transaction.atomic():
                registration_id = _posted_id(request, "registration_id")
                if registration_id is None:
                    raise TournamentRegistration.DoesNotExist
                registration_filter = Q(
                    id=registration_id,
                    partner=profile,
                ) if action in {"accept_partner", "decline_partner"} else Q(
                    id=registration_id,
                ) & (
                    Q(team__captain=profile)
                    | Q(registered_by=profile)
                    | Q(partner=profile)
                )
                tournament_id = TournamentRegistration.objects.filter(
                    registration_filter
                ).values_list("tournament_id", flat=True).first()
                if tournament_id is None:
                    raise TournamentRegistration.DoesNotExist
                tournament = Tournament.objects.select_for_update().get(id=tournament_id)
                if tournament.status == "completed":
                    raise ValueError("Completed tournaments are read-only.")
                registration = TournamentRegistration.objects.select_for_update().get(
                    id=registration_id,
                    tournament=tournament,
                )
                if action in {"accept_partner", "decline_partner"}:
                    if (
                        registration.partner_id != profile.id
                        or registration.entry_type != "doubles"
                        or registration.partner_status != "pending"
                    ):
                        raise ValueError("This partner request is no longer available.")
                    registration.partner_status = (
                        "accepted" if action == "accept_partner" else "declined"
                    )
                    if action == "decline_partner":
                        registration.status = "rejected"
                    registration.save(
                        update_fields=["partner_status", "status"]
                        if action == "decline_partner"
                        else ["partner_status"]
                    )
                    Notification.objects.create(
                        recipient=registration.registered_by,
                        message=(
                            f"{profile.full_name} accepted your doubles invitation "
                            f"for {tournament.name}."
                            if action == "accept_partner"
                            else f"{profile.full_name} declined your doubles invitation "
                            f"for {tournament.name}."
                        ),
                        url="/my-registrations/",
                    )
                    if action == "accept_partner":
                        Notification.objects.create(
                            recipient=tournament.organizer,
                            message=(
                                f"{registration.team.name} accepted the doubles "
                                f"invitation and is ready for your review."
                            ),
                            url="/organizer/registrations/",
                        )
                    messages.success(
                        request,
                        "You accepted the doubles invitation. The organizer will now review the entry."
                        if action == "accept_partner"
                        else "You declined the doubles invitation.",
                    )
                    return redirect("my_registrations")
                if not (
                    registration.team.captain_id == profile.id
                    or registration.registered_by_id == profile.id
                    or registration.partner_id == profile.id
                ):
                    raise TournamentRegistration.DoesNotExist
                if registration.status not in {"pending", "approved"}:
                    raise ValueError("This registration can no longer be withdrawn.")
                if timezone.localdate() >= tournament.start_date:
                    raise ValueError("Registrations cannot be withdrawn once the tournament has started.")
                if registration.withdrawal_request_status == "requested":
                    raise ValueError("Your withdrawal request is already waiting for organizer review.")
                registration.withdrawal_request_status = "requested"
                registration.save(update_fields=["withdrawal_request_status"])
                Notification.objects.create(
                    recipient=tournament.organizer,
                    message=(
                        f"{registration.team.name}'s captain requested to withdraw "
                        f"from {tournament.name}."
                    ),
                    url="/organizer/registrations/",
                )
        except (Tournament.DoesNotExist, TournamentRegistration.DoesNotExist):
            raise Http404
        except ValueError as error:
            messages.error(request, str(error))
        else:
            messages.success(
                request,
                "Your withdrawal request was sent to the organizer. "
                "Your registration remains active until the organizer reviews it.",
            )
        return redirect("my_registrations")

    registrations = TournamentRegistration.objects.filter(
        Q(team__captain=profile)
        | Q(registered_by=profile)
        | Q(partner=profile)
    ).select_related(
        "tournament",
        "team",
        "team__captain",
        "partner",
        "registered_by",
    ).prefetch_related(
        "payment_attempts",
        Prefetch(
            "payment_attempts",
            queryset=RegistrationPayment.objects.order_by("-created_at"),
            to_attr="payment_history",
        ),
    ).order_by("-registered_at")
    return render(request, "my_registrations.html", {
        "layout_template": "base.html",
        "profile": profile,
        "registrations": registrations,
        "payment_mode": settings.REGISTRATION_PAYMENT_MODE,
    })


def organizer_registrations(request):
    profile = _current_profile(request) if request.session.get("user_id") else None
    if profile is None:
        return redirect("login")
    if profile.role != "organizer":
        messages.error(request, "Only tournament organizers can manage registrations.")
        return redirect("home")

    if request.method == "GET":
        Notification.objects.filter(
            recipient=profile,
            is_read=False,
            url="/organizer/registrations/",
        ).update(is_read=True)

    if request.method == "POST":
        action = request.POST.get("action")
        if action in {"approve_withdrawal", "decline_withdrawal"}:
            try:
                registration_id = _posted_id(request, "registration_id")
                if registration_id is None:
                    raise TournamentRegistration.DoesNotExist
                registration, tournament, paid_payments = _resolve_captain_withdrawal_request(
                    profile,
                    registration_id,
                    approve=action == "approve_withdrawal",
                )
            except TournamentRegistration.DoesNotExist:
                messages.error(request, "That withdrawal request is not available to you.")
            except PaymentGatewayError as error:
                logger.error("Unable to refund a captain withdrawal request: %s", error)
                messages.error(request, str(error))
            except ValueError as error:
                messages.error(request, str(error))
            else:
                if action == "decline_withdrawal":
                    messages.success(
                        request,
                        f"The withdrawal request for {registration.team.name} was declined.",
                    )
                elif paid_payments and any(
                    payment.provider_order_id.startswith("demo_order_")
                    for payment in paid_payments
                ):
                    messages.success(
                        request,
                        f"{registration.team.name} was withdrawn. Its demo payment was marked refunded; no money was transferred.",
                    )
                elif paid_payments:
                    messages.success(
                        request,
                        f"{registration.team.name} was withdrawn and the entry fee was refunded.",
                    )
                else:
                    messages.success(
                        request,
                        f"{registration.team.name} was withdrawn as requested.",
                    )
            return redirect("organizer_registrations")
        try:
            registration_id = _posted_id(request, "registration_id")
            if registration_id is None:
                raise TournamentRegistration.DoesNotExist
            _review_tournament_registration(profile, registration_id, action)
        except TournamentRegistration.DoesNotExist:
            messages.error(request, "That registration is not available to you.")
        except ValueError as error:
            messages.error(request, str(error))
        else:
            messages.success(
                request,
                (
                    "Registration approved. The captain can now pay the entry fee."
                    if action == "approve"
                    else "Registration rejected."
                ),
            )
        return redirect("organizer_registrations")

    registrations = TournamentRegistration.objects.filter(
        tournament__organizer=profile,
    ).select_related(
        "tournament", "team", "team__captain", "registered_by", "partner"
    ).prefetch_related(
        "team__memberships__player",
        Prefetch(
            "payment_attempts",
            queryset=RegistrationPayment.objects.order_by("-created_at"),
            to_attr="payment_history",
        ),
        Prefetch(
            "payment_attempts",
            queryset=RegistrationPayment.objects.filter(
                status="paid",
            ).order_by("-created_at"),
            to_attr="paid_payments",
        ),
    )
    return render(request, "organizer/registrations.html", {
        "layout_template": "organizer/base.html",
        "profile": profile,
        "active_nav": "registrations",
        "pending_registrations": registrations.filter(
            status="pending",
        ).exclude(partner_status="pending").exclude(
            withdrawal_request_status="requested",
        ).order_by("registered_at"),
        "withdrawal_requests": registrations.filter(
            withdrawal_request_status="requested",
            status__in=["pending", "approved"],
        ).order_by("registered_at"),
        "reviewed_registrations": registrations.exclude(
            status="pending",
        ).order_by("-registered_at"),
    })


def edit_tournament(request, tournament_id):
    profile = _current_profile(request) if request.session.get("user_id") else None
    if profile is None:
        return redirect("login")
    if profile.role != "organizer":
        messages.error(request, "Only tournament organizers can edit tournaments.")
        return redirect("home")

    tournament = get_object_or_404(
        Tournament,
        id=tournament_id,
        organizer=profile,
    )
    if tournament.status == "completed":
        messages.info(request, "Completed tournaments are read-only.")
        return redirect("tournament_detail", tournament_id=tournament.id)
    form = OrganizerTournamentForm(
        request.POST or None,
        organizer=profile,
        instance=tournament,
    )
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                tournament = Tournament.objects.select_for_update().get(
                    id=tournament.id,
                    organizer=profile,
                )
                active_registrations = TournamentRegistration.objects.filter(
                    tournament=tournament,
                ).filter(
                    Q(status="approved")
                    | Q(status="pending", payment_status="paid")
                )
                selected_sports = form.cleaned_data["sports"]
                if active_registrations.exclude(team__sport__in=selected_sports).exists():
                    form.add_error(
                        "sports",
                        "Sports cannot be removed while matching teams have pending or approved registrations.",
                    )
                else:
                    tournament = form.save(commit=False)
                    tournament.organizer = profile
                    tournament.save()
        except Tournament.DoesNotExist:
            messages.error(request, "This tournament is no longer available.")
        else:
            if not form.errors:
                messages.success(request, "Tournament details updated.")
                return redirect("tournament_detail", tournament_id=tournament.id)

    return render(request, "organizer/edit_tournament.html", {
        "layout_template": "organizer/base.html",
        "profile": profile,
        "active_nav": "tournaments",
        "tournament": tournament,
        "form": form,
    })


def _can_register(tournament):
    return tournament.effective_registration_status == "open"


def _validate_team_squad(team, tournament):
    sport_settings = (tournament.sport_settings or {}).get(team.sport, {})
    required_team_size = sport_settings.get("max_squad_size")
    if required_team_size is None:
        raise ValueError(
            f"The organizer must set a required team size for "
            f"{team.get_sport_display()} before teams can register."
        )
    approved_member_count = team.memberships.filter(status="approved").count()
    captain_is_approved = team.memberships.filter(
        player_id=team.captain_id,
        status="approved",
    ).exists()
    if not captain_is_approved:
        approved_member_count += 1
    if approved_member_count != required_team_size:
        raise ValueError(
            f"{team.name} has {approved_member_count} approved squad members; "
            f"the organizer requires exactly {required_team_size} for "
            f"{team.get_sport_display()}."
        )


def _tournament_sport_settings(tournament):
    sport_settings = tournament.sport_settings or {}
    return [
        {
            "sport_display": dict(UserProfile.SPORT_CHOICES).get(sport, sport),
            "max_squad_size": sport_settings.get(sport, {}).get("max_squad_size"),
            "rules": sport_settings.get(sport, {}).get("rules", ""),
        }
        for sport in tournament.sport_codes
    ]


def _group_count_options(team_count):
    options = []
    group_count = 1
    while group_count * 2 <= team_count:
        options.append(group_count)
        group_count *= 2
    return options


def _recommended_group_count(team_count):
    if team_count == 6:
        return 2
    group_count = 1
    while team_count >= group_count * 8:
        group_count *= 2
    return group_count


def _group_name(index):
    if index < 26:
        return f"Group {chr(ord('A') + index)}"
    return f"Group {index + 1}"


def _bracket_round_name(match_count):
    if match_count == 1:
        return "Final"
    if match_count == 2:
        return "Semi-final"
    if match_count == 4:
        return "Quarter-final"
    return f"Round of {match_count * 2}"


def tournament_detail(request, tournament_id):
    profile = _current_profile(request) if request.session.get("user_id") else None
    if request.method == "POST" and profile is None:
        return redirect("login")
    tournament = get_object_or_404(
        Tournament.objects.select_related("organizer", "venue").prefetch_related(
            "registrations__team__captain",
            "matches__home_team",
            "matches__away_team",
        ),
        id=tournament_id,
    )
    is_organizer = (
        profile is not None
        and profile.role == "organizer"
        and profile.id == tournament.organizer_id
    )
    if (
        is_organizer
        and request.method == "GET"
        and tournament.status != "completed"
        and tournament.format == "group_knockout"
    ):
        ended_semifinals = tournament.matches.filter(
            status="live",
            round_name__startswith="Semi-final",
            sport_state__football_clock__phase="full_time",
        ).select_related("tournament", "home_team", "away_team")
        for semifinal in ended_semifinals:
            _complete_finished_football_semifinal(semifinal, profile)
    can_decide_group_pairings = (
        is_organizer
        or (
            profile is not None
            and profile.role == "scoring_staff"
            and profile.scoring_staff_owner_id == tournament.organizer_id
            and MatchScorerAssignment.objects.filter(
                match__tournament=tournament,
                scorer=profile,
            ).exists()
        )
    )
    can_schedule_knockout_matches = is_organizer or can_decide_group_pairings
    semifinal_selection_configs = _group_knockout_semifinal_configs(tournament)
    if tournament.registration_status == "draft" and not is_organizer:
        raise Http404
    registered_team_count = tournament.registrations.filter(
        status="approved",
        payment_status="paid",
    ).count()
    approved_team_counts = dict(
        tournament.registrations.filter(
            status="approved",
            payment_status="paid",
        ).values_list("team__sport").annotate(team_count=Count("id"))
    )
    group_generation_configs = []
    for sport in tournament.sport_codes:
        team_count = approved_team_counts.get(sport, 0)
        available_group_counts = _group_count_options(team_count)
        group_generation_configs.append({
            "sport": sport,
            "sport_display": dict(UserProfile.SPORT_CHOICES).get(sport, sport),
            "team_count": team_count,
            "has_group_stage": team_count > 4,
            "default_group_count": _recommended_group_count(team_count),
            "group_count_options": [
                {"value": count, "label": f"{count} group" if count == 1 else f"{count} groups"}
                for count in available_group_counts
            ],
        })
    group_stage_ready = all(
        config["team_count"] >= 4
        for config in group_generation_configs
    )
    reserved_team_count = tournament.registrations.filter(
        Q(status="approved")
        | Q(status="pending", payment_status="paid")
    ).count()
    fixtures_ready = _all_sport_team_limits_filled(tournament)
    fixtures_exist = tournament.matches.exists()
    league_final_configs = []
    if tournament.format in {"league", "round_robin"}:
        for sport in tournament.sport_codes:
            final_match = tournament.matches.filter(
                sport=sport,
                round_name="Final",
            ).first()
            league_final_configs.append({
                "sport": sport,
                "sport_display": dict(UserProfile.SPORT_CHOICES).get(sport, sport),
                "teams": Team.objects.filter(
                    registrations__tournament=tournament,
                    registrations__status="approved",
                    registrations__payment_status="paid",
                    sport=sport,
                ).distinct().order_by("name"),
                "league_stage_complete": _league_stage_is_complete(tournament, sport),
                "final_match": final_match,
            })
    if request.method == "POST":
        action = request.POST.get("action")
        if (
            action in {
                "confirm_group_semifinals",
                "use_suggested_group_semifinals",
                "choose_group_final",
            }
            and not can_decide_group_pairings
        ):
            messages.error(
                request,
                "Only this tournament's organizer or assigned scoring staff can manage its knockout pairings.",
            )
            return redirect("tournament_detail", tournament_id=tournament.id)
        if (
            action == "schedule_knockout_fixture"
            and not is_organizer
            and not can_decide_group_pairings
        ):
            messages.error(
                request,
                "Only this tournament's organizer or assigned scoring staff can manage its knockout fixtures.",
            )
            return redirect("tournament_detail", tournament_id=tournament.id)
        if not is_organizer and action not in {
            "confirm_group_semifinals",
            "use_suggested_group_semifinals",
            "choose_group_final",
            "schedule_knockout_fixture",
        }:
            messages.error(
                request,
                "Only this tournament's organizer can manage it.",
            )
            return redirect("tournament_detail", tournament_id=tournament.id)
        if tournament.status == "completed":
            messages.error(request, "Completed tournaments are read-only.")
            return redirect("tournament_detail", tournament_id=tournament.id)

        if action in {
            "confirm_group_semifinals",
            "use_suggested_group_semifinals",
        }:
            sport = (request.POST.get("sport") or "").strip()
            config = next(
                (
                    item for item in semifinal_selection_configs
                    if item["sport"] == sport
                ),
                None,
            )
            if config is None:
                messages.error(request, "Semifinal selection is not available for that sport.")
                return redirect("tournament_detail", tournament_id=tournament.id)
            if not config["can_decide"]:
                messages.error(request, "Semifinal pairings cannot be changed after a knockout match has started.")
                return redirect("tournament_detail", tournament_id=tournament.id)

            selected_pairings = []
            if action == "use_suggested_group_semifinals":
                selected_pairings = [
                    (pairing["suggested_home"].id, pairing["suggested_away"].id)
                    for pairing in config["pairings"]
                ]
            else:
                for index in range(len(config["pairings"])):
                    home_team_id = _posted_id(
                        request,
                        f"pairing_{index}_home_team_id",
                    )
                    away_team_id = _posted_id(
                        request,
                        f"pairing_{index}_away_team_id",
                    )
                    if home_team_id is None or away_team_id is None:
                        selected_pairings = []
                        break
                    selected_pairings.append((home_team_id, away_team_id))

            selected_team_ids = [
                team_id
                for pairing in selected_pairings
                for team_id in pairing
            ]
            if (
                len(selected_pairings) != len(config["pairings"])
                or len(selected_team_ids) != len(set(selected_team_ids))
                or set(selected_team_ids) != config["qualifier_team_ids"]
            ):
                messages.error(
                    request,
                    "Use each team currently ranked in the top two of its group exactly once in the knockout pairings.",
                )
                return redirect("tournament_detail", tournament_id=tournament.id)

            with transaction.atomic():
                locked_tournament = Tournament.objects.select_for_update().get(
                    id=tournament.id
                )
                list(Match.objects.select_for_update().filter(
                    id__in=[
                        pairing["match"].id
                        for pairing in config["pairings"]
                    ],
                    tournament=locked_tournament,
                ).order_by("id"))
                locked_config = next(
                    (
                        item
                        for item in _group_knockout_semifinal_configs(
                            locked_tournament
                        )
                        if item["sport"] == sport
                    ),
                    None,
                )
                if (
                    action == "use_suggested_group_semifinals"
                    and locked_config is not None
                ):
                    selected_pairings = [
                        (
                            pairing["suggested_home"].id,
                            pairing["suggested_away"].id,
                        )
                        for pairing in locked_config["pairings"]
                    ]
                    selected_team_ids = [
                        team_id
                        for pairing in selected_pairings
                        for team_id in pairing
                    ]
                if (
                    locked_tournament.status == "completed"
                    or locked_config is None
                    or not locked_config["can_decide"]
                    or len(selected_pairings) != len(locked_config["pairings"])
                    or set(selected_team_ids)
                    != locked_config["qualifier_team_ids"]
                ):
                    messages.error(
                        request,
                        "The standings or knockout fixtures changed. Refresh the page and review the pairings.",
                    )
                    return redirect(
                        "tournament_detail",
                        tournament_id=tournament.id,
                    )

                locked_pairings = locked_config["pairings"]
                semifinal_matches = list(
                    Match.objects.select_for_update().filter(
                        id__in=[
                            pairing["match"].id
                            for pairing in locked_pairings
                        ],
                        tournament=locked_tournament,
                    ).order_by("id")
                )
                if len(semifinal_matches) != len(locked_pairings):
                    messages.error(
                        request,
                        "The knockout fixtures changed. Refresh the page and review the pairings.",
                    )
                    return redirect(
                        "tournament_detail",
                        tournament_id=tournament.id,
                    )
                if any(
                    match.status != "scheduled" or match.score_events.exists()
                    for match in semifinal_matches
                ):
                    messages.error(
                        request,
                        "Semifinal pairings cannot be changed after a knockout match has started.",
                    )
                    return redirect(
                        "tournament_detail",
                        tournament_id=tournament.id,
                    )
                teams_by_id = {
                    qualifier["team"].id: qualifier["team"]
                    for qualifier in locked_config["qualifiers"]
                }
                for match, (home_team_id, away_team_id) in zip(
                    semifinal_matches,
                    selected_pairings,
                ):
                    match.home_team = teams_by_id[home_team_id]
                    match.away_team = teams_by_id[away_team_id]
                    _save_fixture_participants(match)
            messages.success(
                request,
                (
                    "Recommended semifinal pairings accepted."
                    if action == "use_suggested_group_semifinals"
                    else "Semifinal pairings saved."
                ),
            )
            return redirect("tournament_detail", tournament_id=tournament.id)

        if action == "choose_group_final":
            sport = (request.POST.get("sport") or "").strip()
            home_team_id = _posted_id(request, "home_team_id")
            away_team_id = _posted_id(request, "away_team_id")
            config = next(
                (
                    item
                    for item in semifinal_selection_configs
                    if item["sport"] == sport
                ),
                None,
            )
            if config is None or not config["can_choose_final"]:
                messages.error(
                    request,
                    "The final can be customized after both semifinal winners are confirmed.",
                )
                return redirect("tournament_detail", tournament_id=tournament.id)
            if home_team_id is None or away_team_id is None or home_team_id == away_team_id:
                messages.error(request, "Choose each semifinal winner exactly once for the final.")
                return redirect("tournament_detail", tournament_id=tournament.id)
            if {home_team_id, away_team_id} != {
                pairing["match"].winner.id
                for pairing in config["pairings"]
                if pairing["match"].winner
            }:
                messages.error(request, "Choose each semifinal winner exactly once for the final.")
                return redirect("tournament_detail", tournament_id=tournament.id)

            with transaction.atomic():
                locked_tournament = Tournament.objects.select_for_update().get(
                    id=tournament.id
                )
                list(Match.objects.select_for_update().filter(
                    id__in=[
                        pairing["match"].id
                        for pairing in config["pairings"]
                    ],
                    tournament=locked_tournament,
                ).order_by("id"))
                locked_config = next(
                    (
                        item
                        for item in _group_knockout_semifinal_configs(
                            locked_tournament
                        )
                        if item["sport"] == sport
                    ),
                    None,
                )
                if (
                    locked_tournament.status == "completed"
                    or locked_config is None
                    or not locked_config["can_choose_final"]
                    or {home_team_id, away_team_id}
                    != {
                        pairing["match"].winner.id
                        for pairing in locked_config["pairings"]
                        if pairing["match"].winner
                    }
                ):
                    messages.error(
                        request,
                        "The semifinal results changed. Refresh the page and choose the confirmed winners.",
                    )
                    return redirect(
                        "tournament_detail",
                        tournament_id=tournament.id,
                    )

                final_match = Match.objects.select_for_update().filter(
                    id=locked_config["final_match"].id,
                    tournament=locked_tournament,
                    sport=sport,
                    round_name="Final",
                ).first()
                if (
                    final_match is None
                    or final_match.status != "scheduled"
                    or final_match.score_events.exists()
                ):
                    messages.error(
                        request,
                        "The final can no longer be changed after scoring has started.",
                    )
                    return redirect(
                        "tournament_detail",
                        tournament_id=tournament.id,
                    )

                winners_by_id = {
                    pairing["match"].winner.id: pairing["match"]
                    for pairing in locked_config["pairings"]
                    if pairing["match"].winner
                }
                previous_participants = (
                    final_match.home_team_id,
                    final_match.away_team_id,
                )
                final_match.home_team_id = home_team_id
                final_match.away_team_id = away_team_id
                final_match.home_source_match = winners_by_id[home_team_id]
                final_match.away_source_match = winners_by_id[away_team_id]
                final_match.save(update_fields=[
                    "home_team",
                    "away_team",
                    "home_source_match",
                    "away_source_match",
                ])
                if (
                    previous_participants
                    != (home_team_id, away_team_id)
                ):
                    _notify_fixture_participants(final_match)
            messages.success(request, "Final pairing saved using the semifinal winners.")
            return redirect("tournament_detail", tournament_id=tournament.id)

        if action == "schedule_knockout_fixture":
            match_id = _posted_id(request, "match_id")
            sport = (request.POST.get("sport") or "").strip()
            config = next(
                (
                    item
                    for item in semifinal_selection_configs
                    if item["sport"] == sport
                ),
                None,
            )
            match = tournament.matches.filter(id=match_id).first()
            knockout_match_ids = (
                {
                    pairing["match"].id
                    for pairing in config["pairings"]
                }
                | ({config["final_match"].id} if config["final_match"] else set())
                if config
                else set()
            )
            if match is None or match.id not in knockout_match_ids:
                messages.error(
                    request,
                    "Choose a semifinal or final fixture from this tournament.",
                )
                return redirect("tournament_detail", tournament_id=tournament.id)
            if match.status != "scheduled" or match.score_events.exists():
                messages.error(
                    request,
                    "A knockout fixture cannot be rescheduled after scoring has started.",
                )
                return redirect("tournament_detail", tournament_id=tournament.id)

            staff_assignment_requested = (
                is_organizer and "staff_id" in request.POST
            )
            assigned_staff = None
            if staff_assignment_requested:
                staff_value = request.POST.get("staff_id")
                staff_id = _posted_id(request, "staff_id")
                if staff_value and staff_id is None:
                    messages.error(request, "Select an active scoring account.")
                    return redirect("tournament_detail", tournament_id=tournament.id)
                if staff_id is not None:
                    assigned_staff = UserProfile.objects.filter(
                        id=staff_id,
                        role="scoring_staff",
                        is_active=True,
                        scoring_staff_owner_id=tournament.organizer_id,
                    ).first()
                    if assigned_staff is None:
                        messages.error(request, "Select an active scoring account.")
                        return redirect("tournament_detail", tournament_id=tournament.id)

            schedule_form = MatchScheduleForm(
                request.POST,
                instance=match,
                tournament=tournament,
            )
            if not schedule_form.is_valid():
                errors = "; ".join(
                    error
                    for field_errors in schedule_form.errors.values()
                    for error in field_errors
                )
                messages.error(
                    request,
                    f"Knockout match was not scheduled. {errors}",
                )
                return redirect("tournament_detail", tournament_id=tournament.id)

            with transaction.atomic():
                locked_match = Match.objects.select_for_update().select_related(
                    "home_team",
                    "away_team",
                ).filter(
                    id=match.id,
                    tournament=tournament,
                ).first()
                if (
                    locked_match is None
                    or locked_match.status != "scheduled"
                    or locked_match.score_events.exists()
                ):
                    messages.error(
                        request,
                        "A knockout fixture cannot be rescheduled after scoring has started.",
                    )
                    return redirect("tournament_detail", tournament_id=tournament.id)
                locked_schedule_form = MatchScheduleForm(
                    request.POST,
                    instance=locked_match,
                    tournament=tournament,
                )
                if not locked_schedule_form.is_valid():
                    errors = "; ".join(
                        error
                        for field_errors in locked_schedule_form.errors.values()
                        for error in field_errors
                    )
                    messages.error(
                        request,
                        f"Knockout match was not scheduled. {errors}",
                    )
                    return redirect("tournament_detail", tournament_id=tournament.id)

                locked_schedule_form.save()
                if staff_assignment_requested:
                    if assigned_staff is None:
                        MatchScorerAssignment.objects.filter(
                            match=locked_match
                        ).delete()
                    else:
                        MatchScorerAssignment.objects.update_or_create(
                            match=locked_match,
                            defaults={
                                "scorer": assigned_staff,
                                "assigned_by": profile,
                            },
                        )
            if locked_match.home_team and locked_match.away_team:
                messages.success(
                    request,
                    (
                        f"Knockout match scheduled. {locked_match.round_name}: "
                        f"{locked_match.home_team.name} vs {locked_match.away_team.name}."
                    ),
                )
            elif locked_match.round_name == "Final":
                messages.success(
                    request,
                    "Knockout match scheduled. Final teams will be the semifinal winners.",
                )
            else:
                messages.success(request, "Knockout match scheduled.")
            return redirect("tournament_detail", tournament_id=tournament.id)

        if action == "create_league_final":
            sport = (request.POST.get("sport") or "").strip()
            home_team_id = _posted_id(request, "home_team_id")
            away_team_id = _posted_id(request, "away_team_id")
            if tournament.format not in {"league", "round_robin"} or sport not in tournament.sport_codes:
                messages.error(request, "Select a valid sport for this league final.")
            elif home_team_id is None or away_team_id is None or home_team_id == away_team_id:
                messages.error(request, "Select two different teams for the final.")
            elif not _league_stage_is_complete(tournament, sport):
                messages.error(request, "Complete all league matches for this sport before scheduling its final.")
            else:
                with transaction.atomic():
                    Tournament.objects.select_for_update().get(id=tournament.id)
                    if tournament.matches.filter(sport=sport, round_name="Final").exists():
                        messages.error(request, "A final has already been scheduled for this sport.")
                    else:
                        eligible_team_ids = set(
                            TournamentRegistration.objects.filter(
                                tournament=tournament,
                                status="approved",
                                payment_status="paid",
                                team__sport=sport,
                            ).values_list("team_id", flat=True)
                        )
                        if (
                            home_team_id not in eligible_team_ids
                            or away_team_id not in eligible_team_ids
                        ):
                            messages.error(
                                request,
                                "Choose two approved, paid teams from this sport.",
                            )
                        else:
                            home_team = Team.objects.get(id=home_team_id)
                            away_team = Team.objects.get(id=away_team_id)
                            _create_bracket_match(
                                tournament,
                                home_team,
                                away_team,
                                "Final",
                                0,
                            )
                            messages.success(
                                request,
                                f"Final scheduled: {home_team.name} vs {away_team.name}.",
                            )
            return redirect("tournament_detail", tournament_id=tournament.id)

        if action == "create_scoring_staff":
            full_name = (request.POST.get("staff_name") or "").strip()
            username = (request.POST.get("staff_username") or "").strip()
            email = (request.POST.get("staff_email") or "").strip().lower()
            password = request.POST.get("staff_password") or ""
            if not full_name or not username or not email or not password:
                messages.error(request, "Enter a name, username, email, and password for the scoring account.")
            elif len(username) > 100:
                messages.error(request, "Username must be 100 characters or fewer.")
            elif (
                UserProfile.objects.filter(username__iexact=username).exists()
                or get_user_model().objects.filter(username__iexact=username).exists()
            ):
                messages.error(request, "That username is already in use.")
            elif UserProfile.objects.filter(email__iexact=email).exists():
                messages.error(request, "An account with that email already exists.")
            elif get_user_model().objects.filter(email__iexact=email).exists():
                messages.error(request, "An account with that email already exists.")
            else:
                user_model = get_user_model()
                with transaction.atomic():
                    user = user_model.objects.create_user(
                        username=username,
                        email=email,
                        password=password,
                    )
                    staff = UserProfile.objects.create(
                        user=user,
                        username=username,
                        full_name=full_name,
                        email=email,
                        role="scoring_staff",
                        password=make_password(password),
                        is_active=True,
                        scoring_staff_owner=profile,
                    )
                credentials = request.session.get("generated_scoring_credentials", {})
                credentials[str(staff.id)] = {
                    "staff_id": staff.id,
                    "name": staff.full_name,
                    "username": staff.username,
                    "email": staff.email,
                    "password": password,
                }
                request.session["generated_scoring_credentials"] = credentials
                messages.success(
                    request,
                    "Scoring account created. Assign it to a match to view its credentials once.",
                )
            return redirect("tournament_detail", tournament_id=tournament.id)

        if action == "assign_scoring_staff":
            match_id = _posted_id(request, "match_id")
            staff_id = _posted_id(request, "staff_id")
            match = tournament.matches.filter(id=match_id).first()
            knockout_match_ids = {
                pairing["match"].id
                for config in semifinal_selection_configs
                for pairing in config["pairings"]
            }
            knockout_match_ids.update(
                config["final_match"].id
                for config in semifinal_selection_configs
                if config["final_match"] is not None
            )
            staff = UserProfile.objects.filter(
                id=staff_id,
                role="scoring_staff",
                is_active=True,
                scoring_staff_owner=profile,
            ).first()
            if match is None:
                messages.error(request, "That fixture is not available.")
            elif not _is_match_today(match) and not (
                is_organizer and match.id in knockout_match_ids
            ):
                messages.error(request, "Scoring staff can only be assigned to matches scheduled for today.")
            elif staff_id is None and request.POST.get("knockout_staff_assignment") == "1":
                MatchScorerAssignment.objects.filter(match=match).delete()
                messages.success(request, "Scoring assignment removed.")
            elif staff is None:
                messages.error(request, "Select an active scoring account.")
            else:
                MatchScorerAssignment.objects.update_or_create(
                    match=match,
                    defaults={"scorer": staff, "assigned_by": profile},
                )
                messages.success(request, f"{staff.full_name} can now score this fixture.")
            return redirect("tournament_detail", tournament_id=tournament.id)

        if action == "remove_scoring_staff":
            match_id = _posted_id(request, "match_id")
            match = tournament.matches.filter(id=match_id).first()
            if match is None:
                messages.error(request, "That fixture is not available.")
            elif not _is_match_today(match):
                messages.error(request, "Scoring staff assignments can only be changed on match day.")
            else:
                MatchScorerAssignment.objects.filter(match=match).delete()
                messages.success(request, "Scoring assignment removed.")
            return redirect("tournament_detail", tournament_id=tournament.id)

        if action in {"approve_registration", "reject_registration"}:
            try:
                registration_id = _posted_id(request, "registration_id")
                if registration_id is None:
                    raise TournamentRegistration.DoesNotExist
                _review_tournament_registration(
                    profile,
                    registration_id,
                    "approve" if action == "approve_registration" else "reject",
                )
            except TournamentRegistration.DoesNotExist:
                messages.error(request, "That registration is not available.")
            except ValueError as error:
                messages.error(request, str(error))
            else:
                messages.success(
                    request,
                    "Registration approved." if action == "approve_registration" else "Registration rejected.",
                )
            return redirect("tournament_detail", tournament_id=tournament.id)

        if action == "generate_fixtures":
            if not fixtures_ready:
                messages.error(
                    request,
                    "Fill every sport's team limit before generating fixtures.",
                )
            elif tournament.status not in {"registration", "in_progress"}:
                messages.error(request, "Fixtures cannot be generated for this tournament status.")
            elif tournament.format == "group_knockout" and not group_stage_ready:
                messages.error(
                    request,
                    "Group + Knockout requires at least 4 approved, paid teams in each sport.",
                )
            elif fixtures_exist:
                messages.error(request, "Fixtures already exist. Add or edit matches individually.")
            else:
                group_counts = {}
                if tournament.format == "group_knockout":
                    valid_group_selection = True
                    for config in group_generation_configs:
                        if config["team_count"] == 4:
                            continue
                        try:
                            selected_count = int(
                                request.POST.get(
                                    f"group_count_{config['sport']}",
                                    str(config["default_group_count"]),
                                )
                            )
                        except (TypeError, ValueError):
                            selected_count = None
                        valid_counts = {
                            option["value"] for option in config["group_count_options"]
                        }
                        if selected_count not in valid_counts:
                            messages.error(
                                request,
                                f"Select a valid group count for {config['sport_display']}.",
                            )
                            valid_group_selection = False
                            break
                        group_counts[config["sport"]] = selected_count
                    if not valid_group_selection:
                        return redirect("tournament_detail", tournament_id=tournament.id)
                try:
                    with transaction.atomic():
                        created_count = _generate_fixtures(
                            tournament,
                            group_counts=group_counts,
                        )
                except ValueError as error:
                    messages.error(request, str(error))
                    return redirect("tournament_detail", tournament_id=tournament.id)
                if created_count:
                    tournament.status = "in_progress"
                    tournament.save(update_fields=["status"])
                    messages.success(request, f"Generated {created_count} first-round fixture(s).")
                else:
                    messages.error(request, "Approve at least two teams before generating fixtures.")
            return redirect("tournament_detail", tournament_id=tournament.id)

        if action == "remove_all_fixtures":
            match_count = tournament.matches.count()
            if not match_count:
                messages.info(request, "There are no fixtures to remove.")
            else:
                with transaction.atomic():
                    tournament.matches.all().delete()
                    tournament.registrations.update(group_name="")
                    if tournament.status in {"in_progress", "completed"}:
                        tournament.status = "registration"
                        tournament.save(update_fields=["status"])
                    refresh_player_statistics()
                messages.success(request, f"Removed all {match_count} fixture(s).")
            return redirect("tournament_detail", tournament_id=tournament.id)

        if action == "reschedule_fixture":
            match_id = _posted_id(request, "match_id")
            match = tournament.matches.filter(id=match_id).first()
            if match is None:
                messages.error(request, "That fixture is not available in this tournament.")
            else:
                schedule_form = MatchScheduleForm(
                    request.POST,
                    instance=match,
                    tournament=tournament,
                )
                if schedule_form.is_valid():
                    schedule_form.save()
                    messages.success(request, "Match date and time updated.")
                else:
                    errors = "; ".join(
                        error
                        for field_errors in schedule_form.errors.values()
                        for error in field_errors
                    )
                    messages.error(request, f"Match date was not updated. {errors}")
            return redirect("tournament_detail", tournament_id=tournament.id)

        if action == "delete_fixture":
            match_id = _posted_id(request, "match_id")
            match = tournament.matches.filter(id=match_id).first()
            if match is None:
                messages.error(request, "That fixture is not available in this tournament.")
            else:
                match_label = str(match)
                with transaction.atomic():
                    match.delete()
                    refresh_player_statistics()
                messages.success(request, f"Deleted fixture: {match_label}.")
            return redirect("tournament_detail", tournament_id=tournament.id)

        if action == "add_fixture":
            if not fixtures_ready:
                messages.error(
                    request,
                    "Fill every sport's team limit before scheduling matches.",
                )
                return redirect("tournament_detail", tournament_id=tournament.id)
            match_form = MatchForm(request.POST, tournament=tournament)
            if match_form.is_valid():
                match = match_form.save(commit=False)
                match.tournament = tournament
                match.sport = match.home_team.sport
                match.save()
                if tournament.status == "registration":
                    tournament.status = "in_progress"
                    tournament.save(update_fields=["status"])
                for team in (match.home_team, match.away_team):
                    Notification.objects.create(
                        recipient=team.captain,
                        message=f"{match.home_team.name} vs {match.away_team.name} is scheduled for {match.scheduled_at:%b %d, %Y %H:%M}.",
                        url=f"/matches/{match.id}/",
                    )
                messages.success(request, "Fixture scheduled.")
                return redirect("tournament_detail", tournament_id=tournament.id)
            messages.error(request, "Please correct the fixture details.")
        elif action == "update_tournament_status":
            status = request.POST.get("status")
            if status not in dict(Tournament.STATUS_CHOICES):
                messages.error(request, "Select a valid tournament status.")
            elif status in {"in_progress", "completed"} and not tournament.matches.exists():
                messages.error(request, "Create tournament fixtures before changing this status.")
            else:
                tournament.status = status
                tournament.save(update_fields=["status"])
                messages.success(request, "Tournament status updated.")
            return redirect("tournament_detail", tournament_id=tournament.id)

    else:
        match_form = MatchForm(tournament=tournament)

    standings_by_sport = []
    for sport in tournament.sport_codes:
        rows = _tournament_standings(tournament, sport=sport)
        sport_group_config = next(
            config for config in group_generation_configs
            if config["sport"] == sport
        )
        sport_table = {
            "sport": sport,
            "sport_display": dict(UserProfile.SPORT_CHOICES).get(sport, sport),
            "rows": rows,
            "has_provisional_results": any(row["provisional"] for row in rows),
            "has_group_stage": (
                tournament.format == "group_knockout"
                and sport_group_config["has_group_stage"]
            ),
        }
        if sport_table["has_group_stage"]:
            group_names = sorted({
                row["group"] for row in rows if row["group"]
            })
            if not group_names:
                configured_count = next(
                    config["default_group_count"]
                    for config in group_generation_configs
                    if config["sport"] == sport
                )
                group_names = [
                    _group_name(index)
                    for index in range(configured_count)
                ]
            sport_table["groups"] = [
                {
                    "name": group_name,
                    "rows": [
                        row for row in rows if row["group"] == group_name
                    ],
                    "has_provisional_results": any(
                        row["provisional"]
                        for row in rows
                        if row["group"] == group_name
                    ),
                }
                for group_name in group_names
            ]
        standings_by_sport.append(sport_table)
    standings = _tournament_standings(tournament)
    captain_teams = Team.objects.filter(
        captain=profile,
        sport__in=tournament.sport_codes,
    ).annotate(
        approved_member_count=Count(
            "memberships",
            filter=Q(memberships__status="approved"),
        )
    ).distinct()
    captain_team_entries = []
    if profile is not None and profile.role == "captain":
        captain_registrations = {
            registration.team_id: registration
            for registration in tournament.registrations.filter(
                team__in=captain_teams
            )
        }
        captain_team_entries = [
            {
                "team": team,
                "registration": captain_registrations.get(team.id),
            }
            for team in captain_teams
        ]
    captain_has_approved_registration = (
        profile is not None
        and profile.role == "captain"
        and tournament.registrations.filter(
            team__captain=profile,
            status="approved",
        ).exists()
    )
    individual_sports = [
        dict(UserProfile.SPORT_CHOICES).get(sport, sport)
        for sport in tournament.sport_codes
        if sport in {"tennis", "pickleball", "badminton", "table_tennis"}
    ]
    direct_entry_approved = (
        profile is not None
        and tournament.registrations.filter(
            Q(registered_by=profile)
            | Q(partner=profile),
            entry_type__in=["singles", "doubles"],
            status="approved",
        ).exists()
    )
    direct_entry_available = (
        _can_register(tournament)
        and any(
            _sport_reserved_team_count(tournament, sport)
            < tournament.team_limit_for_sport(sport)
            for sport in tournament.sport_codes
            if sport in {"tennis", "pickleball", "badminton", "table_tennis"}
        )
    )
    registrations = tournament.registrations.annotate(
        team_member_count=Count(
            "team__memberships",
            filter=Q(team__memberships__status="approved"),
        )
    )
    matches = tournament.matches.select_related(
        "home_team", "away_team", "venue", "home_source_match", "away_source_match"
    ).prefetch_related("scorer_assignment__scorer")
    for match in matches:
        match.scheduled_at_local_input = timezone.localtime(
            match.scheduled_at
        ).strftime("%Y-%m-%dT%H:%M")
    today = timezone.localdate()
    today_start = timezone.make_aware(datetime.combine(today, time.min))
    tomorrow_start = timezone.make_aware(
        datetime.combine(today + timedelta(days=1), time.min)
    )
    staff_allocation_matches = matches.filter(
        scheduled_at__gte=today_start,
        scheduled_at__lt=tomorrow_start,
    )
    tournament_is_completed = tournament.status == "completed"
    archive_data = (
        _tournament_archive_data(tournament, matches)
        if tournament_is_completed
        else {
            "tournament_champions": [],
            "completed_player_stats": [],
            "has_cricket_stats": "cricket" in tournament.sport_codes,
        }
    )

    return render(request, "tournament_detail.html", {
        "layout_template": "organizer/base.html" if is_organizer else "base.html",
        "active_nav": "tournaments",
        "profile": profile,
        "tournament": tournament,
        "tournament_is_completed": tournament_is_completed,
        **archive_data,
        "is_organizer": is_organizer,
        "can_register": (
            _can_register(tournament)
            and not tournament.all_sport_team_limits_filled
        ),
        "captain_has_approved_registration": captain_has_approved_registration,
        "direct_entry_approved": direct_entry_approved,
        "direct_entry_available": direct_entry_available,
        "individual_sports": individual_sports,
        "registered_team_count": registered_team_count,
        "reserved_team_count": reserved_team_count,
        "fixtures_ready": fixtures_ready,
        "fixtures_exist": fixtures_exist,
        "league_final_configs": league_final_configs,
        "group_generation_configs": group_generation_configs,
        "semifinal_selection_configs": semifinal_selection_configs,
        "can_decide_group_pairings": can_decide_group_pairings,
        "can_schedule_knockout_matches": can_schedule_knockout_matches,
        "group_stage_ready": group_stage_ready,
        "has_group_stage": (
            tournament.format == "group_knockout"
            and any(config["has_group_stage"] for config in group_generation_configs)
        ),
        "can_generate_fixtures": (
            fixtures_ready
            and not fixtures_exist
            and (tournament.format != "group_knockout" or group_stage_ready)
        ),
        "registrations": registrations.select_related("team", "team__captain"),
        "pending_registrations": registrations.filter(
            status="pending"
        ).select_related("team", "team__captain"),
        "approved_registrations": registrations.filter(
            status="approved",
            payment_status="paid",
        ).select_related("team", "team__captain"),
        "organizer_approved_registrations": registrations.filter(
            status="approved",
        ).select_related("team", "team__captain"),
        "matches": matches,
        "staff_allocation_matches": staff_allocation_matches,
        "scoring_staff": UserProfile.objects.filter(
            role="scoring_staff",
            is_active=True,
            scoring_staff_owner_id=tournament.organizer_id,
        ).order_by("full_name"),
        "captain_team_entries": captain_team_entries,
        "standings": standings,
        "standings_by_sport": standings_by_sport,
        "sport_settings_by_sport": _tournament_sport_settings(tournament),
        "captain_teams": captain_teams,
        "match_form": match_form if request.method == "POST" else MatchForm(tournament=tournament),
    })


def _fixture_datetime(tournament, fixture_index):
    scheduled_date = tournament.start_date + timedelta(days=fixture_index // 2)
    if scheduled_date > tournament.end_date:
        scheduled_date = tournament.end_date
    scheduled_time = time(hour=10 if fixture_index % 2 == 0 else 14)
    return timezone.make_aware(datetime.combine(scheduled_date, scheduled_time))


def _create_fixture(tournament, sport, fixture_index, round_name, **teams_and_sources):
    return Match.objects.create(
        tournament=tournament,
        sport=sport,
        scheduled_at=_fixture_datetime(tournament, fixture_index),
        venue=tournament.venue if tournament.venue and tournament.venue.sport == sport else None,
        round_name=round_name,
        **teams_and_sources,
    )


def _generate_knockout_fixtures(tournament, sport, teams, fixture_index):
    if len(teams) < 2:
        return 0

    bracket_size = 1 << (len(teams) - 1).bit_length()
    byes = teams[:bracket_size - len(teams)]
    first_round_teams = teams[len(byes):]
    round_matches = []
    if len(teams) == 2:
        first_round_name = "Final"
    elif len(teams) == bracket_size and len(first_round_teams) // 2 == 4:
        first_round_name = "Quarter-final"
    elif len(teams) == bracket_size and len(first_round_teams) // 2 == 2:
        first_round_name = "Semi-final"
    else:
        first_round_name = "Round 1"
    for home_team, away_team in zip(first_round_teams[::2], first_round_teams[1::2]):
        round_matches.append(_create_fixture(
            tournament,
            sport,
            fixture_index,
            first_round_name,
            home_team=home_team,
            away_team=away_team,
        ))
        fixture_index += 1

    entries = [*byes, *round_matches]
    created_count = len(round_matches)
    round_number = 1
    while len(entries) > 1:
        next_round = []
        pair_count = len(entries) // 2
        is_final = pair_count == 1
        is_semifinal = pair_count == 2 and len(entries) == 4
        round_name = (
            "Final" if is_final else
            "Semi-final" if is_semifinal else
            f"Round {round_number + 1}"
        )
        for home_entry, away_entry in zip(entries[::2], entries[1::2]):
            teams_and_sources = {}
            for side, entry in (("home", home_entry), ("away", away_entry)):
                if isinstance(entry, Match):
                    teams_and_sources[f"{side}_source_match"] = entry
                    teams_and_sources[f"{side}_team"] = None
                else:
                    teams_and_sources[f"{side}_team"] = entry
            next_round.append(_create_fixture(
                tournament,
                sport,
                fixture_index,
                round_name,
                **teams_and_sources,
            ))
            fixture_index += 1
        created_count += len(next_round)
        entries = next_round
        round_number += 1
    return created_count


def _generate_group_knockout_bracket(tournament, sport, group_count, fixture_index):
    entries = [
        _create_fixture(
            tournament,
            sport,
            fixture_index + index,
            _bracket_round_name(group_count),
            home_team=None,
            away_team=None,
        )
        for index in range(group_count)
    ]
    created_count = len(entries)
    fixture_index += len(entries)
    while len(entries) > 1:
        next_round = []
        round_name = _bracket_round_name(len(entries) // 2)
        for home_source, away_source in zip(entries[::2], entries[1::2]):
            next_round.append(_create_fixture(
                tournament,
                sport,
                fixture_index,
                round_name,
                home_team=None,
                away_team=None,
                home_source_match=home_source,
                away_source_match=away_source,
            ))
            fixture_index += 1
        created_count += len(next_round)
        entries = next_round
    return created_count


def _generate_fixtures(tournament, group_counts=None):
    group_counts = group_counts or {}
    registrations = list(
        TournamentRegistration.objects.filter(
            tournament=tournament,
            status="approved",
            payment_status="paid",
        ).select_related("team").order_by("id")
    )
    made = 0
    registrations_by_sport = {sport: [] for sport in tournament.sport_codes}
    for registration in registrations:
        if registration.team.sport in registrations_by_sport:
            registrations_by_sport[registration.team.sport].append(registration)

    for sport, sport_registrations in registrations_by_sport.items():
        teams = [registration.team for registration in sport_registrations]
        if len(teams) < 2:
            continue

        if tournament.format == "knockout":
            made += _generate_knockout_fixtures(tournament, sport, teams, made)
            continue
        elif tournament.format == "group_knockout":
            if len(teams) < 4:
                raise ValueError("Group + Knockout requires at least 4 approved teams per sport.")
            if len(teams) == 4:
                for registration in sport_registrations:
                    if registration.group_name:
                        registration.group_name = ""
                        registration.save(update_fields=["group_name"])
                made += _generate_knockout_fixtures(
                    tournament,
                    sport,
                    teams,
                    made,
                )
                continue
            group_count = group_counts.get(sport, _recommended_group_count(len(teams)))
            if group_count not in _group_count_options(len(teams)):
                raise ValueError(f"{group_count} groups cannot be formed from {len(teams)} teams.")
            groups = {
                _group_name(index): []
                for index in range(group_count)
            }
            randomized_registrations = list(sport_registrations)
            random.shuffle(randomized_registrations)
            for index, registration in enumerate(randomized_registrations):
                group_name = _group_name(index % group_count)
                registration.group_name = group_name
                registration.save(update_fields=["group_name"])
                groups[group_name].append(registration.team)
            pairings = [
                (home, away, group_name)
                for group_name, group_teams in groups.items()
                for home, away in itertools.combinations(group_teams, 2)
            ]
        else:
            pairings = [
                (home, away, "League")
                for home, away in itertools.combinations(teams, 2)
            ]

        for home_team, away_team, round_name in pairings:
            _create_fixture(
                tournament,
                sport,
                made,
                round_name,
                home_team=home_team,
                away_team=away_team,
            )
            made += 1
        if tournament.format == "group_knockout":
            made += _generate_group_knockout_bracket(
                tournament,
                sport,
                group_count,
                made,
            )
    return made


def _tournament_standings(tournament, sport=None):
    team_filter = {
        "registrations__tournament": tournament,
        "registrations__status": "approved",
        "registrations__payment_status": "paid",
    }
    registration_filter = {
        "tournament": tournament,
        "status": "approved",
        "payment_status": "paid",
    }
    if sport:
        team_filter["sport"] = sport
        registration_filter["team__sport"] = sport
    teams = list(Team.objects.filter(**team_filter).distinct())
    rows = {
        team.id: {
            "team": team,
            "played": 0,
            "won": 0,
            "drawn": 0,
            "lost": 0,
            "scored": 0,
            "conceded": 0,
            "points": 0,
            "provisional": False,
            "group": "",
        }
        for team in teams
    }
    groups = dict(
        TournamentRegistration.objects.filter(**registration_filter).values_list(
            "team_id", "group_name"
        )
    )
    for team_id, group_name in groups.items():
        if team_id in rows:
            rows[team_id]["group"] = group_name
    match_filter = (
        Q(status="completed")
        | Q(
            sport="football",
            sport_state__football_clock__phase="full_time",
        )
    )
    if sport:
        match_filter &= Q(home_team__sport=sport)
    matches = tournament.matches.filter(match_filter).select_related(
        "home_team",
        "away_team",
    )
    if tournament.format == "group_knockout":
        matches = matches.filter(round_name__startswith="Group ")
    elif tournament.format in {"league", "round_robin"}:
        matches = matches.exclude(round_name="Final")
    for match in matches:
        home = rows.get(match.home_team_id)
        away = rows.get(match.away_team_id)
        if home is None or away is None:
            continue
        home["played"] += 1
        away["played"] += 1
        if match.status != "completed":
            home["provisional"] = True
            away["provisional"] = True
        home["scored"] += match.home_score
        home["conceded"] += match.away_score
        away["scored"] += match.away_score
        away["conceded"] += match.home_score
        if match.home_score > match.away_score:
            home["won"] += 1
            home["points"] += 3
            away["lost"] += 1
        elif match.home_score < match.away_score:
            away["won"] += 1
            away["points"] += 3
            home["lost"] += 1
        else:
            home["drawn"] += 1
            away["drawn"] += 1
            home["points"] += 1
            away["points"] += 1
    return sorted(
        rows.values(),
        key=lambda row: (row["points"], row["scored"] - row["conceded"], row["scored"]),
        reverse=True,
    )


def _group_knockout_semifinal_configs(tournament):
    if tournament.format != "group_knockout":
        return []

    configs = []
    for sport in tournament.sport_codes:
        sport_matches = tournament.matches.filter(
            Q(sport=sport) | Q(home_team__sport=sport) | Q(away_team__sport=sport)
        ).distinct()
        group_matches = sport_matches.filter(round_name__startswith="Group ")
        standings = _tournament_standings(tournament, sport=sport)
        group_names = sorted({
            row["group"] for row in standings if row["group"]
        })
        if len(group_names) != 2:
            continue

        rows_by_group = {
            group_name: [
                row for row in standings if row["group"] == group_name
            ]
            for group_name in group_names
        }
        if any(len(group_rows) < 2 for group_rows in rows_by_group.values()):
            continue

        first_round_name = _bracket_round_name(len(group_names))
        matches = list(
            sport_matches.filter(round_name=first_round_name)
            .select_related("home_team", "away_team", "scorer_assignment__scorer")
            .order_by("id")
        )
        if len(matches) != len(group_names):
            continue
        final_match = (
            sport_matches.filter(round_name="Final")
            .select_related("home_team", "away_team", "scorer_assignment__scorer")
            .order_by("scheduled_at", "id")
            .first()
        )
        for fixture in matches + ([final_match] if final_match else []):
            fixture.scheduled_at_local_input = timezone.localtime(
                fixture.scheduled_at
            ).strftime("%Y-%m-%dT%H:%M")

        qualifiers = [
            {
                "team": row["team"],
                "group_name": group_name,
                "rank": rank,
                "points": row["points"],
            }
            for group_name in group_names
            for rank, row in enumerate(rows_by_group[group_name][:2], start=1)
        ]
        qualifier_team_ids = {
            qualifier["team"].id for qualifier in qualifiers
        }
        qualifiers_by_group = {
            group_name: rows_by_group[group_name][:2]
            for group_name in group_names
        }
        suggested_team_pairs = []
        for index in range(0, len(group_names), 2):
            first_group = qualifiers_by_group[group_names[index]]
            second_group = qualifiers_by_group[group_names[index + 1]]
            suggested_team_pairs.extend([
                (first_group[0]["team"], second_group[1]["team"]),
                (second_group[0]["team"], first_group[1]["team"]),
            ])

        pairings = []
        for match, (suggested_home, suggested_away) in zip(
            matches,
            suggested_team_pairs,
        ):
            pairings.append({
                "match": match,
                "suggested_home": suggested_home,
                "suggested_away": suggested_away,
                "selected_home_id": (
                    match.home_team_id
                    if match.home_team_id in qualifier_team_ids
                    else suggested_home.id
                ),
                "selected_away_id": (
                    match.away_team_id
                    if match.away_team_id in qualifier_team_ids
                    else suggested_away.id
                ),
            })

        assigned_team_ids = [
            team_id
            for pairing in pairings
            for team_id in (
                pairing["match"].home_team_id,
                pairing["match"].away_team_id,
            )
            if team_id
        ]
        pairings_stale = any(
            team_id not in qualifier_team_ids
            for team_id in assigned_team_ids
        )
        pairings_confirmed = (
            len(assigned_team_ids) == len(qualifier_team_ids)
            and len(set(assigned_team_ids)) == len(assigned_team_ids)
            and set(assigned_team_ids) == qualifier_team_ids
        )
        group_stage_complete = (
            group_matches.exists()
            and not group_matches.exclude(status="completed").exists()
        )
        can_decide = (
            all(
                match.status == "scheduled"
                and not match.score_events.exists()
                for match in matches
            )
        )
        pairing_labels = {
            pairing["match"].id: f"{first_round_name} {index}"
            for index, pairing in enumerate(pairings, start=1)
        }
        can_choose_final = (
            final_match is not None
            and all(
                match.round_name == "Semi-final"
                and match.status == "completed"
                and match.winner is not None
                for match in matches
            )
            and len(matches) == 2
            and final_match.status == "scheduled"
            and not final_match.score_events.exists()
        )
        configs.append({
            "sport": sport,
            "sport_display": dict(UserProfile.SPORT_CHOICES).get(sport, sport),
            "first_round_name": first_round_name,
            "group_stage_complete": group_stage_complete,
            "pairings_confirmed": pairings_confirmed,
            "pairings_stale": pairings_stale,
            "can_decide": can_decide,
            "can_choose_final": can_choose_final,
            "final_match": final_match,
            "final_home_source_label": (
                pairing_labels.get(final_match.home_source_match_id, f"{first_round_name} 1")
                if final_match else f"{first_round_name} 1"
            ),
            "final_away_source_label": (
                pairing_labels.get(final_match.away_source_match_id, f"{first_round_name} 2")
                if final_match else f"{first_round_name} 2"
            ),
            "final_home_id": final_match.home_team_id if final_match else None,
            "final_away_id": final_match.away_team_id if final_match else None,
            "finalists": [
                match.winner
                for match in matches
                if match.winner
            ],
            "qualifiers": qualifiers,
            "qualifier_team_ids": qualifier_team_ids,
            "pairings": pairings,
        })
    return configs


def match_list(request):
    matches = Match.objects.select_related(
        "tournament", "home_team", "away_team", "venue",
        "home_source_match", "away_source_match",
    )
    status = request.GET.get("status", "")
    if status in dict(Match.STATUS_CHOICES):
        matches = matches.filter(status=status)
        if status == "scheduled":
            matches = matches.filter(scheduled_at__gte=timezone.now())
    return render(request, "matches.html", {
        "matches": matches,
        "status_filter": status,
        "status_choices": Match.STATUS_CHOICES,
    })


def match_detail(request, match_id):
    match = get_object_or_404(
        Match.objects.select_related(
            "tournament", "tournament__organizer", "home_team", "away_team", "venue",
            "scorer_assignment__scorer", "scorer_assignment__scorer__user",
        ).prefetch_related("events__actor"),
        id=match_id,
        home_team__isnull=False,
        away_team__isnull=False,
    )
    profile = _current_profile(request) if request.session.get("user_id") else None
    is_scorer = (
        profile is not None
        and (
            profile.id == match.tournament.organizer_id
            or getattr(getattr(match, "scorer_assignment", None), "scorer_id", None) == profile.id
        )
    )
    form = MatchScoreForm(initial={
        "status": match.status,
        "home_score": match.home_score,
        "away_score": match.away_score,
        "home_statistics": match.home_statistics,
        "away_statistics": match.away_statistics,
        "result_summary": match.result_summary,
    })
    if request.method == "POST":
        if match.tournament.status == "completed":
            messages.error(request, "Completed tournaments are read-only.")
            return redirect("match_detail", match_id=match.id)
        if not is_scorer:
            messages.error(request, "Only the tournament organizer can update scores.")
            return redirect("match_detail", match_id=match.id)
        posted_score = request.POST
        if request.POST.get("confirm_official_result") == "1":
            if (
                match.status != "live"
                or (match.sport or match.tournament.sport) != "football"
                or football_clock_state(match)["phase"] != "full_time"
            ):
                messages.error(
                    request,
                    "Confirm the official result only after the football match reaches full-time.",
                )
                return redirect("match_detail", match_id=match.id)
            posted_score = request.POST.copy()
            posted_score["status"] = "completed"
        form = MatchScoreForm(posted_score)
        if form.is_valid():
            is_knockout_match = (
                match.round_name == "Final"
                or match.tournament.format == "knockout"
                or (
                    match.tournament.format == "group_knockout"
                    and match.round_name.startswith(("Semi-final", "Final"))
                )
            )
            if (
                is_knockout_match
                and form.cleaned_data["status"] == "completed"
                and form.cleaned_data["home_score"] == form.cleaned_data["away_score"]
            ):
                form.add_error(None, "A knockout match must have a winner.")
                messages.error(request, "Knockout matches cannot finish tied.")
            else:
                was_completed = match.status == "completed"
                with transaction.atomic():
                    for field in (
                        "status",
                        "home_score",
                        "away_score",
                        "home_statistics",
                        "away_statistics",
                        "result_summary",
                    ):
                        setattr(match, field, form.cleaned_data[field])
                    match.save(update_fields=[
                        "status", "home_score", "away_score",
                        "home_statistics", "away_statistics", "result_summary",
                    ])
                    event_description = form.cleaned_data.get("event_description", "").strip()
                    if event_description:
                        MatchEvent.objects.create(
                            match=match,
                            actor=profile,
                            minute_or_period=form.cleaned_data.get("minute_or_period", ""),
                            event_type=form.cleaned_data.get("event_type", "").strip() or "Update",
                            description=event_description,
                        )
                    if match.status == "completed" or was_completed:
                        refresh_player_statistics()
                    if match.status == "completed":
                        _propagate_match_winner(match)
                        _maybe_advance_tournament(match.tournament)
                        for team in (match.home_team, match.away_team):
                            Notification.objects.create(
                                recipient=team.captain,
                                message=f"Result posted: {match.home_team.name} {match.home_score} - {match.away_score} {match.away_team.name}.",
                                url=f"/matches/{match.id}/",
                            )
                success_message = "Score and match status updated."
                if (
                    match.status == "completed"
                    and match.round_name.startswith("Semi-final")
                ):
                    final_match = Match.objects.filter(
                        tournament=match.tournament,
                        sport=match.sport or match.tournament.sport,
                        round_name="Final",
                    ).filter(
                        Q(home_source_match=match)
                        | Q(away_source_match=match)
                    ).first()
                    if final_match is not None:
                        if final_match.home_team and final_match.away_team:
                            success_message += (
                                f" Final matchup is now: {final_match.home_team.name} "
                                f"vs {final_match.away_team.name}."
                            )
                        elif match.winner:
                            finalist_slot = (
                                "home"
                                if final_match.home_source_match_id == match.id
                                else "away"
                            )
                            success_message += (
                                f" {match.winner.name} advanced to the final as "
                                f"the {finalist_slot} finalist."
                            )
                messages.success(request, success_message)
                return redirect("match_detail", match_id=match.id)
        if form.errors:
            messages.error(request, "Please correct the score information.")

    is_match_organizer = profile is not None and profile.id == match.tournament.organizer_id
    assigned_staff = (
        match.scorer_assignment.scorer
        if hasattr(match, "scorer_assignment")
        and match.scorer_assignment.scorer.scoring_staff_owner_id == (
            profile.id if is_match_organizer else None
        )
        else None
    )
    scoring_credentials = None
    if assigned_staff is not None:
        credentials = request.session.get("generated_scoring_credentials", {})
        scoring_credentials = credentials.pop(str(assigned_staff.id), None)
        if credentials:
            request.session["generated_scoring_credentials"] = credentials
        else:
            request.session.pop("generated_scoring_credentials", None)
    sport = match.sport or match.tournament.sport
    cricket_state = (match.sport_state or {}).get("cricket", {}) if sport == "cricket" else {}
    football_clock = football_clock_state(match) if sport == "football" else {}
    football_finished = bool(
        sport == "football"
        and (match.status == "completed" or football_clock["phase"] == "full_time")
    )
    match_display_status = (
        "Ended" if football_finished else match.get_status_display()
    )
    is_semifinal = match.round_name.startswith("Semi-final")
    match_ended_message = (
        "Final result recorded."
        if match.status == "completed"
        else (
            "Full-time score is provisional. Confirm the official result below to advance the semifinal winner."
            if is_semifinal
            else "Match ended at full-time. The official result is still pending."
        )
    )
    football_timeline_events = (
        football_match_timeline(match) if sport == "football" else []
    )
    player_ids = {
        cricket_state.get("striker_id"),
        cricket_state.get("non_striker_id"),
        cricket_state.get("bowler_id"),
    }
    player_ids.discard(None)
    cricket_players = {
        str(player.id): player
        for player in UserProfile.objects.filter(id__in=player_ids)
    } if player_ids else {}
    batter_scores = cricket_state.get("batter_scores", {})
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
        match.home_team.name if cricket_state.get("batting_team_id") == match.home_team_id
        else match.away_team.name if cricket_state.get("batting_team_id") == match.away_team_id
        else ""
    )
    bowling_team_name = (
        match.home_team.name if cricket_state.get("bowling_team_id") == match.home_team_id
        else match.away_team.name if cricket_state.get("bowling_team_id") == match.away_team_id
        else ""
    )
    home_team_role = (
        "Batting team" if cricket_state.get("batting_team_id") == match.home_team_id
        else "Bowling team" if cricket_state.get("bowling_team_id") == match.home_team_id
        else ""
    )
    away_team_role = (
        "Batting team" if cricket_state.get("batting_team_id") == match.away_team_id
        else "Bowling team" if cricket_state.get("bowling_team_id") == match.away_team_id
        else ""
    )
    batting_statistics = (
        home_cricket_statistics if cricket_state.get("batting_team_id") == match.home_team_id
        else away_cricket_statistics if cricket_state.get("batting_team_id") == match.away_team_id
        else {}
    )
    current_over_balls = cricket_state.get("current_over_balls")
    if current_over_balls is None:
        current_over_balls = ["·"] * (int(batting_statistics.get("balls", 0)) % 6)
    else:
        current_over_balls = list(current_over_balls)
    current_over_extras = list(cricket_state.get("current_over_extras") or [])
    delivery_slots = [
        delivery.get("marker", "") if isinstance(delivery, dict) else delivery
        for delivery in reversed(cricket_state.get("recent_deliveries") or [])
    ][:6]
    over_ball_count = min(len(current_over_balls), 6)
    total_legal_balls = int(batting_statistics.get("balls", 0))
    current_over_number = (
        max(1, (total_legal_balls + 5) // 6)
        if over_ball_count == 6
        else total_legal_balls // 6 + 1
    )
    striker = cricket_players.get(str(cricket_state.get("striker_id")))
    non_striker = cricket_players.get(str(cricket_state.get("non_striker_id")))
    current_bowler = cricket_players.get(str(cricket_state.get("bowler_id")))
    innings_scoreboard_data = build_cricket_scoreboard_data(match, cricket_state)
    bowler_stats = cricket_state.get("bowler_stats", {}).get(
        str(cricket_state.get("bowler_id")), {}
    )
    bowler_balls = int(bowler_stats.get("balls", 0))
    bowler_economy = bowler_stats.get(
        "economy",
        round(int(bowler_stats.get("runs_conceded", 0)) / (bowler_balls / 6), 2)
        if bowler_balls else 0,
    )
    return render(request, "match_detail.html", {
        "layout_template": "organizer/base.html" if is_match_organizer else "base.html",
        "active_nav": "tournaments",
        "profile": profile,
        "match": match,
        "form": form,
        "is_scorer": is_scorer,
        "can_edit_score": is_scorer and match.tournament.status != "completed",
        "is_match_organizer": is_match_organizer,
        "assigned_scoring_staff": assigned_staff,
        "scoring_credentials": scoring_credentials,
        "events": match.events.select_related("actor"),
        "home_win_percentage": _team_win_percentage(match.home_team),
        "away_win_percentage": _team_win_percentage(match.away_team),
        "sport": sport,
        "football_clock": football_clock,
        "football_finished": football_finished,
        "is_semifinal": is_semifinal,
        "match_display_status": match_display_status,
        "match_ended_message": match_ended_message,
        "football_timeline_events": football_timeline_events,
        "cricket_state": cricket_state,
        "cricket_players": cricket_players,
        "batter_scores": batter_scores,
        "striker": striker,
        "striker_stats": batter_scores.get(str(cricket_state.get("striker_id")), {}),
        "non_striker": non_striker,
        "non_striker_stats": batter_scores.get(str(cricket_state.get("non_striker_id")), {}),
        "current_bowler": current_bowler,
        "bowler_stats": bowler_stats,
        "bowler_overs": f"{bowler_balls // 6}.{bowler_balls % 6}",
        "bowler_economy": bowler_economy,
        "batting_team_name": batting_team_name,
        "bowling_team_name": bowling_team_name,
        "home_team_role": home_team_role,
        "away_team_role": away_team_role,
        **innings_scoreboard_data,
        "home_cricket_statistics": home_cricket_statistics,
        "away_cricket_statistics": away_cricket_statistics,
        "home_score_display": home_score_display,
        "away_score_display": away_score_display,
        "delivery_slots": delivery_slots,
        "recent_deliveries": cricket_state.get("recent_deliveries", []),
        "over_ball_count": over_ball_count,
        "over_pending_count": 6 - over_ball_count,
        "current_over_number": current_over_number,
        "current_over_extras": current_over_extras,
    })


def _complete_finished_football_semifinal(match, actor):
    with transaction.atomic():
        match = Match.objects.select_for_update().select_related(
            "tournament", "home_team", "away_team",
        ).get(id=match.id)
        if (
            match.status != "live"
            or (match.sport or match.tournament.sport) != "football"
            or match.tournament.format != "group_knockout"
            or not match.round_name.startswith("Semi-final")
            or football_clock_state(match)["phase"] != "full_time"
            or match.home_score == match.away_score
        ):
            return None

        winner = (
            match.home_team
            if match.home_score > match.away_score
            else match.away_team
        )
        match.status = "completed"
        match.result_summary = f"{winner.name} won at full-time."
        match.save(update_fields=["status", "result_summary"])
        MatchEvent.objects.create(
            match=match,
            actor=actor,
            event_type="Match result",
            description=match.result_summary,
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
        return winner


def _propagate_match_winner(match):
    winner_id = match.winner.id if match.status == "completed" and match.winner else None
    dependent_matches = Match.objects.filter(
        Q(home_source_match=match) | Q(away_source_match=match)
    ).distinct()
    for dependent_match in dependent_matches:
        previous_participants = (
            dependent_match.home_team_id,
            dependent_match.away_team_id,
        )
        if dependent_match.home_source_match_id == match.id:
            dependent_match.home_team_id = winner_id
        if dependent_match.away_source_match_id == match.id:
            dependent_match.away_team_id = winner_id
        dependent_match.save(update_fields=["home_team", "away_team"])
        if (
            previous_participants
            != (dependent_match.home_team_id, dependent_match.away_team_id)
            and dependent_match.home_team_id
            and dependent_match.away_team_id
        ):
            _notify_fixture_participants(dependent_match)


def _maybe_advance_tournament(tournament):
    if tournament.format in {"league", "round_robin"}:
        all_finals_completed = []
        for sport in tournament.sport_codes:
            sport_matches = tournament.matches.filter(sport=sport)
            final_matches = sport_matches.filter(round_name="Final")
            all_finals_completed.append(
                final_matches.exists()
                and not final_matches.exclude(status="completed").exists()
            )

        if all(all_finals_completed):
            tournament.status = "completed"
            tournament.save(update_fields=["status"])
        return

    if tournament.format == "group_knockout":
        all_sports_completed = []
        for sport in tournament.sport_codes:
            sport_matches = tournament.matches.filter(
                Q(sport=sport) | Q(home_team__sport=sport) | Q(away_team__sport=sport)
            ).distinct()
            knockout_matches = list(
                sport_matches.exclude(round_name__startswith="Group ")
                .exclude(round_name="")
                .order_by("scheduled_at", "id")
            )
            knockout_rounds = list(dict.fromkeys(
                match.round_name for match in knockout_matches
            ))
            if knockout_rounds:
                latest_round_name = knockout_rounds[-1]
                latest_round_matches = [
                    match for match in knockout_matches
                    if match.round_name == latest_round_name
                ]
                if (
                    latest_round_name != "Final"
                    and latest_round_matches
                    and all(match.status == "completed" for match in latest_round_matches)
                ):
                    winners = [match.winner for match in latest_round_matches if match.winner]
                    next_round_name = _bracket_round_name(len(winners) // 2)
                    if winners and not sport_matches.filter(round_name=next_round_name).exists():
                        for index, (home_team, away_team) in enumerate(
                            zip(winners[::2], winners[1::2])
                        ):
                            _create_bracket_match(
                                tournament,
                                home_team,
                                away_team,
                                next_round_name,
                                index,
                            )
            all_sports_completed.append(
                sport_matches.filter(round_name="Final", status="completed").exists()
            )
        if all(all_sports_completed):
            tournament.status = "completed"
            tournament.save(update_fields=["status"])
        return

    if tournament.format != "knockout":
        return
    all_sports_completed = []
    for sport in tournament.sport_codes:
        sport_matches = tournament.matches.filter(
            Q(sport=sport) | Q(home_team__sport=sport) | Q(away_team__sport=sport)
        ).distinct()
        final_matches = sport_matches.filter(round_name="Final")
        if final_matches.exists():
            all_sports_completed.append(final_matches.filter(status="completed").exists())
            continue
        round_matches = list(sport_matches.exclude(round_name="").order_by("scheduled_at"))
        if not round_matches or any(match.status != "completed" for match in round_matches):
            all_sports_completed.append(False)
            continue
        round_names = list(dict.fromkeys(match.round_name for match in round_matches))
        latest_round = round_names[-1]
        latest_matches = [match for match in round_matches if match.round_name == latest_round]
        winners = [match.winner for match in latest_matches if match.winner]
        if len(winners) <= 1:
            all_sports_completed.append(True)
            continue
        try:
            round_number = int(latest_round.split()[-1]) + 1
        except (ValueError, IndexError):
            all_sports_completed.append(False)
            continue
        next_round = f"Round {round_number}"
        if sport_matches.filter(round_name=next_round).exists():
            all_sports_completed.append(False)
            continue
        pairings = list(zip(winners[::2], winners[1::2]))
        for index, (home_team, away_team) in enumerate(pairings):
            _create_bracket_match(tournament, home_team, away_team, next_round, index)
        all_sports_completed.append(False)
    if all(all_sports_completed):
        tournament.status = "completed"
        tournament.save(update_fields=["status"])


def _create_bracket_match(tournament, home_team, away_team, round_name, index):
    match_date = max(timezone.localdate(), tournament.end_date)
    scheduled_at = timezone.make_aware(
        datetime.combine(match_date, time(hour=10 + 2 * index))
    )
    match = Match.objects.create(
        tournament=tournament,
        sport=home_team.sport,
        home_team=home_team,
        away_team=away_team,
        scheduled_at=scheduled_at,
        venue=(
            tournament.venue
            if tournament.venue and tournament.venue.sport == home_team.sport
            else None
        ),
        round_name=round_name,
    )
    _notify_fixture_participants(match)


def _notify_fixture_participants(match):
    for team in (match.home_team, match.away_team):
        Notification.objects.create(
            recipient=team.captain,
            message=f"{match.round_name} scheduled: {match.home_team.name} vs {match.away_team.name}.",
            url=f"/matches/",
        )


def _league_stage_is_complete(tournament, sport):
    league_matches = tournament.matches.filter(sport=sport).exclude(round_name="Final")
    return (
        league_matches.exists()
        and not league_matches.exclude(status="completed").exists()
    )


def _attach_completed_tournament_champions(tournaments):
    tournament_ids = [tournament.id for tournament in tournaments]
    champions_by_tournament = {tournament_id: [] for tournament_id in tournament_ids}
    finals = Match.objects.filter(
        tournament_id__in=tournament_ids,
        round_name="Final",
        status="completed",
    ).select_related("home_team", "away_team", "tournament")
    sport_labels = dict(UserProfile.SPORT_CHOICES)
    for final in finals:
        winner = final.winner
        if winner is None:
            continue
        runner_up = final.away_team if winner.id == final.home_team_id else final.home_team
        champions_by_tournament[final.tournament_id].append({
            "sport_display": sport_labels.get(final.sport, final.sport),
            "winner": winner,
            "runner_up": runner_up,
            "winner_score": final.home_score if winner.id == final.home_team_id else final.away_score,
            "runner_up_score": final.away_score if winner.id == final.home_team_id else final.home_score,
        })
    for tournament in tournaments:
        tournament.archive_champions = champions_by_tournament[tournament.id]


def _tournament_archive_data(tournament, matches):
    completed_matches = [
        match for match in matches
        if match.status == "completed"
    ]
    sport_labels = dict(UserProfile.SPORT_CHOICES)
    champions = []
    for final in completed_matches:
        if final.round_name != "Final" or final.winner is None:
            continue
        winner = final.winner
        runner_up = final.away_team if winner.id == final.home_team_id else final.home_team
        champions.append({
            "sport_display": sport_labels.get(final.sport, final.sport),
            "winner": winner,
            "runner_up": runner_up,
            "winner_score": final.home_score if winner.id == final.home_team_id else final.away_score,
            "runner_up_score": final.away_score if winner.id == final.home_team_id else final.home_score,
            "result_summary": final.result_summary,
        })

    has_cricket = "cricket" in tournament.sport_codes
    batter_totals = {}
    bowler_totals = {}
    if has_cricket:
        for cricket_match in completed_matches:
            if (
                cricket_match.sport != "cricket"
                and getattr(cricket_match.home_team, "sport", None) != "cricket"
                and getattr(cricket_match.away_team, "sport", None) != "cricket"
            ):
                continue
            sport_state = cricket_match.sport_state
            if not isinstance(sport_state, dict):
                continue
            cricket_state = sport_state.get("cricket", {})
            if not isinstance(cricket_state, dict):
                continue
            batter_scores = cricket_state.get("batter_scores", {})
            bowler_scores = cricket_state.get("bowler_stats", {})
            if not isinstance(batter_scores, dict):
                batter_scores = {}
            if not isinstance(bowler_scores, dict):
                bowler_scores = {}
            for player_id_text, batter_score in batter_scores.items():
                if not isinstance(batter_score, dict):
                    continue
                try:
                    player_id = int(player_id_text)
                    runs = int(batter_score.get("runs", 0))
                except (TypeError, ValueError):
                    continue
                batter_totals[player_id] = batter_totals.get(player_id, 0) + runs
            for player_id_text, bowling_score in bowler_scores.items():
                if not isinstance(bowling_score, dict):
                    continue
                try:
                    player_id = int(player_id_text)
                    wickets = int(bowling_score.get("wickets", 0))
                    runs_conceded = int(bowling_score.get("runs_conceded", 0))
                    balls = int(bowling_score.get("balls", 0))
                    totals = bowler_totals.setdefault(player_id, {
                        "wickets": 0,
                        "runs_conceded": 0,
                        "balls": 0,
                    })
                    totals["wickets"] += wickets
                    totals["runs_conceded"] += runs_conceded
                    totals["balls"] += balls
                except (TypeError, ValueError):
                    continue

    performer_ids = set(batter_totals) | set(bowler_totals)
    performers = UserProfile.objects.in_bulk(performer_ids)
    top_run_scorers = [
        {"player": performers[player_id], "runs": runs}
        for player_id, runs in batter_totals.items()
        if player_id in performers
    ]
    top_run_scorers.sort(key=lambda row: (-row["runs"], row["player"].full_name.casefold()))
    top_bowlers = []
    for player_id, totals in bowler_totals.items():
        player = performers.get(player_id)
        if player is None or totals["balls"] <= 0:
            continue
        top_bowlers.append({
            "player": player,
            "wickets": totals["wickets"],
            "runs_conceded": totals["runs_conceded"],
            "balls": totals["balls"],
            "overs": f"{totals['balls'] // 6}.{totals['balls'] % 6}",
            "economy": round(totals["runs_conceded"] / (totals["balls"] / 6), 2),
        })
    top_bowlers.sort(
        key=lambda row: (
            -row["wickets"],
            row["economy"],
            -row["balls"],
            row["player"].full_name.casefold(),
        )
    )

    return {
        "tournament_champions": champions,
        "completed_match_count": len(completed_matches),
        "top_run_scorers": top_run_scorers[:5],
        "top_bowlers": top_bowlers[:3],
        "has_cricket_stats": has_cricket,
    }


def _save_fixture_participants(match):
    previous_participants = (match.home_team_id, match.away_team_id)
    match.save(update_fields=["home_team", "away_team"])
    if (
        previous_participants != (match.home_team_id, match.away_team_id)
        and match.home_team_id
        and match.away_team_id
    ):
        _notify_fixture_participants(match)


def refresh_player_statistics():
    PlayerStatistic.objects.all().delete()
    completed_matches = Match.objects.filter(status="completed").select_related(
        "home_team", "away_team", "tournament"
    )
    aggregates = {}
    for match in completed_matches:
        if not match.home_team_id or not match.away_team_id:
            continue
        for team, opposing_score in (
            (match.home_team, match.away_score),
            (match.away_team, match.home_score),
        ):
            if team.id == match.home_team_id:
                score = match.home_score
            else:
                score = match.away_score
            if score > opposing_score:
                outcome = "wins"
            elif score < opposing_score:
                outcome = "losses"
            else:
                outcome = "draws"
            players = TeamMembership.objects.filter(
                team=team,
                status="approved",
            ).values_list("player_id", flat=True)
            for player_id in players:
                for tournament_id in (match.tournament_id, None):
                    key = (player_id, tournament_id)
                    row = aggregates.setdefault(key, {
                        "matches_played": 0, "wins": 0, "losses": 0, "draws": 0,
                    })
                    row["matches_played"] += 1
                    row[outcome] += 1
    PlayerStatistic.objects.bulk_create([
        PlayerStatistic(player_id=player_id, tournament_id=tournament_id, **values)
        for (player_id, tournament_id), values in aggregates.items()
    ])


def _team_win_percentage(team):
    played = Match.objects.filter(status="completed").filter(
        Q(home_team=team) | Q(away_team=team)
    )
    wins = sum(1 for match in played if match.winner and match.winner.id == team.id)
    return round((wins / played.count()) * 100, 1) if played.exists() else 0


def analytics(request):
    teams = Team.objects.all()
    players = UserProfile.objects.filter(role__in=["player", "captain"], is_active=True)
    player_id = request.GET.get("player")
    team_id = request.GET.get("team")
    selected_player = players.filter(id=player_id).first() if player_id else None
    selected_team = teams.filter(id=team_id).first() if team_id else None
    player_stats = None
    team_stats = None
    recent_matches = Match.objects.none()
    if selected_player:
        player_stats = _career_stats(selected_player)
        member_team_ids = TeamMembership.objects.filter(
            player=selected_player,
            status="approved",
        ).values_list("team_id", flat=True)
        recent_matches = Match.objects.filter(status="completed").filter(
            Q(home_team_id__in=member_team_ids) | Q(away_team_id__in=member_team_ids)
        ).select_related("home_team", "away_team", "tournament").order_by("-scheduled_at")[:10]
    if selected_team:
        matches = Match.objects.filter(status="completed").filter(
            Q(home_team=selected_team) | Q(away_team=selected_team)
        ).select_related("home_team", "away_team", "tournament").order_by("-scheduled_at")
        played = matches.count()
        wins = sum(1 for item in matches if item.winner and item.winner.id == selected_team.id)
        draws = sum(1 for item in matches if item.home_score == item.away_score)
        team_stats = {
            "played": played,
            "wins": wins,
            "draws": draws,
            "losses": played - wins - draws,
            "win_percentage": round(wins * 100 / played, 1) if played else 0,
            "recent_matches": matches[:10],
        }
    compare_a = players.filter(id=request.GET.get("player_a")).first()
    compare_b = players.filter(id=request.GET.get("player_b")).first()
    player_a_stats = _career_stats(compare_a) if compare_a else None
    player_b_stats = _career_stats(compare_b) if compare_b else None
    team_a = teams.filter(id=request.GET.get("team_a")).first()
    team_b = teams.filter(id=request.GET.get("team_b")).first()
    head_to_head = Match.objects.none()
    team_a_stats = _team_summary(team_a) if team_a else None
    team_b_stats = _team_summary(team_b) if team_b else None
    if team_a and team_b:
        head_to_head = Match.objects.filter(
            status="completed",
        ).filter(
            (Q(home_team=team_a) & Q(away_team=team_b))
            | (Q(home_team=team_b) & Q(away_team=team_a))
        ).select_related("tournament", "home_team", "away_team").order_by("-scheduled_at")
    player_rankings = [
        {
            "player": statistic.player,
            **_career_stats(statistic.player),
        }
        for statistic in PlayerStatistic.objects.filter(
            tournament__isnull=True,
            matches_played__gt=0,
        ).select_related("player").order_by("-wins", "-matches_played")[:10]
    ]
    team_rankings = [
        {
            "team": team,
            **_team_summary(team),
        }
        for team in teams
    ]
    team_rankings.sort(
        key=lambda row: (row["wins"], row["win_percentage"], row["played"]),
        reverse=True,
    )
    return render(request, "analytics.html", {
        "teams": teams,
        "players": players,
        "selected_player": selected_player,
        "selected_team": selected_team,
        "player_stats": player_stats,
        "team_stats": team_stats,
        "recent_matches": recent_matches,
        "compare_a": compare_a,
        "compare_b": compare_b,
        "player_a_stats": player_a_stats,
        "player_b_stats": player_b_stats,
        "team_a": team_a,
        "team_b": team_b,
        "team_a_stats": team_a_stats,
        "team_b_stats": team_b_stats,
        "head_to_head": head_to_head,
        "player_rankings": player_rankings,
        "team_rankings": team_rankings[:10],
    })


def _career_stats(player):
    stats = PlayerStatistic.objects.filter(player=player, tournament__isnull=True).first()
    played = stats.matches_played if stats else 0
    wins = stats.wins if stats else 0
    return {
        "played": played,
        "wins": wins,
        "losses": stats.losses if stats else 0,
        "draws": stats.draws if stats else 0,
        "win_percentage": round(100 * wins / played, 1) if played else 0,
    }


def _team_summary(team):
    matches = Match.objects.filter(status="completed").filter(
        Q(home_team=team) | Q(away_team=team)
    ).select_related("home_team", "away_team")
    played = matches.count()
    wins = sum(1 for match in matches if match.winner and match.winner.id == team.id)
    draws = sum(1 for match in matches if match.home_score == match.away_score)
    score_for = sum(
        match.home_score if match.home_team_id == team.id else match.away_score
        for match in matches
    )
    return {
        "played": played,
        "wins": wins,
        "losses": played - wins - draws,
        "draws": draws,
        "win_percentage": round(100 * wins / played, 1) if played else 0,
        "average_score": round(score_for / played, 1) if played else 0,
    }


def notifications(request):
    profile = _current_profile(request)
    if profile is None:
        return redirect("login")
    if request.method == "POST":
        Notification.objects.filter(recipient=profile, is_read=False).update(is_read=True)
        messages.success(request, "Notifications marked as read.")
        return redirect("notifications")
    Notification.objects.filter(recipient=profile, is_read=False).update(is_read=True)
    return render(request, "notifications.html", {
        "profile": profile,
        "notifications": profile.notifications.all(),
    })


def _fetch_live_sports_news(limit=18):
    cache_key = "sportsphere_live_sports_news"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    feeds = [
        ("All Sports", "https://news.google.com/rss/search?q=sports&hl=en-IN&gl=IN&ceid=IN:en"),
        ("Cricket", "https://news.google.com/rss/search?q=cricket&hl=en-IN&gl=IN&ceid=IN:en"),
        ("Football", "https://news.google.com/rss/search?q=football&hl=en-IN&gl=IN&ceid=IN:en"),
        ("World Sport", "https://www.espn.com/espn/rss/news"),
        ("Cricket", "https://www.espncricinfo.com/ci/content/rss/feeds_rss_cricket.html"),
        ("World Sport", "http://feeds.bbci.co.uk/sport/rss.xml"),
    ]
    articles = []
    seen_titles = set()

    for category, feed_url in feeds:
        try:
            response = requests.get(feed_url, timeout=8)
            response.raise_for_status()
            root = ET.fromstring(response.content)
            for item in root.findall(".//item"):
                title = html.unescape((item.findtext("title") or "").strip())
                link = (item.findtext("link") or "").strip()
                if not title or not link:
                    continue
                title_key = title.casefold()
                if title_key in seen_titles:
                    continue
                seen_titles.add(title_key)

                description = html.unescape(
                    (item.findtext("description") or "").strip()
                )
                if description:
                    try:
                        description = " ".join(
                            ET.fromstring(f"<div>{description}</div>").itertext()
                        ).strip()
                    except ET.ParseError:
                        description = description

                image_url = ""
                for image_node in item.iter():
                    local_name = image_node.tag.rsplit("}", 1)[-1].lower()
                    if local_name in {"thumbnail", "content", "image"}:
                        candidate = (
                            image_node.attrib.get("url")
                            or image_node.attrib.get("src")
                            or (image_node.text or "").strip()
                        )
                        if candidate:
                            image_url = candidate
                            break
                if not image_url:
                    enclosure = item.find("enclosure")
                    if enclosure is not None:
                        enclosure_type = enclosure.attrib.get("type", "")
                        if enclosure_type.startswith("image") or enclosure.attrib.get("url"):
                            image_url = enclosure.attrib.get("url", "")
                if not image_url:
                    raw_description = html.unescape(
                        (item.findtext("description") or "").strip()
                    )
                    image_match = re.search(
                        r'<img[^>]+(?:src|data-src)=["\']([^"\']+)["\']',
                        raw_description,
                        re.I,
                    )
                    if image_match:
                        image_url = html.unescape(image_match.group(1))

                video_url = "https://www.youtube.com/results?search_query=" + quote_plus(
                    f"{title} highlights"
                )

                pub_date = timezone.now()
                raw_date = (item.findtext("pubDate") or "").strip()
                if raw_date:
                    try:
                        parsed_date = parsedate_to_datetime(raw_date)
                        if parsed_date is not None:
                            pub_date = timezone.make_aware(parsed_date) if timezone.is_naive(parsed_date) else parsed_date
                    except (TypeError, ValueError, OverflowError):
                        pass

                source = ""
                source_node = item.find("source")
                if source_node is not None:
                    source = (source_node.text or "").strip()

                articles.append({
                    "title": title,
                    "summary": description or f"Latest {category.lower()} news from {source or 'world sports media'}.",
                    "url": link,
                    "published_at": pub_date,
                    "source": source or "Google News",
                    "category": category,
                    "image_url": image_url,
                    "video_url": video_url,
                })
        except (requests.RequestException, ET.ParseError):
            continue

    rss2json_feeds = [
        ("All Sports", "https://api.rss2json.com/v1/api.json", "https://feeds.bbci.co.uk/sport/rss.xml"),
        ("Football", "https://api.rss2json.com/v1/api.json", "https://www.skysports.com/rss/12040"),
        ("Cricket", "https://api.rss2json.com/v1/api.json", "https://www.espncricinfo.com/rss/content/story/feeds/0.xml"),
    ]
    for category, api_url, rss_url in rss2json_feeds:
        try:
            response = requests.get(api_url, params={"rss_url": rss_url, "count": 8}, timeout=8)
            response.raise_for_status()
            payload = response.json()
            if payload.get("status") != "ok":
                continue
            for item in payload.get("items", []):
                title = html.unescape((item.get("title") or "").strip())
                link = (item.get("link") or "").strip()
                title_key = title.casefold()
                if not title or not link or title_key in seen_titles:
                    continue
                seen_titles.add(title_key)

                image_url = (item.get("thumbnail") or "").strip()
                if not image_url:
                    image_url = (item.get("enclosure", {}).get("link") or "").strip()
                raw_date = (item.get("pubDate") or "").strip()
                pub_date = timezone.now()
                if raw_date:
                    try:
                        parsed_date = parsedate_to_datetime(raw_date)
                        if parsed_date is not None:
                            pub_date = timezone.make_aware(parsed_date) if timezone.is_naive(parsed_date) else parsed_date
                    except (TypeError, ValueError, OverflowError):
                        pass
                source = ""
                feed_source = payload.get("feed", {})
                source = (feed_source.get("title") or "").strip()
                description = (item.get("description") or "").strip()
                if description:
                    try:
                        description = " ".join(
                            ET.fromstring(f"<div>{description}</div>").itertext()
                        ).strip()
                    except ET.ParseError:
                        description = re.sub(r"<[^>]+>", " ", description)
                        description = " ".join(description.split())

                articles.append({
                    "title": title,
                    "summary": description or f"Latest {category.lower()} news from {source or 'world sports media'}.",
                    "url": link,
                    "published_at": pub_date,
                    "source": source or "World Sports Media",
                    "category": category,
                    "image_url": image_url,
                    "video_url": "https://www.youtube.com/results?search_query=" + quote_plus(f"{title} highlights"),
                })
        except (requests.RequestException, ValueError):
            continue

    articles.sort(key=lambda article: article["published_at"], reverse=True)
    articles = articles[:limit]
    cache.set(cache_key, articles, timeout=30 * 60)
    return articles


def news(request):
    local_articles = SportsNews.objects.filter(
        is_published=True
    ).select_related("author")
    return render(request, "news.html", {
        "articles": local_articles,
        "live_articles": _fetch_live_sports_news(),
    })
