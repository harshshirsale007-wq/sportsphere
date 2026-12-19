from django.shortcuts import *
from django.db.models import Count, Q
from django.contrib import messages
from .forms import SportsNewsForm, VenueForm
from .models import (
    Admin,
    Match,
    SportsNews,
    Team,
    TeamMembership,
    Tournament,
    UserProfile,
    Venue,
)

def admin(request):
    if 'admin_id' not in request.session:
        return redirect("admin_login")
    return render(request, "admin/index.html", {
        "total_users": UserProfile.objects.count(),
        "total_players": UserProfile.objects.filter(role="player").count(),
        "total_captains": UserProfile.objects.filter(role="captain").count(),
        "total_organizers": UserProfile.objects.filter(role="organizer").count(),
        "active_users": UserProfile.objects.filter(is_active=True).count(),
        "total_teams": Team.objects.count(),
        "pending_team_requests": TeamMembership.objects.filter(status="pending").count(),
        "total_tournaments": Tournament.objects.count(),
        "active_tournaments": Tournament.objects.filter(status="in_progress").count(),
        "total_matches": Match.objects.count(),
        "live_matches": Match.objects.filter(status="live").count(),
        "completed_matches": Match.objects.filter(status="completed").count(),
    })


def admin_customers(request):
    if 'admin_id' not in request.session:
        return redirect("admin_login")

    search_query = request.GET.get("q", "").strip()
    role_filter = request.GET.get("role", "").strip()
    customers = UserProfile.objects.order_by("-id")
    if role_filter in dict(UserProfile.ROLE_CHOICES):
        customers = customers.filter(role=role_filter)
    if search_query:
        customers = customers.filter(
            Q(full_name__icontains=search_query)
            | Q(username__icontains=search_query)
            | Q(email__icontains=search_query)
            | Q(phone__icontains=search_query)
            | Q(role__icontains=search_query)
        )

    return render(request, "admin/customers.html", {
        "customers": customers,
        "search_query": search_query,
        "role_filter": role_filter,
        "role_choices": UserProfile.ROLE_CHOICES,
    })


def admin_toggle_customer(request, customer_id):
    if 'admin_id' not in request.session:
        return redirect("admin_login")
    if request.method != "POST":
        return redirect("admin_customers")

    customer = get_object_or_404(UserProfile, id=customer_id)
    customer.is_active = not customer.is_active
    customer.save(update_fields=["is_active"])
    if customer.user_id:
        customer.user.is_active = customer.is_active
        customer.user.save(update_fields=["is_active"])
    status = "activated" if customer.is_active else "deactivated"
    messages.success(request, f"{customer.full_name}'s account has been {status}.")
    return redirect("admin_customers")

def admin_teams(request):
    if 'admin_id' not in request.session:
        return redirect("admin_login")
    teams = Team.objects.select_related("captain").annotate(
        approved_member_count=Count(
            "memberships",
            filter=Q(memberships__status="approved"),
        ),
        pending_request_count=Count(
            "memberships",
            filter=Q(memberships__status="pending"),
        ),
    )
    return render(request, "admin/teams.html", {"teams": teams})


def admin_delete_team(request, team_id):
    if 'admin_id' not in request.session:
        return redirect("admin_login")
    if request.method != "POST":
        return redirect("admin_teams")

    team = get_object_or_404(Team, id=team_id)
    team_name = team.name
    team.delete()
    messages.success(request, f"{team_name} and its membership records were deleted.")
    return redirect("admin_teams")


def admin_tournaments(request):
    if 'admin_id' not in request.session:
        return redirect("admin_login")
    return render(request, "admin/tournaments.html", {
        "tournaments": Tournament.objects.select_related("organizer", "venue").all(),
    })


def admin_delete_tournament(request, tournament_id):
    if 'admin_id' not in request.session:
        return redirect("admin_login")
    if request.method != "POST":
        return redirect("admin_tournaments")
    tournament = get_object_or_404(Tournament, id=tournament_id)
    tournament_name = tournament.name
    tournament.delete()
    messages.success(request, f"{tournament_name} and its fixtures were deleted.")
    return redirect("admin_tournaments")


def admin_matches(request):
    if 'admin_id' not in request.session:
        return redirect("admin_login")
    return render(request, "admin/matches.html", {
        "matches": Match.objects.select_related(
            "tournament", "home_team", "away_team", "venue"
        ).all(),
    })


def admin_delete_match(request, match_id):
    if 'admin_id' not in request.session:
        return redirect("admin_login")
    if request.method != "POST":
        return redirect("admin_matches")
    match = get_object_or_404(Match, id=match_id)
    match.delete()
    messages.success(request, "Match and its events were deleted.")
    return redirect("admin_matches")


def admin_venues(request):
    if 'admin_id' not in request.session:
        return redirect("admin_login")
    form = VenueForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Venue saved.")
        return redirect("admin_venues")
    return render(request, "admin/venues.html", {
        "form": form,
        "venues": Venue.objects.all(),
    })


def admin_delete_venue(request, venue_id):
    if 'admin_id' not in request.session:
        return redirect("admin_login")
    if request.method != "POST":
        return redirect("admin_venues")
    venue = get_object_or_404(Venue, id=venue_id)
    venue.delete()
    messages.success(request, "Venue deleted. Existing matches keep their schedule.")
    return redirect("admin_venues")


def admin_news(request):
    if 'admin_id' not in request.session:
        return redirect("admin_login")
    form = SportsNewsForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Sports news saved.")
        return redirect("admin_news")
    return render(request, "admin/news.html", {
        "form": form,
        "articles": SportsNews.objects.all(),
    })


def admin_delete_news(request, article_id):
    if 'admin_id' not in request.session:
        return redirect("admin_login")
    if request.method != "POST":
        return redirect("admin_news")
    get_object_or_404(SportsNews, id=article_id).delete()
    messages.success(request, "Sports news item deleted.")
    return redirect("admin_news")


def admin_login(request):
    if request.method == "POST":
        username = request.POST.get("username")
        password = request.POST.get("password")
        try:
            admin = Admin.objects.get(username=username, password=password)
            request.session['admin_id'] = admin.id
            return redirect("admin")
        except Admin.DoesNotExist:
            return render(request, "admin/login.html", {"error": "Invalid username or password"})
    return render(request, "admin/login.html")


def admin_logout(request):
    del request.session['admin_id']
    return redirect("admin_login")