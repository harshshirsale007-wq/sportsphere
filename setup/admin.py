from django.contrib import admin

from .models import (
    Admin,
    Match,
    MatchEvent,
    Notification,
    MatchScorerAssignment,
    ScoreEvent,
    PlayerStatistic,
    RegistrationPayment,
    SportsNews,
    Team,
    TeamMembership,
    Tournament,
    TournamentRegistration,
    UserProfile,
    Venue,
)


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ("full_name", "username", "email", "role", "sport", "is_active")
    list_filter = ("role", "sport", "is_active")
    search_fields = ("full_name", "username", "email", "phone")


@admin.register(Team)
class TeamAdmin(admin.ModelAdmin):
    list_display = ("name", "sport", "captain", "vice_captain", "location")
    list_filter = ("sport",)
    search_fields = ("name", "captain__full_name", "location")


@admin.register(Tournament)
class TournamentAdmin(admin.ModelAdmin):
    list_display = ("name", "sport", "organizer", "start_date", "status", "format")
    list_filter = ("sport", "status", "format")
    search_fields = ("name", "organizer__full_name", "venue__name")


@admin.register(Match)
class MatchAdmin(admin.ModelAdmin):
    list_display = ("__str__", "tournament", "scheduled_at", "status", "home_score", "away_score")
    list_filter = ("status", "tournament__sport")
    search_fields = ("tournament__name", "home_team__name", "away_team__name")


admin.site.register([
    Admin,
    TeamMembership,
    Venue,
    TournamentRegistration,
    RegistrationPayment,
    MatchEvent,
    PlayerStatistic,
    Notification,
    SportsNews,
    MatchScorerAssignment,
    ScoreEvent,
])
