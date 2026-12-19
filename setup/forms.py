from django import forms
from django.db.models import Q
from django.utils import timezone

from .models import (
    Match,
    MatchEvent,
    SportsNews,
    Team,
    Tournament,
    UserProfile,
    Venue,
)


MAX_IMAGE_SIZE = 5 * 1024 * 1024


class ProfilePhotoForm(forms.Form):
    photo = forms.ImageField(required=False)

    def clean_photo(self):
        photo = self.cleaned_data.get("photo")
        if photo:
            if photo.size > MAX_IMAGE_SIZE:
                raise forms.ValidationError("Choose an image smaller than 5 MB.")
            if photo.image.format not in {"JPEG", "PNG", "WEBP"}:
                raise forms.ValidationError("Use a JPG, PNG, or WebP image.")
        return photo


class TeamForm(forms.ModelForm):
    class Meta:
        model = Team
        fields = ["name", "sport", "description", "location", "coach_name", "logo"]

    def clean_logo(self):
        logo = self.cleaned_data.get("logo")
        if logo:
            if logo.size > MAX_IMAGE_SIZE:
                raise forms.ValidationError("Choose a team logo smaller than 5 MB.")
            if logo.image.format not in {"JPEG", "PNG", "WEBP"}:
                raise forms.ValidationError("Use a JPG, PNG, or WebP team logo.")
        return logo

    def clean(self):
        cleaned_data = super().clean()
        name = cleaned_data.get("name")
        sport = cleaned_data.get("sport")
        teams = Team.objects.filter(name__iexact=name, sport=sport) if name and sport else Team.objects.none()
        if self.instance.pk:
            teams = teams.exclude(pk=self.instance.pk)
        if teams.exists():
            raise forms.ValidationError("A team with this name already exists for that sport.")
        return cleaned_data


class TournamentTeamSelectionForm(forms.Form):
    team = forms.ModelChoiceField(queryset=Team.objects.none())

    def __init__(self, *args, captain, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["team"].queryset = Team.objects.filter(
            captain=captain,
            sport__in=tournament.sport_codes,
        ).exclude(
            registrations__tournament=tournament,
            registrations__status__in=["pending", "approved"],
        ).distinct().order_by("name")


class DirectTournamentEntryForm(forms.Form):
    INDIVIDUAL_SPORTS = {
        "tennis",
        "pickleball",
        "badminton",
        "table_tennis",
    }

    sport = forms.ChoiceField(choices=[])
    entry_type = forms.ChoiceField(
        choices=[
            ("singles", "Singles"),
            ("doubles", "Doubles"),
        ],
    )
    partner_email = forms.EmailField(
        required=False,
        label="Partner email address",
    )
    partner_username = forms.CharField(
        required=False,
        max_length=100,
        label="Partner username",
    )

    def __init__(self, *args, player, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        sport_labels = dict(UserProfile.SPORT_CHOICES)
        available_sports = [
            (sport, sport_labels[sport])
            for sport in tournament.sport_codes
            if sport in self.INDIVIDUAL_SPORTS
        ]
        self.fields["sport"].choices = available_sports
        self.player = player

    def clean(self):
        cleaned_data = super().clean()
        sport = cleaned_data.get("sport")
        entry_type = cleaned_data.get("entry_type")
        partner_email = (cleaned_data.get("partner_email") or "").strip().lower()
        partner_username = (cleaned_data.get("partner_username") or "").strip()
        partner = None
        if entry_type == "doubles":
            if not partner_email:
                self.add_error("partner_email", "Enter your partner's email address.")
            if not partner_username:
                self.add_error("partner_username", "Enter your partner's username.")
            if partner_email and partner_username:
                partner = UserProfile.objects.filter(
                    email__iexact=partner_email,
                    username__iexact=partner_username,
                    role__in=["player", "captain"],
                    is_active=True,
                ).exclude(id=self.player.id).first()
                if partner is None:
                    self.add_error(
                        "partner_username",
                        "No active player account matches this email and username.",
                    )
        if entry_type == "singles":
            cleaned_data["partner"] = None
        else:
            cleaned_data["partner"] = partner
        if sport not in self.INDIVIDUAL_SPORTS:
            self.add_error("sport", "Choose an individual sport.")
        return cleaned_data


class TournamentForm(forms.ModelForm):
    class Meta:
        model = Tournament
        fields = [
            "name",
            "sport",
            "start_date",
            "end_date",
            "registration_deadline",
            "venue",
            "max_teams",
            "format",
            "registration_fee",
            "rules",
        ]
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
            "registration_deadline": forms.DateInput(attrs={"type": "date"}),
            "rules": forms.Textarea(attrs={"rows": 4}),
        }

    def clean(self):
        cleaned_data = super().clean()
        start_date = cleaned_data.get("start_date")
        end_date = cleaned_data.get("end_date")
        deadline = cleaned_data.get("registration_deadline")
        venue = cleaned_data.get("venue")
        if start_date and end_date and end_date < start_date:
            self.add_error("end_date", "End date cannot be before the start date.")
        if start_date and deadline and deadline > start_date:
            self.add_error("registration_deadline", "Registration must close before the tournament starts.")
        if venue and cleaned_data.get("sport") and venue.sport != cleaned_data["sport"]:
            self.add_error("venue", "Choose a venue that supports this sport.")
        if cleaned_data.get("max_teams") and cleaned_data["max_teams"] > 64:
            self.add_error("max_teams", "Tournament size is limited to 64 teams.")
        if self.instance.pk and self.instance.matches.exists():
            if cleaned_data.get("sport") != self.instance.sport:
                self.add_error("sport", "Sport cannot be changed after fixtures are created.")
        return cleaned_data


class OrganizerTournamentForm(forms.ModelForm):
    sports = forms.MultipleChoiceField(
        choices=UserProfile.SPORT_CHOICES,
        widget=forms.CheckboxSelectMultiple,
    )
    venue_name = forms.CharField(
        label="Venue name",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "e.g. City Sports Ground"}),
    )
    venue_location = forms.CharField(
        label="Venue location",
        max_length=200,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "e.g. Mumbai, Maharashtra"}),
    )
    registration_status = forms.ChoiceField(
        choices=Tournament.REGISTRATION_STATUS_CHOICES,
        required=False,
    )
    class Meta:
        model = Tournament
        fields = [
            "name",
            "description",
            "start_date",
            "end_date",
            "registration_deadline",
            "max_teams",
            "format",
            "registration_fee",
            "rules",
            "registration_status",
        ]
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
            "registration_deadline": forms.DateInput(attrs={"type": "date"}),
            "rules": forms.Textarea(attrs={"rows": 4}),
        }

    def __init__(self, *args, organizer, **kwargs):
        super().__init__(*args, **kwargs)
        self.organizer = organizer
        self.fields["description"].required = False
        self.fields["max_teams"].required = False
        self.fields["registration_status"].initial = "open"
        if self.instance.pk and self.instance.venue_id:
            self.initial.setdefault("venue_name", self.instance.venue.name)
            self.initial.setdefault("venue_location", self.instance.venue.location)
        self.fields["name"].widget.attrs.update({
            "maxlength": 150,
            "placeholder": "e.g. City Premier League",
        })
        self.fields["max_teams"].widget.attrs.update({
            "min": 2,
            "max": 64,
            "step": 1,
        })
        self.fields["registration_fee"].widget.attrs.update({
            "min": 0,
            "step": "0.01",
            "inputmode": "decimal",
        })
        self.fields["rules"].widget.attrs.update({
            "placeholder": "Add any important rules or event details for participants.",
        })
        if organizer.organizer_tournament_type == "single_sport" and organizer.sport:
            self.fields["sports"].choices = [
                choice for choice in UserProfile.SPORT_CHOICES
                if choice[0] == organizer.sport
            ]
            self.initial.setdefault("sports", [organizer.sport])
        if self.instance.pk:
            self.initial.setdefault("sports", self.instance.sport_codes)
            self.initial.setdefault("registration_status", self.instance.registration_status)

        if self.is_bound:
            getlist = getattr(self.data, "getlist", None)
            selected_sports = (
                getlist(self.add_prefix("sports"))
                if getlist
                else [self.data.get(self.add_prefix("sports"), "")]
            )
        else:
            selected_sports = self.initial.get("sports", [])
        self.sport_setting_fields = []
        saved_settings = (self.instance.sport_settings or {}) if self.instance.pk else {}
        for sport_code, sport_label in UserProfile.SPORT_CHOICES:
            sport_settings = saved_settings.get(sport_code, {})
            team_limit_name = f"team_limit_{sport_code}"
            saved_limit = (
                (self.instance.sport_team_limits or {}).get(sport_code)
                if self.instance.pk
                else None
            )
            self.fields[team_limit_name] = forms.IntegerField(
                label="Maximum teams",
                required=False,
                min_value=2,
                max_value=64,
                initial=saved_limit,
                widget=forms.NumberInput(attrs={
                    "class": "form-control",
                    "min": 2,
                    "max": 64,
                    "step": 1,
                }),
            )
            if self.instance.pk:
                self.initial.setdefault(team_limit_name, saved_limit)
            elif not saved_limit:
                self.initial.setdefault(team_limit_name, 8)
            squad_size_name = f"squad_size_{sport_code}"
            rules_name = f"sport_rules_{sport_code}"
            self.fields[squad_size_name] = forms.IntegerField(
                label="Required team size",
                required=False,
                min_value=1,
                max_value=100,
                widget=forms.NumberInput(attrs={
                    "class": "form-control",
                    "min": 1,
                    "max": 100,
                    "step": 1,
                    "placeholder": "e.g. 11",
                }),
                help_text=(
                    "The captain can register when the captain and approved "
                    "players exactly meet this size."
                ),
            )
            self.fields[rules_name] = forms.CharField(
                label="Sport-specific rules",
                required=False,
                max_length=2000,
                widget=forms.Textarea(attrs={
                    "class": "form-control",
                    "rows": 3,
                    "placeholder": "Add rules for this sport.",
                }),
            )
            self.initial.setdefault(
                squad_size_name,
                sport_settings.get("max_squad_size"),
            )
            self.initial.setdefault(rules_name, sport_settings.get("rules", ""))
            self.sport_setting_fields.append({
                "code": sport_code,
                "label": sport_label,
                "team_limit": self[team_limit_name],
                "squad_size": self[squad_size_name],
                "rules": self[rules_name],
                "selected": sport_code in selected_sports,
            })

    def clean(self):
        cleaned_data = super().clean()
        sports = cleaned_data.get("sports", [])
        tournament_type = self.organizer.organizer_tournament_type
        if tournament_type == "single_sport" and len(sports) != 1:
            self.add_error("sports", "Choose exactly one sport for this tournament.")
        elif tournament_type == "multi_sport" and len(sports) < 2:
            self.add_error("sports", "Choose at least two sports for a multi-sport tournament.")
        sport_settings = {}
        sport_team_limits = {}
        for sport in sports:
            team_limit = cleaned_data.get(f"team_limit_{sport}")
            if team_limit is None:
                team_limit = cleaned_data.get("max_teams") or 8
            elif team_limit < 2:
                self.add_error(
                    "sports",
                    f"Team limit for {dict(UserProfile.SPORT_CHOICES).get(sport, sport)} must be at least 2.",
                )
            elif team_limit > 64:
                self.add_error(
                    "sports",
                    f"Team limit for {dict(UserProfile.SPORT_CHOICES).get(sport, sport)} cannot exceed 64.",
                )
            else:
                sport_team_limits[sport] = team_limit
            max_squad_size = cleaned_data.get(f"squad_size_{sport}")
            sport_rules = cleaned_data.get(f"sport_rules_{sport}", "").strip()
            if max_squad_size is not None or sport_rules:
                sport_settings[sport] = {}
                if max_squad_size is not None:
                    sport_settings[sport]["max_squad_size"] = max_squad_size
                if sport_rules:
                    sport_settings[sport]["rules"] = sport_rules
        cleaned_data["sport_settings"] = sport_settings
        cleaned_data["sport_team_limits"] = sport_team_limits

        start_date = cleaned_data.get("start_date")
        end_date = cleaned_data.get("end_date")
        deadline = cleaned_data.get("registration_deadline")
        venue_name = cleaned_data.get("venue_name", "").strip()
        venue_location = cleaned_data.get("venue_location", "").strip()
        if start_date and end_date and end_date < start_date:
            self.add_error("end_date", "End date cannot be before the start date.")
        if start_date and deadline and deadline > start_date:
            self.add_error("registration_deadline", "Registration must close before the tournament starts.")
        if venue_location and not venue_name:
            self.add_error("venue_name", "Enter a venue name when providing a venue location.")
        max_teams = cleaned_data.get("max_teams")
        if max_teams is not None and max_teams < 2:
            self.add_error("max_teams", "A tournament must allow at least 2 teams.")
        elif max_teams is not None and max_teams > 64:
            self.add_error("max_teams", "Tournament size is limited to 64 teams.")
        if self.instance.pk:
            active_registrations = self.instance.registrations.filter(
            ).filter(
                Q(status="approved")
                | Q(status="pending", payment_status="paid")
            )
            for sport, sport_limit in sport_team_limits.items():
                active_sport_count = active_registrations.filter(team__sport=sport).count()
                if active_sport_count > sport_limit:
                    sport_label = dict(UserProfile.SPORT_CHOICES).get(sport, sport)
                    self.add_error(
                        "sports",
                        f"{sport_label} team limit cannot be lower than "
                        f"{active_sport_count} active registrations.",
                    )
            if sports and active_registrations.exclude(team__sport__in=sports).exists():
                self.add_error(
                    "sports",
                    "Sports cannot be removed while matching teams have pending or approved registrations.",
                )
        registration_fee = cleaned_data.get("registration_fee")
        if registration_fee is not None and registration_fee < 0:
            self.add_error("registration_fee", "Registration fee cannot be negative.")
        return cleaned_data

    def save(self, commit=True):
        tournament = super().save(commit=False)
        sports = self.cleaned_data["sports"]
        tournament.sport = sports[0]
        tournament.sports = sports
        tournament.tournament_type = self.organizer.organizer_tournament_type
        tournament.registration_status = (
            self.cleaned_data.get("registration_status") or "open"
        )
        tournament.sport_settings = self.cleaned_data.get("sport_settings") or {}
        tournament.sport_team_limits = (
            self.cleaned_data.get("sport_team_limits") or {}
        )
        tournament.max_teams = sum(tournament.sport_team_limits.values())
        venue_name = self.cleaned_data.get("venue_name", "").strip()
        if venue_name:
            venue, _ = Venue.objects.get_or_create(
                name=venue_name,
                location=self.cleaned_data.get("venue_location", "").strip() or "To be announced",
                sport=sports[0],
            )
            tournament.venue = venue
        else:
            tournament.venue = None
        if commit:
            tournament.save()
        return tournament


def _validate_match_date(tournament, scheduled_at):
    match_date = (
        timezone.localtime(scheduled_at).date()
        if timezone.is_aware(scheduled_at)
        else scheduled_at.date()
    )
    if not tournament.start_date <= match_date <= tournament.end_date:
        raise forms.ValidationError(
            "Match date must be between "
            f"{tournament.start_date:%b %d, %Y} and {tournament.end_date:%b %d, %Y}."
        )
    return scheduled_at


class MatchForm(forms.ModelForm):
    class Meta:
        model = Match
        fields = [
            "home_team",
            "away_team",
            "scheduled_at",
            "venue",
            "round_name",
        ]
        widgets = {"scheduled_at": forms.DateTimeInput(attrs={"type": "datetime-local"})}

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament
        self.fields["scheduled_at"].widget.attrs.update({
            "min": f"{tournament.start_date:%Y-%m-%d}T00:00",
            "max": f"{tournament.end_date:%Y-%m-%d}T23:59",
        })
        self.fields["home_team"].required = True
        self.fields["away_team"].required = True
        approved_teams = Team.objects.filter(
            registrations__tournament=tournament,
            registrations__status="approved",
            registrations__payment_status="paid",
            sport__in=tournament.sport_codes,
        ).distinct()
        self.fields["home_team"].queryset = approved_teams
        self.fields["away_team"].queryset = approved_teams
        self.fields["venue"].queryset = Venue.objects.filter(sport__in=tournament.sport_codes)

    def clean_scheduled_at(self):
        return _validate_match_date(
            self.tournament,
            self.cleaned_data["scheduled_at"],
        )

    def clean(self):
        cleaned_data = super().clean()
        home_team = cleaned_data.get("home_team")
        away_team = cleaned_data.get("away_team")
        if home_team and away_team and home_team == away_team:
            self.add_error("away_team", "Choose two different teams.")
        elif home_team and away_team and home_team.sport != away_team.sport:
            self.add_error("away_team", "Fixtures must be between teams in the same sport.")
        venue = cleaned_data.get("venue")
        if venue and home_team and venue.sport != home_team.sport:
            self.add_error("venue", "Choose a venue that supports the teams' sport.")
        return cleaned_data


class MatchScheduleForm(forms.ModelForm):
    class Meta:
        model = Match
        fields = ["scheduled_at"]
        widgets = {
            "scheduled_at": forms.DateTimeInput(
                attrs={"type": "datetime-local"},
                format="%Y-%m-%dT%H:%M",
            )
        }

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament

    def clean_scheduled_at(self):
        return _validate_match_date(
            self.tournament,
            self.cleaned_data["scheduled_at"],
        )


class MatchScoreForm(forms.Form):
    status = forms.ChoiceField(choices=Match.STATUS_CHOICES)
    home_score = forms.IntegerField(min_value=0)
    away_score = forms.IntegerField(min_value=0)
    home_statistics = forms.JSONField(required=False, initial=dict)
    away_statistics = forms.JSONField(required=False, initial=dict)
    result_summary = forms.CharField(max_length=255, required=False)
    event_type = forms.CharField(max_length=60, required=False)
    event_description = forms.CharField(max_length=255, required=False)
    minute_or_period = forms.CharField(max_length=30, required=False)

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get("status") == "completed":
            if (
                cleaned_data.get("home_score") == cleaned_data.get("away_score")
                and not cleaned_data.get("result_summary")
            ):
                cleaned_data["result_summary"] = "Match drawn"
            elif not cleaned_data.get("result_summary"):
                cleaned_data["result_summary"] = "Match completed"
        for field_name in ("home_statistics", "away_statistics"):
            statistics = cleaned_data.get(field_name) or {}
            if not isinstance(statistics, dict):
                self.add_error(field_name, "Sport statistics must be a JSON object.")
            elif len(str(statistics)) > 10000:
                self.add_error(field_name, "Sport statistics cannot exceed 10 KB.")
        return cleaned_data


class SportsNewsForm(forms.ModelForm):
    class Meta:
        model = SportsNews
        fields = ["title", "summary", "sport", "is_published"]
        widgets = {"summary": forms.Textarea(attrs={"rows": 4})}


class VenueForm(forms.ModelForm):
    class Meta:
        model = Venue
        fields = ["name", "location", "sport", "capacity", "facilities", "contact"]
        widgets = {"facilities": forms.Textarea(attrs={"rows": 3})}
