from django.conf import settings
from django.db import models
from django.utils import timezone

# Create your models here.
class Admin(models.Model):
    username = models.CharField(max_length=100)
    password = models.CharField(max_length=100)


class UserProfile(models.Model):
    SPORT_CHOICES = [
        ('cricket', 'Cricket'),
        ('football', 'Football'),
        ('volleyball', 'Volleyball'),
        ('basketball', 'Basketball'),
        ('tennis', 'Tennis'),
        ('pickleball', 'Pickleball'),
        ('badminton', 'Badminton'),
        ('table_tennis', 'Table Tennis'),
    ]
    SPORT_POSITION_CHOICES = {
        'cricket': [
            ('Batter', 'Batter'),
            ('Bowler', 'Bowler'),
            ('All-rounder', 'All-rounder'),
            ('Wicket-keeper', 'Wicket-keeper'),
            ('Opening batter', 'Opening batter'),
            ('Middle-order batter', 'Middle-order batter'),
            ('Fast bowler', 'Fast bowler'),
            ('Spin bowler', 'Spin bowler'),
        ],
        'football': [
            ('Goalkeeper', 'Goalkeeper'),
            ('Defender', 'Defender'),
            ('Midfielder', 'Midfielder'),
            ('Forward', 'Forward'),
            ('Winger', 'Winger'),
        ],
        'volleyball': [
            ('Setter', 'Setter'),
            ('Outside hitter', 'Outside hitter'),
            ('Opposite hitter', 'Opposite hitter'),
            ('Middle blocker', 'Middle blocker'),
            ('Libero', 'Libero'),
            ('Defensive specialist', 'Defensive specialist'),
        ],
        'basketball': [
            ('Point guard', 'Point guard'),
            ('Shooting guard', 'Shooting guard'),
            ('Small forward', 'Small forward'),
            ('Power forward', 'Power forward'),
            ('Center', 'Center'),
        ],
        'tennis': [
            ('Singles', 'Singles'),
            ('Doubles', 'Doubles'),
        ],
        'pickleball': [
            ('Singles', 'Singles'),
            ('Doubles', 'Doubles'),
            ('Mixed doubles', 'Mixed doubles'),
        ],
        'badminton': [
            ('Singles', 'Singles'),
            ('Doubles', 'Doubles'),
            ('Mixed doubles', 'Mixed doubles'),
        ],
        'table_tennis': [
            ('Singles', 'Singles'),
            ('Doubles', 'Doubles'),
            ('Mixed doubles', 'Mixed doubles'),
        ],
    }
    ROLE_CHOICES = [
        ('player', 'Player'),
        ('captain', 'Team Captain'),
        ('organizer', 'Tournament Organizer'),
        ('scoring_staff', 'Scoring Staff'),
    ]
    TOURNAMENT_TYPE_CHOICES = [
        ('single_sport', 'Single-sport tournament'),
        ('multi_sport', 'Multi-sport tournament'),
    ]
    username = models.CharField(max_length=100, unique=True)
    full_name = models.CharField(max_length=150)
    email = models.EmailField()
    phone = models.CharField(max_length=15, blank=True)
    password = models.CharField(max_length=128, null=True)
    otp = models.CharField(max_length=6, blank=True, null=True)
    role = models.CharField(
        max_length=20,
        choices=ROLE_CHOICES,
        default='player'
    )
    organizer_tournament_type = models.CharField(
        max_length=20,
        choices=TOURNAMENT_TYPE_CHOICES,
        default='single_sport',
    )
    sport = models.CharField(max_length=20, choices=SPORT_CHOICES, blank=True)
    date_of_birth = models.DateField(blank=True, null=True)
    position = models.CharField(max_length=100, blank=True)
    team_name = models.CharField(max_length=120, blank=True)
    organization_name = models.CharField(max_length=150, blank=True)
    is_active = models.BooleanField(default=True)
    photo = models.ImageField(upload_to='profile_photos/', blank=True)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="sportsphere_profile",
        blank=True,
        null=True,
    )
    scoring_staff_owner = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        related_name="created_scoring_staff",
        blank=True,
        null=True,
    )


class Team(models.Model):
    name = models.CharField(max_length=120)
    sport = models.CharField(max_length=20, choices=UserProfile.SPORT_CHOICES)
    description = models.TextField(blank=True)
    location = models.CharField(max_length=150, blank=True)
    coach_name = models.CharField(max_length=150, blank=True)
    logo = models.ImageField(upload_to='team_logos/', blank=True)
    captain = models.ForeignKey(
        UserProfile,
        on_delete=models.CASCADE,
        related_name='captained_teams',
    )
    vice_captain = models.ForeignKey(
        UserProfile,
        on_delete=models.SET_NULL,
        related_name='vice_captained_teams',
        blank=True,
        null=True,
    )
    is_synthetic = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(fields=['name', 'sport'], name='unique_team_name_per_sport'),
        ]

    def __str__(self):
        return f'{self.name} ({self.get_sport_display()})'


class TeamMembership(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    ]
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name='memberships')
    player = models.ForeignKey(UserProfile, on_delete=models.CASCADE, related_name='team_memberships')
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='pending')
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['joined_at']
        constraints = [
            models.UniqueConstraint(fields=['team', 'player'], name='unique_player_per_team'),
        ]

    def __str__(self):
        return f'{self.player} - {self.team} ({self.get_status_display()})'


class Venue(models.Model):
    name = models.CharField(max_length=150)
    location = models.CharField(max_length=200)
    sport = models.CharField(max_length=20, choices=UserProfile.SPORT_CHOICES)
    capacity = models.PositiveIntegerField(blank=True, null=True)
    facilities = models.TextField(blank=True)
    contact = models.CharField(max_length=150, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} - {self.location}"


class Tournament(models.Model):
    TOURNAMENT_TYPE_CHOICES = UserProfile.TOURNAMENT_TYPE_CHOICES
    REGISTRATION_STATUS_CHOICES = [
        ("draft", "Draft"),
        ("open", "Open"),
        ("closed", "Closed"),
    ]
    FORMAT_CHOICES = [
        ("league", "League"),
        ("round_robin", "Round Robin"),
        ("knockout", "Knockout"),
        ("group_knockout", "Group + Knockout"),
    ]
    STATUS_CHOICES = [
        ("registration", "Registration Open"),
        ("in_progress", "In Progress"),
        ("completed", "Completed"),
        ("cancelled", "Cancelled"),
    ]
    name = models.CharField(max_length=150)
    sport = models.CharField(max_length=20, choices=UserProfile.SPORT_CHOICES)
    tournament_type = models.CharField(
        max_length=20,
        choices=TOURNAMENT_TYPE_CHOICES,
        default='single_sport',
    )
    sports = models.JSONField(default=list, blank=True)
    organizer = models.ForeignKey(
        UserProfile,
        on_delete=models.CASCADE,
        related_name="organized_tournaments",
    )
    description = models.TextField(blank=True)
    sport_settings = models.JSONField(default=dict, blank=True)
    start_date = models.DateField()
    end_date = models.DateField()
    registration_deadline = models.DateField()
    venue = models.ForeignKey(
        Venue,
        on_delete=models.SET_NULL,
        related_name="tournaments",
        blank=True,
        null=True,
    )
    max_teams = models.PositiveSmallIntegerField(default=8)
    sport_team_limits = models.JSONField(default=dict, blank=True)
    format = models.CharField(max_length=20, choices=FORMAT_CHOICES, default="round_robin")
    registration_fee = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    rules = models.TextField(blank=True)
    registration_status = models.CharField(
        max_length=10,
        choices=REGISTRATION_STATUS_CHOICES,
        default="open",
    )
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default="registration")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-start_date", "name"]

    def __str__(self):
        return self.name

    @property
    def sport_codes(self):
        return self.sports or [self.sport]

    @property
    def sports_display(self):
        sport_labels = dict(UserProfile.SPORT_CHOICES)
        return ", ".join(sport_labels.get(code, code) for code in self.sport_codes)

    @property
    def effective_registration_status(self):
        if self.registration_status != "open":
            return self.registration_status

        today = timezone.localdate()
        if (
            self.status != "registration"
            or today > self.registration_deadline
            or today >= self.start_date
        ):
            return "closed"
        return "open"

    @property
    def effective_registration_status_display(self):
        return dict(self.REGISTRATION_STATUS_CHOICES)[
            self.effective_registration_status
        ]

    def team_limit_for_sport(self, sport):
        limits = self.sport_team_limits or {}
        if sport in limits:
            try:
                return max(0, int(limits[sport]))
            except (TypeError, ValueError):
                pass
        return int(self.max_teams)

    def reserved_team_count_for_sport(self, sport):
        return self.registrations.filter(
            team__sport=sport,
        ).filter(
            models.Q(status="approved")
            | models.Q(status="pending", payment_status="paid")
        ).count()

    def approved_team_count_for_sport(self, sport):
        return self.registrations.filter(
            team__sport=sport,
            status="approved",
        ).count()

    @property
    def sport_team_capacity_display(self):
        labels = dict(UserProfile.SPORT_CHOICES)
        capacities = []
        for sport in self.sport_codes:
            approved = self.approved_team_count_for_sport(sport)
            capacities.append(
                f"{labels.get(sport, sport)}: {approved}/{self.team_limit_for_sport(sport)}"
            )
        return " · ".join(capacities)

    @property
    def sport_team_capacity_rows(self):
        labels = dict(UserProfile.SPORT_CHOICES)
        rows = []
        for sport in self.sport_codes:
            rows.append({
                "code": sport,
                "label": labels.get(sport, sport),
                "approved": self.approved_team_count_for_sport(sport),
                "reserved": self.reserved_team_count_for_sport(sport),
                "limit": self.team_limit_for_sport(sport),
            })
        return rows

    @property
    def all_sport_team_limits_filled(self):
        for sport in self.sport_codes:
            if self.reserved_team_count_for_sport(sport) < self.team_limit_for_sport(sport):
                return False
        return True


class TournamentRegistration(models.Model):
    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
        ("withdrawn", "Withdrawn"),
    ]
    PAYMENT_STATUS_CHOICES = [
        ("unpaid", "Unpaid"),
        ("paid", "Paid"),
        ("refunded", "Refunded"),
    ]
    WITHDRAWAL_REQUEST_STATUS_CHOICES = [
        ("requested", "Withdrawal requested"),
        ("declined", "Withdrawal request declined"),
    ]
    tournament = models.ForeignKey(
        Tournament,
        on_delete=models.CASCADE,
        related_name="registrations",
    )
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="registrations")
    registered_by = models.ForeignKey(
        UserProfile,
        on_delete=models.SET_NULL,
        related_name="submitted_tournament_registrations",
        blank=True,
        null=True,
    )
    partner = models.ForeignKey(
        UserProfile,
        on_delete=models.SET_NULL,
        related_name="tournament_pair_registrations",
        blank=True,
        null=True,
    )
    partner_status = models.CharField(
        max_length=20,
        choices=[
            ("", "No partner approval required"),
            ("pending", "Waiting for partner"),
            ("accepted", "Partner accepted"),
            ("declined", "Partner declined"),
        ],
        blank=True,
        default="",
    )
    entry_sport = models.CharField(max_length=20, blank=True)
    entry_type = models.CharField(
        max_length=20,
        choices=[
            ("team", "Team"),
            ("singles", "Singles"),
            ("doubles", "Doubles"),
        ],
        default="team",
    )
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="pending")
    payment_status = models.CharField(
        max_length=10,
        choices=PAYMENT_STATUS_CHOICES,
        default="paid",
    )
    withdrawal_request_status = models.CharField(
        max_length=10,
        choices=WITHDRAWAL_REQUEST_STATUS_CHOICES,
        blank=True,
    )
    group_name = models.CharField(max_length=10, blank=True)
    registered_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["registered_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "team"],
                name="unique_team_tournament_registration",
            ),
        ]

    def __str__(self):
        return f"{self.team} - {self.tournament} ({self.get_status_display()})"


class RegistrationPayment(models.Model):
    STATUS_CHOICES = [
        ("created", "Created"),
        ("paid", "Paid"),
        ("refunded", "Refunded"),
    ]
    registration = models.ForeignKey(
        TournamentRegistration,
        on_delete=models.CASCADE,
        related_name="payment_attempts",
    )
    provider_order_id = models.CharField(max_length=64, unique=True)
    provider_payment_id = models.CharField(
        max_length=64,
        unique=True,
        blank=True,
        null=True,
    )
    amount = models.DecimalField(max_digits=8, decimal_places=2)
    currency = models.CharField(max_length=3, default="INR")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="created")
    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.provider_order_id} - {self.get_status_display()}"


class Match(models.Model):
    STATUS_CHOICES = [
        ("scheduled", "Scheduled"),
        ("live", "Live"),
        ("completed", "Completed"),
        ("postponed", "Postponed"),
        ("cancelled", "Cancelled"),
    ]
    tournament = models.ForeignKey(
        Tournament,
        on_delete=models.CASCADE,
        related_name="matches",
    )
    home_team = models.ForeignKey(
        Team,
        on_delete=models.CASCADE,
        related_name="home_matches",
        blank=True,
        null=True,
    )
    away_team = models.ForeignKey(
        Team,
        on_delete=models.CASCADE,
        related_name="away_matches",
        blank=True,
        null=True,
    )
    sport = models.CharField(
        max_length=20,
        choices=UserProfile.SPORT_CHOICES,
        blank=True,
    )
    home_source_match = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        related_name="home_dependent_matches",
        blank=True,
        null=True,
    )
    away_source_match = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        related_name="away_dependent_matches",
        blank=True,
        null=True,
    )
    scheduled_at = models.DateTimeField()
    venue = models.ForeignKey(
        Venue,
        on_delete=models.SET_NULL,
        related_name="matches",
        blank=True,
        null=True,
    )
    round_name = models.CharField(max_length=100, blank=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="scheduled")
    home_score = models.PositiveIntegerField(default=0)
    away_score = models.PositiveIntegerField(default=0)
    home_statistics = models.JSONField(default=dict, blank=True)
    away_statistics = models.JSONField(default=dict, blank=True)
    sport_state = models.JSONField(default=dict, blank=True)
    result_summary = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["scheduled_at"]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(home_team=models.F("away_team")),
                name="match_teams_must_be_different",
            ),
        ]

    @property
    def winner(self):
        if self.status != "completed" or self.home_score == self.away_score:
            return None
        return self.home_team if self.home_score > self.away_score else self.away_team

    def __str__(self):
        return f"{self.home_team or 'To be determined'} vs {self.away_team or 'To be determined'}"


class MatchEvent(models.Model):
    match = models.ForeignKey(Match, on_delete=models.CASCADE, related_name="events")
    actor = models.ForeignKey(
        UserProfile,
        on_delete=models.SET_NULL,
        related_name="match_events",
        null=True,
        blank=True,
    )
    minute_or_period = models.CharField(max_length=30, blank=True)
    event_type = models.CharField(max_length=60)
    description = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]


class MatchScorerAssignment(models.Model):
    match = models.OneToOneField(
        Match,
        on_delete=models.CASCADE,
        related_name="scorer_assignment",
    )
    scorer = models.ForeignKey(
        UserProfile,
        on_delete=models.CASCADE,
        related_name="scoring_assignments",
    )
    assigned_by = models.ForeignKey(
        UserProfile,
        on_delete=models.SET_NULL,
        related_name="scoring_assignments_created",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class ScoreEvent(models.Model):
    match = models.ForeignKey(
        Match,
        on_delete=models.CASCADE,
        related_name="score_events",
    )
    actor = models.ForeignKey(
        UserProfile,
        on_delete=models.SET_NULL,
        related_name="score_actions",
        null=True,
        blank=True,
    )
    action = models.CharField(max_length=60)
    team = models.ForeignKey(
        Team,
        on_delete=models.SET_NULL,
        related_name="score_events",
        null=True,
        blank=True,
    )
    runs = models.PositiveSmallIntegerField(default=0)
    metadata = models.JSONField(default=dict, blank=True)
    is_correction = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class PlayerStatistic(models.Model):
    player = models.ForeignKey(
        UserProfile,
        on_delete=models.CASCADE,
        related_name="statistics",
    )
    tournament = models.ForeignKey(
        Tournament,
        on_delete=models.CASCADE,
        related_name="player_statistics",
        blank=True,
        null=True,
    )
    matches_played = models.PositiveIntegerField(default=0)
    wins = models.PositiveIntegerField(default=0)
    losses = models.PositiveIntegerField(default=0)
    draws = models.PositiveIntegerField(default=0)
    sport_statistics = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["player", "tournament"],
                name="unique_player_tournament_statistics",
            ),
        ]


class Notification(models.Model):
    recipient = models.ForeignKey(
        UserProfile,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    message = models.CharField(max_length=255)
    url = models.CharField(max_length=255, blank=True)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class SportsNews(models.Model):
    title = models.CharField(max_length=180)
    summary = models.TextField()
    sport = models.CharField(
        max_length=20,
        choices=UserProfile.SPORT_CHOICES,
        blank=True,
    )
    author = models.ForeignKey(
        UserProfile,
        on_delete=models.SET_NULL,
        related_name="sports_news",
        blank=True,
        null=True,
    )
    is_published = models.BooleanField(default=False)
    published_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-published_at"]

    def __str__(self):
        return self.title
