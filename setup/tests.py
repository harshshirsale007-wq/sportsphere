from io import BytesIO
from datetime import date, datetime, time, timedelta
import hashlib
import hmac
import json
import re
import tempfile
from unittest.mock import patch

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from .models import (
    Match,
    MatchEvent,
    MatchScorerAssignment,
    Notification,
    PlayerStatistic,
    RegistrationPayment,
    ScoreEvent,
    SportsNews,
    Team,
    TeamMembership,
    Tournament,
    TournamentRegistration,
    UserProfile,
    Venue,
)
from .payments import PaymentGatewayError
from .competition_views import _recommended_group_count
from .scoring_views import ensure_set_sport_state, record_set_sport_point, record_tennis_point


def make_test_image(name="profile.png"):
    image_data = BytesIO()
    Image.new("RGB", (20, 20), color="red").save(image_data, format="PNG")
    return SimpleUploadedFile(name, image_data.getvalue(), content_type="image/png")


class SetSportScoringTests(TestCase):
    def setUp(self):
        organizer = UserProfile.objects.create(
            username="set-score-organizer",
            full_name="Set Score Organizer",
            email="set-score-organizer@example.com",
            role="organizer",
        )
        tournament = Tournament.objects.create(
            name="Set Sports Tournament",
            sport="volleyball",
            tournament_type="multi_sport",
            sports=["volleyball", "tennis"],
            organizer=organizer,
            start_date=date.today(),
            end_date=date.today(),
            registration_deadline=date.today(),
        )
        venue = Venue.objects.create(name="Set Arena", location="Test City", sport="volleyball")
        home_captain = UserProfile.objects.create(
            username="set-home-captain",
            full_name="Home Captain",
            email="set-home@example.com",
            role="captain",
        )
        away_captain = UserProfile.objects.create(
            username="set-away-captain",
            full_name="Away Captain",
            email="set-away@example.com",
            role="captain",
        )
        self.home_team = Team.objects.create(name="Set Home", sport="volleyball", captain=home_captain)
        self.away_team = Team.objects.create(name="Set Away", sport="volleyball", captain=away_captain)
        self.match = Match.objects.create(
            tournament=tournament,
            home_team=self.home_team,
            away_team=self.away_team,
            sport="volleyball",
            scheduled_at=timezone.now(),
            venue=venue,
            status="live",
        )

    def test_volleyball_set_requires_two_point_margin_and_records_set_won(self):
        ensure_set_sport_state(self.match, "volleyball")
        for _ in range(24):
            record_set_sport_point(self.match, "volleyball", self.home_team.id)
        state = self.match.sport_state["volleyball"]
        self.assertEqual(state["current"]["home"], 24)
        record_set_sport_point(self.match, "volleyball", self.home_team.id)
        record_set_sport_point(self.match, "volleyball", self.home_team.id)
        state = self.match.sport_state["volleyball"]
        self.assertEqual(state["sets_home"], 1)
        self.assertEqual(state["completed_sets"][0], {"home": 25, "away": 0})

    def test_tennis_records_games_and_set(self):
        self.match.sport = "tennis"
        ensure_set_sport_state(self.match, "tennis")
        for _ in range(4):
            record_tennis_point(self.match, self.home_team.id)
        state = self.match.sport_state["tennis"]
        self.assertEqual(state["current"]["home_games"], 1)
        for _ in range(20):
            record_tennis_point(self.match, self.home_team.id)
        state = self.match.sport_state["tennis"]
        self.assertEqual(state["sets_home"], 1)
        self.assertEqual(state["sets"][0]["home"], 6)


class CompetitionFormatConfigurationTests(SimpleTestCase):
    def test_default_group_count_scales_at_configured_team_thresholds(self):
        expected_counts = {
            4: 1,
            6: 2,
            7: 1,
            8: 2,
            15: 2,
            16: 4,
            31: 4,
            32: 8,
            63: 8,
            64: 16,
            128: 32,
        }
        for team_count, expected_group_count in expected_counts.items():
            with self.subTest(team_count=team_count):
                self.assertEqual(
                    _recommended_group_count(team_count),
                    expected_group_count,
                )


class AccountAuthenticationTests(TestCase):
    password = "Secure-passphrase-2026!"

    def test_signup_creates_profile_and_requires_login(self):
        response = self.client.post(
            reverse("signup"),
            {
                "full_name": "Jordan Example",
                "email": "Jordan@example.com",
                "phone": "5551234567",
                "role": "captain",
                "password": self.password,
                "confirm_password": self.password,
            },
        )

        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)
        user = get_user_model().objects.get(email="jordan@example.com")
        profile = UserProfile.objects.get(user=user)
        self.assertEqual(user.username, "jordan@example.com")
        self.assertTrue(user.check_password(self.password))
        self.assertTrue(check_password(self.password, profile.password))
        self.assertNotEqual(profile.password, self.password)
        self.assertEqual(profile.full_name, "Jordan Example")
        self.assertEqual(profile.phone, "5551234567")
        self.assertEqual(profile.role, "captain")
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertContains(self.client.get(reverse("login")), "Account created successfully.")

    def test_organizer_signup_saves_tournament_type_and_opens_dashboard(self):
        response = self.client.post(
            reverse("signup"),
            {
                "full_name": "Taylor Organizer",
                "email": "taylor@example.com",
                "role": "organizer",
                "organizer_tournament_type": "multi_sport",
                "password": self.password,
                "confirm_password": self.password,
            },
        )

        self.assertRedirects(response, reverse("login"))
        profile = UserProfile.objects.get(email="taylor@example.com")
        self.assertEqual(profile.organizer_tournament_type, "multi_sport")
        self.assertTrue(check_password(self.password, profile.password))

    def test_single_sport_organizer_signup_requires_and_saves_sport(self):
        response = self.client.post(
            reverse("signup"),
            {
                "full_name": "Morgan Organizer",
                "email": "morgan@example.com",
                "role": "organizer",
                "organizer_tournament_type": "single_sport",
                "password": self.password,
                "confirm_password": self.password,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(UserProfile.objects.filter(email="morgan@example.com").exists())

        response = self.client.post(
            reverse("signup"),
            {
                "full_name": "Morgan Organizer",
                "email": "morgan@example.com",
                "role": "organizer",
                "organizer_tournament_type": "single_sport",
                "organizer_sport": "cricket",
                "password": self.password,
                "confirm_password": self.password,
            },
        )

        self.assertRedirects(response, reverse("login"))
        self.assertEqual(UserProfile.objects.get(email="morgan@example.com").sport, "cricket")

    def test_organizer_login_opens_dashboard(self):
        user = get_user_model().objects.create_user(
            username="organizer@example.com",
            email="organizer@example.com",
            password=self.password,
        )
        UserProfile.objects.create(
            user=user,
            username=user.username,
            full_name="Organizer Account",
            email=user.email,
            role="organizer",
        )

        response = self.client.post(
            reverse("login"),
            {"email": user.email, "password": self.password},
        )

        self.assertRedirects(response, reverse("organizer_dashboard"))

    def test_login_uses_email_and_logout_clears_session(self):
        login_page = self.client.get(reverse("login"))
        self.assertContains(login_page, "Register Now")
        self.assertContains(login_page, "browse tournaments")
        self.assertContains(login_page, "Manage registrations")

        user = get_user_model().objects.create_user(
            username="member@example.com",
            email="member@example.com",
            password=self.password,
        )

        response = self.client.post(
            reverse("login"),
            {"email": "MEMBER@example.com", "password": self.password},
        )

        self.assertRedirects(response, reverse("home"))
        self.assertEqual(self.client.session["_auth_user_id"], str(user.pk))

        response = self.client.get(reverse("logout"))

        self.assertRedirects(response, reverse("home"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_signup_rejects_mismatched_passwords(self):
        response = self.client.post(
            reverse("signup"),
            {
                "full_name": "Jordan Example",
                "email": "jordan@example.com",
                "phone": "",
                "role": "player",
                "password": self.password,
                "confirm_password": "different-password",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            get_user_model().objects.filter(email="jordan@example.com").exists()
        )


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class PasswordResetTests(TestCase):
    def setUp(self):
        self.user = UserProfile.objects.create(
            username="member@example.com",
            full_name="Example Member",
            email="member@example.com",
            password="Original-secure-password-2026!",
        )

    def test_password_reset_requires_email_otp_then_updates_password(self):
        response = self.client.get(reverse("new_password"))
        self.assertRedirects(response, reverse("email_forgotpw"))

        response = self.client.post(
            reverse("email_forgotpw"),
            {"email": "MEMBER@example.com"},
        )
        self.assertRedirects(response, reverse("verify_otp"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["member@example.com"])

        response = self.client.get(reverse("verify_otp"))
        self.assertGreater(response.context["otp_remaining"], 0)
        self.assertLessEqual(response.context["otp_remaining"], 59)
        self.assertContains(response, 'aria-label="Digit 6"')

        otp_match = re.search(r"\b(\d{6})\b", mail.outbox[0].body)
        self.assertIsNotNone(otp_match)
        otp = otp_match.group(1)

        response = self.client.post(
            reverse("verify_otp"),
            {"action": "verify", "otp": "999999" if otp != "999999" else "888888"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("password_reset_verified", self.client.session)

        response = self.client.post(
            reverse("verify_otp"),
            {"action": "verify", "otp": otp},
        )
        self.assertRedirects(response, reverse("new_password"))

        new_password = "Updated-secure-password-2026!"
        response = self.client.post(
            reverse("new_password"),
            {
                "new_password": new_password,
                "confirm_password": new_password,
            },
        )
        self.assertRedirects(response, reverse("login"))

        self.user.refresh_from_db()
        self.assertTrue(check_password(new_password, self.user.password))
        self.assertNotIn("password_reset_verified", self.client.session)

        response = self.client.post(
            reverse("login"),
            {"email": self.user.email, "password": new_password},
        )
        self.assertRedirects(response, reverse("home"))
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.user_id)
        self.assertTrue(check_password(new_password, self.user.password))


class AdminCustomerListTests(TestCase):
    def setUp(self):
        self.customer = UserProfile.objects.create(
            username="alex.player",
            full_name="Alex Player",
            email="alex@example.com",
            phone="5551234567",
            password="Never display this password",
            role="player",
        )

    def test_customers_page_requires_admin_session(self):
        response = self.client.get(reverse("admin_customers"))

        self.assertRedirects(response, reverse("admin_login"))

    def test_dashboard_shows_role_and_active_account_totals(self):
        UserProfile.objects.create(
            username="organizer.one",
            full_name="Organizer One",
            email="organizer@example.com",
            role="organizer",
            is_active=False,
        )
        session = self.client.session
        session["admin_id"] = 1
        session.save()

        response = self.client.get(reverse("admin"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total_users"], 2)
        self.assertEqual(response.context["total_players"], 1)
        self.assertEqual(response.context["total_organizers"], 1)
        self.assertEqual(response.context["active_users"], 1)

    def test_customers_page_shows_registered_customer_details(self):
        session = self.client.session
        session["admin_id"] = 1
        session.save()

        response = self.client.get(reverse("admin_customers"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Alex Player")
        self.assertContains(response, "alex.player")
        self.assertContains(response, "alex@example.com")
        self.assertContains(response, "5551234567")
        self.assertContains(response, "Player")
        self.assertNotContains(response, "Never display this password")

    def test_customers_page_search_filters_registered_customers(self):
        session = self.client.session
        session["admin_id"] = 1
        session.save()

        response = self.client.get(reverse("admin_customers"), {"q": "alex@example.com"})

        self.assertContains(response, "Alex Player")
        self.assertNotContains(response, "No customers match your search.")

        response = self.client.get(reverse("admin_customers"), {"q": "not-found"})

        self.assertNotContains(response, "Alex Player")
        self.assertContains(response, "No customers match your search.")

    def test_customers_page_filters_by_role(self):
        UserProfile.objects.create(
            username="organizer.one",
            full_name="Organizer One",
            email="organizer@example.com",
            role="organizer",
        )
        session = self.client.session
        session["admin_id"] = 1
        session.save()

        response = self.client.get(reverse("admin_customers"), {"role": "organizer"})

        self.assertContains(response, "Organizer One")
        self.assertNotContains(response, "Alex Player")

    def test_admin_can_toggle_customer_active_status(self):
        session = self.client.session
        session["admin_id"] = 1
        session.save()

        response = self.client.post(
            reverse("admin_toggle_customer", args=[self.customer.id])
        )

        self.assertRedirects(response, reverse("admin_customers"))
        self.customer.refresh_from_db()
        self.assertFalse(self.customer.is_active)

    def test_admin_can_view_and_delete_teams(self):
        team = Team.objects.create(
            name="North Stars",
            sport="cricket",
            captain=self.customer,
        )
        session = self.client.session
        session["admin_id"] = 1
        session.save()

        response = self.client.get(reverse("admin_teams"))
        self.assertContains(response, "North Stars")

        response = self.client.post(reverse("admin_delete_team", args=[team.id]))
        self.assertRedirects(response, reverse("admin_teams"))
        self.assertFalse(Team.objects.filter(id=team.id).exists())

    def test_admin_can_manage_venues_and_news(self):
        session = self.client.session
        session["admin_id"] = 1
        session.save()

        response = self.client.post(
            reverse("admin_venues"),
            {
                "name": "City Ground",
                "location": "Central",
                "sport": "football",
                "capacity": 500,
                "facilities": "Changing rooms",
                "contact": "venue@example.com",
            },
        )
        self.assertRedirects(response, reverse("admin_venues"))
        self.assertTrue(Venue.objects.filter(name="City Ground").exists())

        response = self.client.post(
            reverse("admin_news"),
            {
                "title": "Season begins",
                "summary": "The local season is now open.",
                "sport": "football",
                "is_published": "on",
            },
        )
        self.assertRedirects(response, reverse("admin_news"))
        self.assertTrue(SportsNews.objects.filter(title="Season begins", is_published=True).exists())


class OrganizerDashboardTests(TestCase):
    def setUp(self):
        self.organizer = UserProfile.objects.create(
            username="owner.organizer",
            full_name="Tournament Owner",
            email="owner@example.com",
            role="organizer",
            organizer_tournament_type="multi_sport",
        )
        self.other_organizer = UserProfile.objects.create(
            username="other.organizer",
            full_name="Other Organizer",
            email="other@example.com",
            role="organizer",
        )

    def set_profile_session(self, profile):
        session = self.client.session
        session["user_id"] = profile.id
        session.save()

    def test_player_can_submit_singles_entry_for_individual_sport(self):
        player = UserProfile.objects.create(
            username="direct.player",
            full_name="Direct Player",
            email="direct-player@example.com",
            role="player",
        )
        tournament = Tournament.objects.create(
            name="Direct Tennis Cup",
            sport="tennis",
            sports=["tennis"],
            tournament_type="single_sport",
            organizer=self.organizer,
            start_date="2027-06-10",
            end_date="2027-06-12",
            registration_deadline="2027-06-01",
            sport_team_limits={"tennis": 8},
        )
        self.set_profile_session(player)
        tournament_page = self.client.get(
            reverse("tournament_detail", args=[tournament.id])
        )
        self.assertContains(tournament_page, "Apply as singles or doubles")

        response = self.client.post(
            reverse("register_team", args=[tournament.id]),
            {
                "sport": "tennis",
                "entry_type": "singles",
            },
        )

        self.assertRedirects(response, reverse("my_registrations"))
        registration = TournamentRegistration.objects.get(
            tournament=tournament,
            registered_by=player,
        )
        self.assertEqual(registration.entry_type, "singles")
        self.assertTrue(registration.team.is_synthetic)

    def test_player_can_submit_doubles_entry_with_partner(self):
        player = UserProfile.objects.create(
            username="doubles.player",
            full_name="Doubles Player",
            email="doubles-player@example.com",
            role="player",
        )
        partner = UserProfile.objects.create(
            username="doubles.partner",
            full_name="Doubles Partner",
            email="doubles-partner@example.com",
            role="player",
        )
        tournament = Tournament.objects.create(
            name="Direct Badminton Cup",
            sport="badminton",
            sports=["badminton"],
            tournament_type="single_sport",
            organizer=self.organizer,
            start_date="2027-06-10",
            end_date="2027-06-12",
            registration_deadline="2027-06-01",
            sport_team_limits={"badminton": 8},
        )
        self.set_profile_session(player)

        response = self.client.post(
            reverse("register_team", args=[tournament.id]),
            {
                "sport": "badminton",
                "entry_type": "doubles",
                "partner_email": partner.email,
                "partner_username": partner.username,
            },
        )

        self.assertRedirects(response, reverse("my_registrations"))
        registration = TournamentRegistration.objects.get(
            tournament=tournament,
            registered_by=player,
        )
        self.assertEqual(registration.entry_type, "doubles")
        self.assertEqual(registration.partner, partner)
        self.assertEqual(registration.partner_status, "pending")
        self.assertTrue(registration.team.is_synthetic)
        self.assertTrue(
            registration.team.memberships.filter(
                player=player,
                status="approved",
            ).exists()
        )
        self.assertTrue(
            registration.team.memberships.filter(
                player=partner,
                status="approved",
            ).exists()
        )
        self.set_profile_session(partner)
        partner_registrations = self.client.get(reverse("my_registrations"))
        self.assertContains(partner_registrations, "Doubles Partner")
        self.assertEqual(
            partner_registrations.context["registrations"].get(id=registration.id).partner,
            partner,
        )
        self.assertContains(partner_registrations, "Accept doubles invitation")
        partner_accept = self.client.post(
            reverse("my_registrations"),
            {
                "action": "accept_partner",
                "registration_id": registration.id,
            },
        )
        self.assertRedirects(partner_accept, reverse("my_registrations"))
        registration.refresh_from_db()
        self.assertEqual(registration.partner_status, "accepted")
        self.assertEqual(registration.status, "pending")
        organizer_pending = self.client.get(reverse("organizer_registrations"))
        self.assertEqual(organizer_pending.status_code, 302)
        self.set_profile_session(self.organizer)
        organizer_pending = self.client.get(reverse("organizer_registrations"))
        self.assertContains(organizer_pending, "Doubles Partner")
        self.assertEqual(
            self.client.get(reverse("team_detail", args=[registration.team.id])).status_code,
            404,
        )

    def test_doubles_partner_email_and_username_must_match_same_account(self):
        player = UserProfile.objects.create(
            username="match.player",
            full_name="Match Player",
            email="match-player@example.com",
            role="player",
        )
        partner = UserProfile.objects.create(
            username="match.partner",
            full_name="Match Partner",
            email="match-partner@example.com",
            role="player",
        )
        tournament = Tournament.objects.create(
            name="Partner Match Cup",
            sport="tennis",
            sports=["tennis"],
            tournament_type="single_sport",
            organizer=self.organizer,
            start_date="2027-06-10",
            end_date="2027-06-12",
            registration_deadline="2027-06-01",
            sport_team_limits={"tennis": 8},
        )
        self.set_profile_session(player)

        response = self.client.post(
            reverse("register_team", args=[tournament.id]),
            {
                "sport": "tennis",
                "entry_type": "doubles",
                "partner_email": partner.email,
                "partner_username": "different.username",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "No active player account matches this email and username.",
        )
        self.assertFalse(
            TournamentRegistration.objects.filter(
                tournament=tournament,
                registered_by=player,
            ).exists()
        )

    def test_dashboard_only_shows_the_signed_in_organizers_tournaments(self):
        own_tournament = Tournament.objects.create(
            name="My Cup",
            sport="football",
            sports=["football", "cricket"],
            tournament_type="multi_sport",
            organizer=self.organizer,
            start_date="2027-05-10",
            end_date="2027-05-12",
            registration_deadline="2027-05-01",
        )
        Tournament.objects.create(
            name="Private Other Cup",
            sport="cricket",
            organizer=self.other_organizer,
            start_date="2027-05-10",
            end_date="2027-05-12",
            registration_deadline="2027-05-01",
        )
        self.set_profile_session(self.organizer)

        response = self.client.get(reverse("organizer_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="site-confirm-dialog"')
        self.assertContains(response, own_tournament.name)
        self.assertNotContains(response, "Private Other Cup")

    def test_tournament_directory_uses_organizer_layout_for_organizers(self):
        self.set_profile_session(self.organizer)

        response = self.client.get(reverse("tournament_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "TOURNAMENT OPERATIONS")
        self.assertContains(response, 'class="organizer-nav-link is-active" href="/tournaments/"')
        self.assertContains(response, "Create Tournament")
        self.assertContains(response, "Basic Information")
        self.assertContains(response, "Sports Selection")
        self.assertContains(response, "Tournament Schedule")
        self.assertContains(response, "Venue &amp; Participation")
        self.assertContains(response, "Tournament Format")
        self.assertContains(response, "Tournament directory")
        self.assertContains(response, "All tournaments")
        self.assertContains(response, 'name="registration_deadline"')
        self.assertContains(response, 'name="venue_name"')
        self.assertContains(response, 'name="venue_location"')
        self.assertNotContains(response, 'id="id_venue"')
        self.assertNotContains(response, "Tournament calendar")
        self.assertNotContains(response, "© 2025")

    def test_manage_tournament_uses_organizer_navigation(self):
        tournament = Tournament.objects.create(
            name="Organizer Managed Cup",
            sport="football",
            sports=["football", "cricket"],
            tournament_type="multi_sport",
            organizer=self.organizer,
            start_date="2027-06-10",
            end_date="2027-06-12",
            registration_deadline="2027-06-01",
            rules="Teams must arrive 30 minutes before kickoff.",
        )
        self.set_profile_session(self.organizer)

        response = self.client.get(reverse("tournament_detail", args=[tournament.id]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "TOURNAMENT OPERATIONS")
        self.assertContains(response, 'class="organizer-nav-link is-active" href="/tournaments/"')
        self.assertContains(response, "Organizer Managed Cup")
        self.assertContains(response, "Tournament Rules")
        self.assertContains(response, "View tournament rules")
        self.assertContains(response, '<details class="organizer-detail-rules-disclosure">')
        self.assertContains(response, "Teams must arrive 30 minutes before kickoff.")
        self.assertContains(response, "Organizer Controls")
        self.assertContains(response, "Schedule a Match")
        self.assertContains(response, "Registration Requests")
        self.assertContains(response, "Matches &amp; Results")
        self.assertNotContains(response, "Contact Info")
        self.assertNotContains(response, "© 2025")

    def test_directory_form_creates_tournament_with_existing_backend_fields(self):
        self.set_profile_session(self.organizer)

        response = self.client.post(
            reverse("tournament_list"),
            {
                "name": "Directory Sports Festival",
                "sports": ["football", "cricket"],
                "start_date": "2027-06-10",
                "end_date": "2027-06-12",
                "registration_deadline": "2027-06-01",
                "venue_name": "Harbor Sports Ground",
                "venue_location": "Mumbai, Maharashtra",
                "max_teams": 8,
                "team_limit_football": 10,
                "team_limit_cricket": 6,
                "format": "group_knockout",
                "registration_fee": "250.00",
                "rules": "Follow the tournament rules.",
                "squad_size_football": "15",
                "sport_rules_football": "Five substitutes allowed.",
            },
        )

        self.assertRedirects(response, reverse("organizer_dashboard"))
        tournament = Tournament.objects.get(name="Directory Sports Festival")
        self.assertEqual(tournament.organizer, self.organizer)
        self.assertEqual(tournament.sport_codes, ["football", "cricket"])
        self.assertEqual(tournament.tournament_type, "multi_sport")
        self.assertEqual(
            tournament.sport_team_limits,
            {"football": 10, "cricket": 6},
        )
        self.assertEqual(tournament.registration_fee, 250)
        self.assertEqual(
            tournament.sport_settings,
            {"football": {"max_squad_size": 15, "rules": "Five substitutes allowed."}},
        )
        self.assertEqual(tournament.venue.name, "Harbor Sports Ground")
        self.assertEqual(tournament.venue.location, "Mumbai, Maharashtra")
        self.assertEqual(tournament.venue.sport, "football")

    def test_sport_settings_form_saves_only_selected_sport_limits(self):
        self.set_profile_session(self.organizer)

        response = self.client.post(
            reverse("tournament_list"),
            {
                "name": "Squad Settings Cup",
                "sports": ["football", "cricket"],
                "start_date": "2027-06-10",
                "end_date": "2027-06-12",
                "registration_deadline": "2027-06-01",
                "max_teams": 8,
                "format": "round_robin",
                "registration_fee": "0.00",
                "squad_size_football": "15",
                "sport_rules_football": "Five substitutes allowed.",
                "squad_size_cricket": "",
                "sport_rules_cricket": "",
            },
        )

        self.assertRedirects(response, reverse("organizer_dashboard"))
        tournament = Tournament.objects.get(name="Squad Settings Cup")
        self.assertEqual(
            tournament.sport_settings,
            {"football": {"max_squad_size": 15, "rules": "Five substitutes allowed."}},
        )

    def test_sport_settings_form_rejects_squad_size_over_limit(self):
        self.set_profile_session(self.organizer)

        response = self.client.post(
            reverse("tournament_list"),
            {
                "name": "Invalid Squad Settings Cup",
                "sports": ["football", "cricket"],
                "start_date": "2027-06-10",
                "end_date": "2027-06-12",
                "registration_deadline": "2027-06-01",
                "max_teams": 8,
                "format": "round_robin",
                "registration_fee": "0.00",
                "squad_size_football": "101",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Tournament.objects.filter(name="Invalid Squad Settings Cup").exists())
        self.assertFormError(response.context["form"], "squad_size_football", "Ensure this value is less than or equal to 100.")

    def test_edit_tournament_shows_and_saves_normal_sport_settings_fields(self):
        tournament = Tournament.objects.create(
            name="Editable Squad Cup",
            sport="football",
            sports=["football", "cricket"],
            tournament_type="multi_sport",
            organizer=self.organizer,
            start_date="2027-06-10",
            end_date="2027-06-12",
            registration_deadline="2027-06-01",
            sport_settings={
                "football": {
                    "max_squad_size": 15,
                    "rules": "Five substitutes allowed.",
                },
            },
        )
        self.set_profile_session(self.organizer)

        response = self.client.get(reverse("edit_tournament", args=[tournament.id]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"]["squad_size_football"].value(), 15)
        self.assertEqual(
            response.context["form"]["sport_rules_football"].value(),
            "Five substitutes allowed.",
        )
        self.assertContains(response, "Required team size")
        self.assertNotContains(response, 'name="sport_settings"')

        response = self.client.post(
            reverse("edit_tournament", args=[tournament.id]),
            {
                "name": tournament.name,
                "sports": ["football", "cricket"],
                "start_date": "2027-06-10",
                "end_date": "2027-06-12",
                "registration_deadline": "2027-06-01",
                "registration_status": "open",
                "max_teams": 8,
                "team_limit_football": 10,
                "team_limit_cricket": 6,
                "format": "round_robin",
                "registration_fee": "0.00",
                "squad_size_football": "18",
                "sport_rules_football": "Seven substitutes allowed.",
            },
        )

        self.assertRedirects(
            response,
            reverse("tournament_detail", args=[tournament.id]),
        )
        tournament.refresh_from_db()
        self.assertEqual(
            tournament.sport_settings,
            {
                "football": {
                    "max_squad_size": 18,
                    "rules": "Seven substitutes allowed.",
                },
            },
        )
        self.assertEqual(
            tournament.sport_team_limits,
            {"football": 10, "cricket": 6},
        )

    def test_directory_form_rejects_invalid_dates_and_participation_values(self):
        self.set_profile_session(self.organizer)

        response = self.client.post(
            reverse("tournament_list"),
            {
                "name": "Invalid Directory Tournament",
                "sports": ["football", "cricket"],
                "start_date": "2027-06-10",
                "end_date": "2027-06-09",
                "registration_deadline": "2027-06-11",
                "max_teams": 1,
                "format": "round_robin",
                "registration_fee": "-5.00",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Tournament.objects.filter(name="Invalid Directory Tournament").exists())
        self.assertFormError(response.context["form"], "end_date", "End date cannot be before the start date.")
        self.assertFormError(response.context["form"], "registration_deadline", "Registration must close before the tournament starts.")
        self.assertFormError(response.context["form"], "max_teams", "A tournament must allow at least 2 teams.")
        self.assertFormError(response.context["form"], "registration_fee", "Registration fee cannot be negative.")

    def test_dashboard_creates_multi_sport_tournament(self):
        self.set_profile_session(self.organizer)

        response = self.client.post(
            reverse("organizer_dashboard"),
            {
                "name": "Summer Sports Festival",
                "sports": ["football", "cricket"],
                "start_date": "2027-06-10",
                "end_date": "2027-06-12",
                "registration_deadline": "2027-06-01",
                "max_teams": 8,
                "format": "round_robin",
                "registration_fee": "0.00",
                "rules": "Play fair.",
            },
        )

        self.assertRedirects(response, reverse("organizer_dashboard"))
        tournament = Tournament.objects.get(name="Summer Sports Festival")
        self.assertEqual(tournament.organizer, self.organizer)
        self.assertEqual(tournament.tournament_type, "multi_sport")
        self.assertEqual(tournament.sport_codes, ["football", "cricket"])

    def test_single_sport_dashboard_limits_tournament_sport(self):
        organizer = UserProfile.objects.create(
            username="single.sport.organizer",
            full_name="Cricket Organizer",
            email="cricket.organizer@example.com",
            role="organizer",
            organizer_tournament_type="single_sport",
            sport="cricket",
        )
        self.set_profile_session(organizer)

        response = self.client.get(reverse("organizer_dashboard"))

        self.assertEqual(
            list(response.context["form"].fields["sports"].choices),
            [("cricket", "Cricket")],
        )

    def test_non_organizers_cannot_open_organizer_dashboard(self):
        player = UserProfile.objects.create(
            username="regular.player",
            full_name="Regular Player",
            email="player@example.com",
            role="player",
        )
        self.set_profile_session(player)

        response = self.client.get(reverse("organizer_dashboard"))

        self.assertRedirects(response, reverse("home"))

    def test_logged_in_organizer_home_route_opens_dashboard(self):
        self.set_profile_session(self.organizer)

        response = self.client.get(reverse("home"))

        self.assertRedirects(response, reverse("organizer_dashboard"))


class ProfilePageTests(TestCase):
    def setUp(self):
        self.profile = UserProfile.objects.create(
            username="sam.player",
            full_name="Sam Player",
            email="sam@example.com",
            phone="5559876543",
            password="Not shown on profile",
            role="captain",
        )

    def test_profile_redirects_to_login_when_user_is_not_signed_in(self):
        response = self.client.get(reverse("profile"))

        self.assertRedirects(response, reverse("login"))

    def test_profile_page_shows_signed_in_users_details_and_navigation_link(self):
        session = self.client.session
        session["user_id"] = self.profile.id
        session.save()

        response = self.client.get(reverse("profile"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Sam Player")
        self.assertContains(response, "sam.player")
        self.assertContains(response, "sam@example.com")
        self.assertContains(response, "5559876543")
        self.assertContains(response, "Team Captain")
        self.assertContains(response, reverse("profile"))
        self.assertNotContains(response, "Not shown on profile")

    def test_profile_clears_invalid_user_session(self):
        session = self.client.session
        session["user_id"] = self.profile.id + 100
        session.save()

        response = self.client.get(reverse("profile"))

        self.assertRedirects(response, reverse("login"))
        self.assertNotIn("user_id", self.client.session)

    def test_profile_clears_session_for_deactivated_account(self):
        self.profile.is_active = False
        self.profile.save(update_fields=["is_active"])
        session = self.client.session
        session["user_id"] = self.profile.id
        session.save()

        response = self.client.get(reverse("profile"))

        self.assertRedirects(response, reverse("login"))
        self.assertNotIn("user_id", self.client.session)

    def test_player_profile_can_save_role_specific_details(self):
        self.profile.role = "player"
        self.profile.save(update_fields=["role"])
        session = self.client.session
        session["user_id"] = self.profile.id
        session.save()

        response = self.client.post(
            reverse("profile"),
            {
                "phone": "5551112222",
                "sport": "football",
                "date_of_birth": "2000-03-14",
                "position": "Forward",
                "team_name": "City United",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.phone, "5551112222")
        self.assertEqual(self.profile.sport, "football")
        self.assertEqual(str(self.profile.date_of_birth), "2000-03-14")
        self.assertEqual(self.profile.position, "Forward")
        self.assertEqual(self.profile.team_name, "City United")

    def test_player_can_select_sport_specific_playing_position(self):
        self.profile.role = "player"
        self.profile.save(update_fields=["role"])
        session = self.client.session
        session["user_id"] = self.profile.id
        session.save()

        response = self.client.post(
            reverse("profile"),
            {
                "phone": self.profile.phone,
                "sport": "cricket",
                "date_of_birth": "",
                "position": "Bowler",
                "team_name": "",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.sport, "cricket")
        self.assertEqual(self.profile.position, "Bowler")

    def test_profile_rejects_position_that_does_not_match_selected_sport(self):
        self.profile.role = "player"
        self.profile.sport = "cricket"
        self.profile.position = "Bowler"
        self.profile.save(update_fields=["role", "sport", "position"])
        session = self.client.session
        session["user_id"] = self.profile.id
        session.save()

        response = self.client.post(
            reverse("profile"),
            {
                "phone": self.profile.phone,
                "sport": "cricket",
                "date_of_birth": "",
                "position": "Goalkeeper",
                "team_name": "",
            },
        )

        self.assertContains(
            response,
            "Choose a playing position that matches your selected sport.",
        )
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.position, "Bowler")

    def test_organizer_profile_shows_organization_field_only(self):
        self.profile.role = "organizer"
        self.profile.save(update_fields=["role"])
        session = self.client.session
        session["user_id"] = self.profile.id
        session.save()

        response = self.client.get(reverse("profile"))

        self.assertContains(response, 'name="organization_name"')
        self.assertNotContains(response, 'name="date_of_birth"')

    def test_profile_rejects_future_date_of_birth(self):
        self.profile.role = "player"
        self.profile.save(update_fields=["role"])
        session = self.client.session
        session["user_id"] = self.profile.id
        session.save()

        response = self.client.post(
            reverse("profile"),
            {
                "phone": "5551112222",
                "sport": "football",
                "date_of_birth": "2999-01-01",
                "position": "Forward",
                "team_name": "City United",
            },
        )

        self.assertContains(response, "Date of birth must be in the past.")
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.phone, "5559876543")

    def test_profile_photo_upload_saves_file_and_database_path(self):
        session = self.client.session
        session["user_id"] = self.profile.id
        session.save()

        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                response = self.client.post(
                    reverse("profile"),
                    {"action": "upload_photo", "photo": make_test_image()},
                )

                self.assertRedirects(response, reverse("profile"))
                self.profile.refresh_from_db()
                self.assertTrue(self.profile.photo.name.startswith("profile_photos/"))
                self.assertTrue(self.profile.photo.storage.exists(self.profile.photo.name))

    def test_profile_photo_upload_rejects_invalid_image_content(self):
        session = self.client.session
        session["user_id"] = self.profile.id
        session.save()

        response = self.client.post(
            reverse("profile"),
            {
                "action": "upload_photo",
                "photo": SimpleUploadedFile(
                    "not-an-image.png",
                    b"not an image",
                    content_type="image/png",
                ),
            },
        )

        self.assertRedirects(response, reverse("profile"))
        self.profile.refresh_from_db()
        self.assertFalse(self.profile.photo)


class TeamManagementTests(TestCase):
    def setUp(self):
        self.captain = UserProfile.objects.create(
            username="captain.one",
            full_name="Captain One",
            email="captain@example.com",
            role="captain",
            sport="cricket",
        )
        self.player = UserProfile.objects.create(
            username="player.one",
            full_name="Player One",
            email="player@example.com",
            role="player",
            sport="cricket",
        )

    def set_profile_session(self, profile):
        session = self.client.session
        session["user_id"] = profile.id
        session.save()

    def test_captain_creates_team_and_is_added_as_member(self):
        self.set_profile_session(self.captain)

        response = self.client.post(
            reverse("teams"),
            {
                "name": "North Stars",
                "sport": "cricket",
                "description": "A local cricket team",
                "location": "Kalol",
            },
        )

        team = Team.objects.get(name="North Stars")
        self.assertRedirects(response, reverse("team_detail", args=[team.id]))
        captain_membership = TeamMembership.objects.get(team=team, player=self.captain)
        self.assertEqual(captain_membership.status, "approved")

    def test_captain_can_edit_team_details(self):
        team = Team.objects.create(
            name="North Stars",
            sport="cricket",
            captain=self.captain,
        )
        self.set_profile_session(self.captain)

        response = self.client.post(
            reverse("team_detail", args=[team.id]),
            {
                "action": "update_team",
                "name": "North Stars",
                "sport": "cricket",
                "location": "Kalol",
                "coach_name": "Coach Example",
                "description": "Updated team description",
            },
        )

        self.assertRedirects(response, reverse("team_detail", args=[team.id]))
        team.refresh_from_db()
        self.assertEqual(team.location, "Kalol")
        self.assertEqual(team.coach_name, "Coach Example")
        self.assertEqual(team.description, "Updated team description")

    def test_player_request_needs_captain_approval(self):
        team = Team.objects.create(
            name="North Stars",
            sport="cricket",
            captain=self.captain,
        )
        TeamMembership.objects.create(team=team, player=self.captain, status="approved")
        self.set_profile_session(self.player)

        response = self.client.post(
            reverse("team_detail", args=[team.id]),
            {"action": "request_join"},
        )
        membership = TeamMembership.objects.get(team=team, player=self.player)
        self.assertRedirects(response, reverse("team_detail", args=[team.id]))
        self.assertEqual(membership.status, "pending")

        self.set_profile_session(self.captain)
        response = self.client.post(
            reverse("team_detail", args=[team.id]),
            {"action": "approve", "membership_id": membership.id},
        )
        membership.refresh_from_db()
        self.assertRedirects(response, reverse("team_detail", args=[team.id]))
        self.assertEqual(membership.status, "approved")

    def test_captain_can_view_player_details_before_and_after_approval(self):
        team = Team.objects.create(
            name="North Stars",
            sport="cricket",
            captain=self.captain,
        )
        TeamMembership.objects.create(team=team, player=self.captain, status="approved")
        self.player.phone = "5551234567"
        self.player.position = "Opening batter"
        self.player.date_of_birth = "2001-04-15"
        self.player.save(update_fields=["phone", "position", "date_of_birth"])
        membership = TeamMembership.objects.create(
            team=team,
            player=self.player,
            status="pending",
        )
        self.set_profile_session(self.captain)

        pending_response = self.client.get(reverse("team_detail", args=[team.id]))

        self.assertContains(pending_response, "data-open-player-profile=\"pending-player-")
        self.assertContains(pending_response, "Join request")
        self.assertContains(pending_response, "player@example.com")
        self.assertContains(pending_response, "5551234567")
        self.assertContains(pending_response, "Opening batter")
        self.assertContains(pending_response, "Apr 15, 2001")

        self.client.post(
            reverse("team_detail", args=[team.id]),
            {"action": "approve", "membership_id": membership.id},
        )
        approved_response = self.client.get(reverse("team_detail", args=[team.id]))

        self.assertContains(approved_response, "data-open-player-profile=\"approved-player-")
        self.assertContains(approved_response, "player@example.com")
        self.assertContains(approved_response, "5551234567")
        self.assertContains(approved_response, "Opening batter")

    def test_player_contact_details_are_hidden_from_non_captain_visitors(self):
        team = Team.objects.create(
            name="North Stars",
            sport="cricket",
            captain=self.captain,
        )
        TeamMembership.objects.create(team=team, player=self.captain, status="approved")
        self.player.phone = "5551234567"
        self.player.save(update_fields=["phone"])
        TeamMembership.objects.create(team=team, player=self.player, status="approved")
        self.set_profile_session(self.player)

        response = self.client.get(reverse("team_detail", args=[team.id]))

        self.assertContains(response, "Player One")
        self.assertNotContains(response, "player@example.com")
        self.assertNotContains(response, "5551234567")
        self.assertContains(response, "data-open-player-profile=\"approved-player-")
        self.assertNotContains(response, "Date of birth")

    def test_non_captain_cannot_approve_a_membership_request(self):
        team = Team.objects.create(
            name="North Stars",
            sport="cricket",
            captain=self.captain,
        )
        request = TeamMembership.objects.create(team=team, player=self.player)
        self.set_profile_session(self.player)

        self.client.post(
            reverse("team_detail", args=[team.id]),
            {"action": "approve", "membership_id": request.id},
        )

        request.refresh_from_db()
        self.assertEqual(request.status, "pending")

    def test_captain_can_assign_vice_captain_from_approved_players(self):
        team = Team.objects.create(
            name="North Stars",
            sport="cricket",
            captain=self.captain,
        )
        membership = TeamMembership.objects.create(
            team=team,
            player=self.player,
            status="approved",
        )
        self.set_profile_session(self.captain)

        self.client.post(
            reverse("team_detail", args=[team.id]),
            {"action": "set_vice_captain", "membership_id": membership.id},
        )

        team.refresh_from_db()
        self.assertEqual(team.vice_captain_id, self.player.id)

    def test_player_team_profile_and_tournaments_are_available_to_visitors(self):
        team = Team.objects.create(
            name="North Stars",
            sport="cricket",
            captain=self.captain,
        )
        tournament = Tournament.objects.create(
            name="Local Cup",
            sport="cricket",
            organizer=self.captain,
            start_date="2027-01-10",
            end_date="2027-01-12",
            registration_deadline="2026-01-05",
        )

        self.assertEqual(self.client.get(reverse("teams")).status_code, 200)
        self.assertEqual(self.client.get(reverse("team_detail", args=[team.id])).status_code, 200)
        tournament_list_response = self.client.get(reverse("tournament_list"))
        self.assertEqual(tournament_list_response.status_code, 200)
        self.assertContains(tournament_list_response, "Tournament calendar")
        self.assertNotContains(tournament_list_response, "TOURNAMENT OPERATIONS")
        tournament_detail_response = self.client.get(reverse("tournament_detail", args=[tournament.id]))
        self.assertEqual(tournament_detail_response.status_code, 200)
        self.assertContains(tournament_detail_response, "Contact Info")
        self.assertNotContains(tournament_detail_response, "TOURNAMENT OPERATIONS")

    def test_tournament_directory_filters_multisport_events_by_sport(self):
        tournament = Tournament.objects.create(
            name="Multi Sport Open",
            sport="cricket",
            tournament_type="multi_sport",
            sports=["cricket", "volleyball"],
            organizer=self.captain,
            start_date="2027-01-10",
            end_date="2027-01-12",
            registration_deadline="2027-01-05",
        )
        Tournament.objects.create(
            name="Tennis Open",
            sport="tennis",
            organizer=self.captain,
            start_date="2027-01-10",
            end_date="2027-01-12",
            registration_deadline="2027-01-05",
        )

        response = self.client.get(reverse("tournament_list"), {"sport": "volleyball"})

        self.assertContains(response, tournament.name)
        self.assertNotContains(response, "Tennis Open")

    def test_captain_can_request_tournament_spot_from_tournament_directory(self):
        open_tournament = Tournament.objects.create(
            name="Open Team Cup",
            sport="cricket",
            organizer=self.captain,
            start_date="2027-01-10",
            end_date="2027-01-12",
            registration_deadline="2027-01-05",
            max_teams=4,
        )
        full_tournament = Tournament.objects.create(
            name="Full Team Cup",
            sport="cricket",
            organizer=self.captain,
            start_date="2027-02-10",
            end_date="2027-02-12",
            registration_deadline="2027-02-05",
            max_teams=1,
        )
        other_captain = UserProfile.objects.create(
            username="directory.other.captain",
            full_name="Directory Other Captain",
            email="directory-other-captain@example.com",
            role="captain",
            sport="cricket",
        )
        other_team = Team.objects.create(
            name="Directory Other Team",
            sport="cricket",
            captain=other_captain,
        )
        TournamentRegistration.objects.create(
            tournament=full_tournament,
            team=other_team,
            status="pending",
        )
        captain_team = Team.objects.create(
            name="Captain Registered Team",
            sport="cricket",
            captain=self.captain,
        )
        TournamentRegistration.objects.create(
            tournament=open_tournament,
            team=captain_team,
            status="approved",
        )
        self.set_profile_session(self.captain)

        response = self.client.get(reverse("tournament_list"))

        self.assertContains(response, "Your team is already registered")
        self.assertNotContains(
            response,
            f'href="{reverse("register_team", args=[open_tournament.id])}"',
        )
        self.assertNotContains(response, "Request tournament spot")
        self.assertContains(response, "Tournament is full")
        self.assertNotContains(
            response,
            f'href="{reverse("register_team", args=[full_tournament.id])}"',
        )

        fresh_tournament = Tournament.objects.create(
            name="Another Open Cup",
            sport="cricket",
            organizer=self.captain,
            start_date="2027-03-10",
            end_date="2027-03-12",
            registration_deadline="2027-03-05",
            max_teams=4,
        )
        response = self.client.get(reverse("tournament_list"))
        self.assertContains(
            response,
            f'href="{reverse("register_team", args=[fresh_tournament.id])}"',
        )
        self.assertContains(response, "Request tournament spot")

    def test_captain_cannot_change_team_sport_while_players_are_approved(self):
        team = Team.objects.create(
            name="North Stars",
            sport="cricket",
            captain=self.captain,
        )
        TeamMembership.objects.create(team=team, player=self.player, status="approved")
        self.assertTrue(
            team.memberships.filter(status="approved")
            .exclude(player_id=team.captain_id)
            .exists()
        )
        self.set_profile_session(self.captain)

        response = self.client.post(
            reverse("team_detail", args=[team.id]),
            {
                "action": "update_team",
                "name": "North Stars",
                "sport": "football",
                "location": "",
                "coach_name": "",
                "description": "",
            },
        )

        team.refresh_from_db()
        self.assertEqual(team.sport, "cricket")
        self.assertEqual(response.status_code, 200, response.get("Location"))
        self.assertContains(response, "Remove approved players before changing the team&#x27;s sport.")

    def test_player_with_different_sport_cannot_request_team_membership(self):
        team = Team.objects.create(
            name="North Stars",
            sport="cricket",
            captain=self.captain,
        )
        self.player.sport = "football"
        self.player.save(update_fields=["sport"])
        self.set_profile_session(self.player)

        self.client.post(
            reverse("team_detail", args=[team.id]),
            {"action": "request_join"},
        )

        self.assertFalse(
            TeamMembership.objects.filter(team=team, player=self.player).exists()
        )


class CompetitionWorkflowTests(TestCase):
    def setUp(self):
        self.organizer = UserProfile.objects.create(
            username="organizer.one",
            full_name="Organizer One",
            email="organizer@example.com",
            role="organizer",
        )
        self.captain = UserProfile.objects.create(
            username="captain.one",
            full_name="Captain One",
            email="captain@example.com",
            role="captain",
            sport="football",
        )
        self.team = Team.objects.create(
            name="City United",
            sport="football",
            captain=self.captain,
        )
        TeamMembership.objects.create(
            team=self.team,
            player=self.captain,
            status="approved",
        )
        self.tournament = Tournament.objects.create(
            name="City Cup",
            sport="football",
            organizer=self.organizer,
            start_date="2027-04-10",
            end_date="2027-04-12",
            registration_deadline="2027-04-01",
            max_teams=4,
            sport_settings={"football": {"max_squad_size": 1}},
        )

    def set_profile_session(self, profile):
        session = self.client.session
        session["user_id"] = profile.id
        session.save()

    def test_home_match_card_shows_live_match_using_existing_layout(self):
        away_captain = UserProfile.objects.create(
            username="captain.live.away",
            full_name="Live Away Captain",
            email="live.away@example.com",
            role="captain",
            sport="football",
        )
        away_team = Team.objects.create(
            name="Riverside FC",
            sport="football",
            captain=away_captain,
        )
        Match.objects.create(
            tournament=self.tournament,
            home_team=self.team,
            away_team=away_team,
            sport="football",
            scheduled_at=timezone.now(),
            status="live",
            home_score=2,
            away_score=1,
        )

        response = self.client.get(reverse("home"))

        self.assertContains(response, "LIVE MATCH")
        self.assertContains(response, "City United")
        self.assertContains(response, "Riverside FC")
        self.assertContains(response, "2 - 1")
        self.assertContains(response, "VIEW LIVE MATCH")
        self.assertContains(response, "NEXT MATCH")
        self.assertNotContains(response, "LAST MATCH")

    def test_completed_football_match_shows_winner_and_triggers_celebration(self):
        away_captain = UserProfile.objects.create(
            username="captain.result.away",
            full_name="Away Captain",
            email="result.away@example.com",
            role="captain",
            sport="football",
        )
        away_team = Team.objects.create(
            name="Riverside FC",
            sport="football",
            captain=away_captain,
        )
        match = Match.objects.create(
            tournament=self.tournament,
            home_team=self.team,
            away_team=away_team,
            sport="football",
            scheduled_at=timezone.now(),
            status="completed",
            home_score=2,
            away_score=1,
        )

        match_page = self.client.get(reverse("match_detail", args=[match.id]))

        self.assertContains(match_page, "City United wins!")
        self.assertContains(match_page, 'data-match-winner="true"')
        self.assertContains(match_page, "football-match-winner-badge")
        self.assertContains(match_page, "/static/js/match-celebration.js")

        match.away_score = match.home_score
        match.save(update_fields=["away_score"])
        draw_page = self.client.get(reverse("match_detail", args=[match.id]))
        self.assertContains(draw_page, "Match drawn")
        self.assertContains(draw_page, 'data-match-winner="false"')

    def test_home_match_cards_show_recent_and_upcoming_fixtures(self):
        away_captain = UserProfile.objects.create(
            username="captain.fixtures.away",
            full_name="Fixture Away Captain",
            email="fixtures.away@example.com",
            role="captain",
            sport="football",
        )
        away_team = Team.objects.create(
            name="Riverside FC",
            sport="football",
            captain=away_captain,
        )
        now = timezone.now()
        Match.objects.create(
            tournament=self.tournament,
            home_team=self.team,
            away_team=away_team,
            sport="football",
            scheduled_at=now - timedelta(days=1),
            status="completed",
            home_score=3,
            away_score=1,
        )
        for days_ahead in (1, 2):
            Match.objects.create(
                tournament=self.tournament,
                home_team=self.team,
                away_team=away_team,
                sport="football",
                scheduled_at=now + timedelta(days=days_ahead),
                status="scheduled",
            )
        Match.objects.create(
            tournament=self.tournament,
            home_team=self.team,
            away_team=away_team,
            sport="football",
            scheduled_at=now - timedelta(days=2),
            status="scheduled",
        )

        response = self.client.get(reverse("home"))

        self.assertContains(response, "LAST MATCH")
        self.assertContains(response, "3 - 1")
        self.assertContains(response, "NEXT MATCH")
        self.assertContains(response, "UPCOMING MATCH")
        self.assertContains(response, "Riverside FC")
        self.assertContains(response, "ALL UPCOMING")
        self.assertContains(response, "?status=scheduled")
        upcoming_response = self.client.get(
            reverse("match_list"),
            {"status": "scheduled"},
        )
        self.assertEqual(len(upcoming_response.context["matches"]), 2)

    @patch("setup.models.timezone.localdate", return_value=date(2026, 11, 25))
    def test_past_tournament_is_shown_closed_and_rejects_registration(self, _today):
        tournament = Tournament.objects.create(
            name="Laliga",
            sport="cricket",
            organizer=self.organizer,
            start_date="2026-11-07",
            end_date="2026-11-14",
            registration_deadline="2026-11-05",
        )
        self.set_profile_session(self.captain)

        directory_response = self.client.get(
            reverse("tournament_list"),
            {"sport": "cricket"},
        )
        detail_response = self.client.get(
            reverse("tournament_detail", args=[tournament.id])
        )
        registration_response = self.client.post(
            reverse("register_team", args=[tournament.id]),
            {"team_option": "existing", "team": self.team.id},
            follow=True,
        )

        self.assertContains(directory_response, "Closed registration")
        self.assertNotContains(directory_response, "Open registration")
        self.assertContains(detail_response, "Closed registration")
        self.assertContains(registration_response, "Team registration is closed")
        self.assertFalse(
            TournamentRegistration.objects.filter(tournament=tournament).exists()
        )

    def test_organizer_registration_badge_counts_unread_and_clears_on_inbox_visit(self):
        notification = Notification.objects.create(
            recipient=self.organizer,
            message="A captain requested a tournament place.",
            url="/organizer/registrations/",
        )
        self.set_profile_session(self.organizer)

        dashboard = self.client.get(reverse("organizer_dashboard"))
        self.assertContains(dashboard, 'class="organizer-nav-unread"')
        self.assertContains(dashboard, ">1</span>")
        notification.refresh_from_db()
        self.assertFalse(notification.is_read)

        inbox = self.client.get(reverse("organizer_registrations"))
        self.assertNotContains(inbox, 'class="organizer-nav-unread"')
        notification.refresh_from_db()
        self.assertTrue(notification.is_read)

    def test_main_navigation_shows_unread_notification_count_until_notifications_are_opened(self):
        notification = Notification.objects.create(
            recipient=self.captain,
            message="Your team registration was approved.",
            url="/my-registrations/",
        )
        self.set_profile_session(self.captain)

        profile_page = self.client.get(reverse("profile"))
        self.assertContains(profile_page, 'class="site-nav-unread"')
        self.assertContains(profile_page, "Notifications")
        self.assertContains(profile_page, ">1</span>")

        notifications_page = self.client.get(reverse("notifications"))
        self.assertContains(notifications_page, notification.message)
        notification.refresh_from_db()
        self.assertTrue(notification.is_read)
        self.assertNotContains(notifications_page, 'class="site-nav-unread"')

    def test_organizer_dashboard_lists_every_reviewed_registration(self):
        for index in range(7):
            team = Team.objects.create(
                name=f"Reviewed Team {index}",
                sport="football",
                captain=self.captain,
            )
            TournamentRegistration.objects.create(
                tournament=self.tournament,
                team=team,
                status="withdrawn" if index == 0 else "rejected",
            )
        self.set_profile_session(self.organizer)

        dashboard = self.client.get(reverse("organizer_dashboard"))

        self.assertContains(dashboard, "0 pending")
        self.assertContains(dashboard, "All other requests")
        self.assertContains(dashboard, "7 reviewed")
        for index in range(7):
            self.assertContains(dashboard, f"Reviewed Team {index}")

    def test_captain_registers_and_organizer_approves_team(self):
        self.set_profile_session(self.captain)
        response = self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {"team_option": "existing", "team": self.team.id},
        )
        self.assertRedirects(response, reverse("my_registrations"))
        registration = TournamentRegistration.objects.get(
            tournament=self.tournament,
            team=self.team,
        )
        self.assertEqual(registration.status, "pending")
        self.assertEqual(registration.registered_by, self.captain)

        self.set_profile_session(self.captain)
        pending_tournament_response = self.client.get(
            reverse("tournament_detail", args=[self.tournament.id])
        )
        self.assertContains(
            pending_tournament_response,
            "Awaiting organizer approval — your team is not participating yet.",
        )
        self.assertContains(pending_tournament_response, "Request tournament spot")
        self.assertNotContains(pending_tournament_response, "Participating teams")

        self.set_profile_session(self.organizer)
        response = self.client.post(
            reverse("organizer_registrations"),
            {
                "action": "approve",
                "registration_id": registration.id,
            },
        )
        registration.refresh_from_db()
        self.assertEqual(registration.status, "approved")
        self.assertEqual(response.status_code, 302)

        self.set_profile_session(self.captain)
        response = self.client.get(reverse("my_registrations"))
        self.assertContains(response, "Approved")
        tournament_response = self.client.get(
            reverse("tournament_detail", args=[self.tournament.id])
        )
        self.assertContains(tournament_response, "Participating teams")
        self.assertContains(tournament_response, "Approved — your team has joined this tournament.")
        self.assertContains(tournament_response, "Your team request has been approved.")
        self.assertContains(tournament_response, "Your team is registered for this tournament.")
        self.assertNotContains(tournament_response, "Request tournament spot")
        self.assertContains(tournament_response, self.team.name)
        another_team = Team.objects.create(
            name="City United Second Team",
            sport="football",
            captain=self.captain,
        )
        TeamMembership.objects.create(
            team=another_team,
            player=self.captain,
            status="approved",
        )
        duplicate_request = self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {"team_option": "existing", "team": another_team.id},
            follow=True,
        )
        self.assertContains(duplicate_request, "Your team is already approved for this tournament.")
        self.assertEqual(
            TournamentRegistration.objects.filter(tournament=self.tournament).count(),
            1,
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.captain,
                message__contains="was approved",
            ).exists()
        )

    def test_logged_out_and_player_cannot_register_teams(self):
        response = self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {"team_option": "existing", "team": self.team.id},
        )
        self.assertRedirects(response, reverse("login"))
        self.assertFalse(TournamentRegistration.objects.exists())

        player = UserProfile.objects.create(
            username="player.attempt",
            full_name="Player Attempt",
            email="player-attempt@example.com",
            role="player",
        )
        self.set_profile_session(player)
        response = self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {"team_option": "existing", "team": self.team.id},
            follow=True,
        )
        self.assertContains(response, "Only team captains can register teams.")
        self.assertFalse(TournamentRegistration.objects.exists())

    def test_registration_rejects_wrong_sport_and_respects_closed_and_full(self):
        self.set_profile_session(self.captain)
        wrong_sport_team = Team.objects.create(
            name="Cricket XI",
            sport="cricket",
            captain=self.captain,
        )
        response = self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {"team_option": "existing", "team": wrong_sport_team.id},
            follow=True,
        )
        self.assertFalse(TournamentRegistration.objects.exists())

        self.tournament.registration_deadline = "2026-01-01"
        self.tournament.save(update_fields=["registration_deadline"])
        response = self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {"team_option": "existing", "team": self.team.id},
            follow=True,
        )
        self.assertContains(response, "Team registration is closed")
        self.assertFalse(TournamentRegistration.objects.exists())
        self.tournament.registration_status = "closed"
        self.tournament.save(update_fields=["registration_status"])
        response = self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {"team_option": "existing", "team": self.team.id},
            follow=True,
        )
        self.assertContains(response, "Team registration is closed")

        self.tournament.registration_status = "open"
        self.tournament.registration_deadline = "2027-04-01"
        self.tournament.max_teams = 1
        other_captain = UserProfile.objects.create(
            username="other.captain",
            full_name="Other Captain",
            email="other-captain@example.com",
            role="captain",
            sport="football",
        )
        other_team = Team.objects.create(
            name="Other Football Team",
            sport="football",
            captain=other_captain,
        )
        TournamentRegistration.objects.create(
            tournament=self.tournament,
            team=other_team,
            status="pending",
        )
        self.tournament.save(
            update_fields=["registration_status", "registration_deadline", "max_teams"]
        )
        response = self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {"team_option": "existing", "team": self.team.id},
            follow=True,
        )
        self.assertContains(response, "This tournament has reached its team limit.")
        self.assertEqual(TournamentRegistration.objects.count(), 1)

    def test_registration_can_be_withdrawn_and_resubmitted(self):
        self.set_profile_session(self.captain)
        self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {"team_option": "existing", "team": self.team.id},
        )
        registration = TournamentRegistration.objects.get(
            tournament=self.tournament,
            team=self.team,
        )
        self.client.post(
            reverse("my_registrations"),
            {"action": "withdraw", "registration_id": registration.id},
        )
        registration.refresh_from_db()
        self.assertEqual(registration.status, "pending")
        self.assertEqual(registration.withdrawal_request_status, "requested")
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.organizer,
                message__contains="requested to withdraw",
            ).exists()
        )
        self.set_profile_session(self.organizer)
        organizer_page = self.client.get(reverse("organizer_registrations"))
        self.assertContains(organizer_page, "Withdrawal requests")
        self.assertContains(organizer_page, "Captain requested to withdraw")
        dashboard = self.client.get(reverse("organizer_dashboard"))
        self.assertContains(dashboard, "Captain withdrawal requests")
        self.assertContains(dashboard, "Review refund")
        self.assertNotContains(dashboard, "Accept team")
        self.set_profile_session(self.organizer)
        response = self.client.post(
            reverse("organizer_registrations"),
            {
                "action": "decline_withdrawal",
                "registration_id": registration.id,
            },
            follow=True,
        )
        self.assertContains(response, "was declined")
        registration.refresh_from_db()
        self.assertEqual(registration.status, "pending")
        self.assertEqual(registration.withdrawal_request_status, "declined")
        self.set_profile_session(self.captain)
        self.client.post(
            reverse("my_registrations"),
            {"action": "withdraw", "registration_id": registration.id},
        )
        registration.refresh_from_db()
        self.assertEqual(registration.withdrawal_request_status, "requested")
        self.set_profile_session(self.organizer)
        response = self.client.post(
            reverse("organizer_registrations"),
            {
                "action": "approve_withdrawal",
                "registration_id": registration.id,
            },
            follow=True,
        )
        self.assertContains(response, "was withdrawn as requested")
        registration.refresh_from_db()
        self.assertEqual(registration.status, "withdrawn")
        self.assertEqual(registration.withdrawal_request_status, "")
        self.set_profile_session(self.captain)
        self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {"team_option": "existing", "team": self.team.id},
        )
        registration.refresh_from_db()
        self.assertEqual(registration.status, "pending")
        self.assertEqual(registration.withdrawal_request_status, "")

    @override_settings(REGISTRATION_PAYMENT_MODE="razorpay")
    def test_organizer_approving_paid_withdrawal_refunds_payment(self):
        registration = TournamentRegistration.objects.create(
            tournament=self.tournament,
            team=self.team,
            registered_by=self.captain,
            status="approved",
            payment_status="paid",
            withdrawal_request_status="requested",
        )
        payment = RegistrationPayment.objects.create(
            registration=registration,
            provider_order_id="order_withdrawal_123",
            provider_payment_id="pay_withdrawal_456",
            amount="250.00",
            status="paid",
        )
        self.tournament.registration_fee = 250
        self.tournament.save(update_fields=["registration_fee"])
        self.set_profile_session(self.organizer)

        with patch("setup.competition_views.refund_registration_payment") as refund:
            response = self.client.post(
                reverse("organizer_registrations"),
                {
                    "action": "approve_withdrawal",
                    "registration_id": registration.id,
                },
                follow=True,
            )

        self.assertContains(response, "was withdrawn and the entry fee was refunded")
        payment.refresh_from_db()
        refund.assert_called_once_with(payment.provider_payment_id, payment.amount, payment.currency)
        registration.refresh_from_db()
        self.assertEqual(registration.status, "withdrawn")
        self.assertEqual(registration.payment_status, "refunded")
        self.assertEqual(payment.status, "refunded")

    def test_team_cannot_submit_a_duplicate_active_registration(self):
        self.set_profile_session(self.captain)
        registration = TournamentRegistration.objects.create(
            tournament=self.tournament,
            team=self.team,
            registered_by=self.captain,
            status="pending",
        )

        response = self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {"team_option": "existing", "team": self.team.id},
        )

        registration.refresh_from_db()
        self.assertEqual(registration.status, "pending")
        self.assertEqual(
            TournamentRegistration.objects.filter(
                tournament=self.tournament,
                team=self.team,
            ).count(),
            1,
        )
        self.assertContains(response, "Select a valid choice")

    def test_captain_cannot_create_a_team_during_registration(self):
        self.set_profile_session(self.captain)
        response = self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {
                "team_option": "new",
                "name": "New City Team",
                "sport": "football",
                "location": "City",
                "description": "New tournament squad",
            },
            follow=True,
        )

        self.assertContains(response, "This field is required")
        self.assertFalse(Team.objects.filter(name="New City Team").exists())

    def test_new_team_sport_must_be_included_in_tournament(self):
        self.set_profile_session(self.captain)
        response = self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {
                "team_option": "new",
                "name": "Wrong Sport Team",
                "sport": "cricket",
            },
            follow=True,
        )

        self.assertContains(response, "This field is required")
        self.assertFalse(Team.objects.filter(name="Wrong Sport Team").exists())

    def test_registration_enforces_configured_sport_squad_limit(self):
        player = UserProfile.objects.create(
            username="squad.player",
            full_name="Squad Player",
            email="squad-player@example.com",
            role="player",
            sport="football",
        )
        TeamMembership.objects.create(
            team=self.team,
            player=player,
            status="approved",
        )
        self.tournament.sport_settings = {
            "football": {"max_squad_size": 1, "rules": "Use standard rules."}
        }
        self.tournament.save(update_fields=["sport_settings"])
        self.set_profile_session(self.captain)

        response = self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {"team_option": "existing", "team": self.team.id},
            follow=True,
        )

        self.assertContains(response, "has 2 approved squad members")
        self.assertFalse(
            TournamentRegistration.objects.filter(
                tournament=self.tournament,
                team=self.team,
            ).exists()
        )

    def test_registration_requires_roster_to_match_organizer_team_size(self):
        self.tournament.sport_settings = {
            "football": {"max_squad_size": 2}
        }
        self.tournament.save(update_fields=["sport_settings"])
        self.set_profile_session(self.captain)

        response = self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {"team_option": "existing", "team": self.team.id},
            follow=True,
        )

        self.assertContains(response, "has 1 approved squad members")
        self.assertFalse(
            TournamentRegistration.objects.filter(
                tournament=self.tournament,
                team=self.team,
            ).exists()
        )

    def test_registration_succeeds_when_approved_roster_matches_team_size(self):
        player = UserProfile.objects.create(
            username="complete.squad.player",
            full_name="Complete Squad Player",
            email="complete-squad-player@example.com",
            role="player",
            sport="football",
        )
        TeamMembership.objects.create(
            team=self.team,
            player=player,
            status="approved",
        )
        self.tournament.sport_settings = {
            "football": {"max_squad_size": 2}
        }
        self.tournament.save(update_fields=["sport_settings"])
        self.set_profile_session(self.captain)

        response = self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {"team_option": "existing", "team": self.team.id},
        )

        self.assertRedirects(response, reverse("my_registrations"))
        self.assertTrue(
            TournamentRegistration.objects.filter(
                tournament=self.tournament,
                team=self.team,
                registered_by=self.captain,
            ).exists()
        )

    def test_registration_is_blocked_until_organizer_sets_team_size(self):
        self.tournament.sport_settings = {}
        self.tournament.save(update_fields=["sport_settings"])
        self.set_profile_session(self.captain)

        response = self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {"team_option": "existing", "team": self.team.id},
            follow=True,
        )

        self.assertContains(response, "organizer must set a required team size")
        self.assertFalse(TournamentRegistration.objects.exists())

    def test_fixtures_require_all_maximum_team_slots_to_be_registered(self):
        TournamentRegistration.objects.create(
            tournament=self.tournament,
            team=self.team,
            status="approved",
        )
        self.set_profile_session(self.organizer)

        page = self.client.get(reverse("tournament_detail", args=[self.tournament.id]))

        self.assertContains(page, "1 of 4 teams registered. Register all teams to unlock fixtures.")
        self.assertContains(page, "Manual match scheduling will unlock when all 4 teams are registered")
        self.assertContains(page, 'name="action" value="generate_fixtures"')
        self.assertContains(page, "disabled aria-disabled=\"true\"")
        self.assertNotContains(page, 'name="action" value="add_fixture"')

        response = self.client.post(
            reverse("tournament_detail", args=[self.tournament.id]),
            {"action": "generate_fixtures"},
            follow=True,
        )
        self.assertContains(response, "Register all 4 teams before generating fixtures.")
        self.assertEqual(self.tournament.matches.count(), 0)
        self.tournament.refresh_from_db()
        self.assertEqual(self.tournament.status, "registration")

        response = self.client.post(
            reverse("tournament_detail", args=[self.tournament.id]),
            {"action": "add_fixture"},
            follow=True,
        )
        self.assertContains(response, "Register all 4 teams before scheduling matches.")
        self.assertEqual(self.tournament.matches.count(), 0)

    def test_captain_cannot_register_another_captains_team(self):
        owner = UserProfile.objects.create(
            username="team.owner",
            full_name="Team Owner",
            email="team-owner@example.com",
            role="captain",
            sport="football",
        )
        another_team = Team.objects.create(
            name="Owner Team",
            sport="football",
            captain=owner,
        )
        self.set_profile_session(self.captain)
        response = self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {"team_option": "existing", "team": another_team.id},
            follow=True,
        )
        self.assertFalse(TournamentRegistration.objects.exists())
        self.assertContains(response, "Select a valid choice")

    def test_paid_registration_request_can_be_submitted_before_payment(self):
        self.tournament.registration_fee = 250
        self.tournament.save(update_fields=["registration_fee"])
        self.set_profile_session(self.captain)

        response = self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {"team_option": "existing", "team": self.team.id},
            follow=True,
        )

        self.assertRedirects(response, reverse("my_registrations"))
        registration = TournamentRegistration.objects.get(
            tournament=self.tournament,
            team=self.team,
        )
        self.assertEqual(registration.status, "pending")
        self.assertEqual(registration.payment_status, "unpaid")
        self.assertFalse(RegistrationPayment.objects.exists())
        self.assertTrue(Notification.objects.filter(recipient=self.organizer).exists())
        tournament_page = self.client.get(
            reverse("tournament_detail", args=[self.tournament.id])
        )
        self.assertContains(tournament_page, "You do not pay when sending the request")
        self.assertNotContains(
            tournament_page,
            "Secure online payment is required before the organizer can review",
        )
        self.set_profile_session(self.organizer)
        dashboard = self.client.get(reverse("organizer_dashboard"))
        self.assertContains(dashboard, "Team registration requests")
        self.assertContains(dashboard, "1 pending")
        self.assertContains(dashboard, self.team.name)
        self.assertContains(dashboard, "Accept team")
        self.assertContains(dashboard, "Reject team")
        self.assertLess(
            dashboard.content.find(b"Team registration requests"),
            dashboard.content.find(b"Tournament summary"),
        )
        registrations_page = self.client.get(reverse("organizer_registrations"))
        self.assertContains(registrations_page, "Requests awaiting your decision")
        self.assertContains(
            registrations_page,
            "Accepting a paid request lets the captain securely pay the entry fee.",
        )
        self.assertContains(registrations_page, self.team.name)
        self.assertContains(registrations_page, "Accept team")
        self.assertContains(registrations_page, "Reject team")

        rejected = self.client.post(
            reverse("organizer_registrations"),
            {"action": "reject", "registration_id": registration.id},
            follow=True,
        )
        self.assertContains(rejected, "Registration rejected")
        registration.refresh_from_db()
        self.assertEqual(registration.status, "rejected")
        dashboard = self.client.get(reverse("organizer_dashboard"))
        self.assertContains(dashboard, "All other requests")
        self.assertContains(dashboard, "Rejected")
        self.assertContains(dashboard, self.team.name)

        second_team = Team.objects.create(
            name="Second Request Team",
            sport="football",
            captain=self.captain,
        )
        TeamMembership.objects.create(
            team=second_team,
            player=self.captain,
            status="approved",
        )
        self.set_profile_session(self.captain)
        self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {"team_option": "existing", "team": second_team.id},
        )
        second_registration = TournamentRegistration.objects.get(team=second_team)
        self.set_profile_session(self.organizer)
        accepted = self.client.post(
            reverse("organizer_registrations"),
            {"action": "approve", "registration_id": second_registration.id},
            follow=True,
        )
        self.assertContains(accepted, "Registration approved")
        second_registration.refresh_from_db()
        self.assertEqual(second_registration.status, "approved")

    @override_settings(
        RAZORPAY_KEY_ID="rzp_test_public",
        RAZORPAY_KEY_SECRET="test_secret",
        REGISTRATION_PAYMENT_MODE="razorpay",
    )
    def test_organizer_approval_then_payment_completes_paid_registration(self):
        self.tournament.registration_fee = 250
        self.tournament.save(update_fields=["registration_fee"])
        self.set_profile_session(self.captain)

        response = self.client.post(
            reverse("register_team", args=[self.tournament.id]),
            {"team_option": "existing", "team": self.team.id},
        )

        registration = TournamentRegistration.objects.get(
            tournament=self.tournament,
            team=self.team,
        )
        self.assertRedirects(
            response,
            reverse("my_registrations"),
            fetch_redirect_response=False,
        )
        self.assertEqual(registration.status, "pending")
        self.assertEqual(registration.payment_status, "unpaid")
        self.set_profile_session(self.organizer)
        approval = self.client.post(
            reverse("organizer_dashboard"),
            {"registration_action": "approve", "registration_id": registration.id},
            follow=True,
        )
        self.assertContains(approval, "Registration approved")
        registration.refresh_from_db()
        self.assertEqual(registration.status, "approved")
        self.assertContains(
            self.client.get(reverse("organizer_dashboard")),
            "There are no pending requests to accept or reject",
        )

        self.set_profile_session(self.captain)
        captain_registrations = self.client.get(reverse("my_registrations"))
        self.assertContains(captain_registrations, "Pay online")
        self.assertContains(captain_registrations, "Pay by card")
        self.assertContains(captain_registrations, "request was approved")
        with patch(
            "setup.payments._razorpay_request",
            return_value={
                "id": "order_test_123",
                "amount": 25000,
                "currency": "INR",
            },
        ) as create_order:
            response = self.client.post(
                reverse("retry_registration_payment", args=[registration.id]),
            )
        self.assertRedirects(
            response,
            f"{reverse('registration_payment', args=[registration.id])}?method=online",
            fetch_redirect_response=False,
        )
        payment = RegistrationPayment.objects.get(registration=registration)
        self.assertEqual(create_order.call_args.args[1], "orders")
        checkout_page = self.client.get(
            reverse("registration_payment", args=[registration.id])
        )
        self.assertContains(checkout_page, "Secure payment powered by Razorpay")
        self.assertContains(checkout_page, "rzp_test_public")
        self.assertContains(checkout_page, "Continue to online checkout")
        self.assertContains(checkout_page, "choose an available payment method")
        card_checkout = self.client.post(
            reverse("retry_registration_payment", args=[registration.id]),
            {"payment_method": "card"},
        )
        self.assertRedirects(
            card_checkout,
            f"{reverse('registration_payment', args=[registration.id])}?method=card",
            fetch_redirect_response=False,
        )
        card_checkout_page = self.client.get(card_checkout.url)
        self.assertContains(card_checkout_page, "Continue to card checkout")
        self.assertContains(card_checkout_page, "card: true")
        self.assertContains(card_checkout_page, "upi: false")
        signature = hmac.new(
            b"test_secret",
            b"order_test_123|pay_test_456",
            hashlib.sha256,
        ).hexdigest()
        with patch(
            "setup.payments._razorpay_request",
            return_value={
                "order_id": "order_test_123",
                "amount": 25000,
                "currency": "INR",
                "status": "captured",
            },
        ):
            response = self.client.post(
                reverse("verify_registration_payment", args=[registration.id]),
                {
                    "razorpay_order_id": "order_test_123",
                    "razorpay_payment_id": "pay_test_456",
                    "razorpay_signature": signature,
                },
                follow=True,
            )

        registration.refresh_from_db()
        payment.refresh_from_db()
        self.assertContains(response, "Payment successful")
        self.assertEqual(registration.payment_status, "paid")
        self.assertEqual(registration.status, "approved")
        self.assertEqual(payment.status, "paid")
        self.assertEqual(payment.provider_payment_id, "pay_test_456")
        self.assertTrue(Notification.objects.filter(recipient=self.organizer).exists())

    @override_settings(
        REGISTRATION_PAYMENT_MODE="demo",
        DEMO_PAYMENT_PUBLIC_BASE_URL="http://sportsphere.test",
    )
    def test_demo_phone_payment_updates_captain_registration(self):
        registration = TournamentRegistration.objects.create(
            tournament=self.tournament,
            team=self.team,
            registered_by=self.captain,
            status="approved",
            payment_status="unpaid",
        )
        self.tournament.registration_fee = 250
        self.tournament.save(update_fields=["registration_fee"])
        self.set_profile_session(self.captain)

        with patch(
            "setup.payments._razorpay_request",
            side_effect=AssertionError("Demo mode must not contact Razorpay."),
        ):
            response = self.client.post(
                reverse("retry_registration_payment", args=[registration.id]),
            )
        self.assertRedirects(
            response,
            f"{reverse('registration_payment', args=[registration.id])}?method=online",
            fetch_redirect_response=False,
        )
        payment = RegistrationPayment.objects.get(registration=registration)
        self.assertTrue(payment.provider_order_id.startswith("demo_order_"))
        registrations_page = self.client.get(reverse("my_registrations"))
        self.assertContains(registrations_page, "Open demo QR payment")
        self.assertContains(registrations_page, "Pay by card")
        self.assertContains(registrations_page, "Card payment demo")
        self.assertContains(registrations_page, "data-card-number")
        self.assertContains(registrations_page, "checksum % 10")
        self.assertContains(registrations_page, "DEMO ONLY · NO REAL CHARGE")
        card_attempt = self.client.post(
            reverse("retry_registration_payment", args=[registration.id]),
            {"payment_method": "card"},
            follow=True,
        )
        self.assertContains(card_attempt, "Complete the demo card validation")
        self.assertEqual(
            RegistrationPayment.objects.filter(registration=registration).count(),
            1,
        )

        checkout_page = self.client.get(
            reverse("registration_payment", args=[registration.id])
        )
        self.assertContains(checkout_page, "DEMO PAYMENT — NO REAL MONEY")
        self.assertContains(checkout_page, "Scan the QR code with your phone camera")
        self.assertContains(checkout_page, "data:image/png;base64,")
        self.assertEqual(
            checkout_page.context["checkout_data"]["phone_payment_url"].split("/")[2],
            "sportsphere.test",
        )
        payment_token = checkout_page.context["checkout_data"]["phone_payment_url"].rstrip("/").split("/")[-1]
        phone_url = reverse("demo_registration_payment", args=[payment_token])

        csrf_client = Client(enforce_csrf_checks=True)
        phone_page = csrf_client.get(phone_url)
        self.assertContains(phone_page, "Sportsphere demo checkout")
        self.assertContains(phone_page, "This does not open Google Pay or transfer money")
        self.assertContains(phone_page, 'placeholder="Enter ₹250.00"')
        self.assertIn("csrftoken", csrf_client.cookies)
        csrf_token_match = re.search(
            rb'name="csrfmiddlewaretoken" value="([^"]+)"',
            phone_page.content,
        )
        self.assertIsNotNone(csrf_token_match)
        csrf_token = csrf_token_match.group(1).decode("ascii")
        invalid_amount = csrf_client.post(
            phone_url,
            {"amount": "249", "csrfmiddlewaretoken": csrf_token},
        )
        self.assertEqual(invalid_amount.status_code, 400)
        registration.refresh_from_db()
        self.assertEqual(registration.payment_status, "unpaid")

        with patch(
            "setup.payments._razorpay_request",
            side_effect=AssertionError("Demo payment settlement must not contact Razorpay."),
        ):
            completed = csrf_client.post(
                phone_url,
                {"amount": "250.00", "csrfmiddlewaretoken": csrf_token},
            )
        self.assertContains(completed, "Demo payment complete. No money was transferred.")
        registration.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(registration.payment_status, "paid")
        self.assertEqual(payment.status, "paid")
        self.assertTrue(payment.provider_payment_id.startswith("demo_pay_"))

        status_response = self.client.get(
            reverse("demo_registration_payment_status", args=[payment.id])
        )
        self.assertEqual(status_response.json(), {
            "payment_status": "paid",
            "registration_status": "paid",
        })
        self.assertTrue(Notification.objects.filter(recipient=self.organizer).exists())

    @override_settings(REGISTRATION_PAYMENT_MODE="demo")
    def test_demo_card_checkout_confirms_payment_without_sending_card_details(self):
        registration = TournamentRegistration.objects.create(
            tournament=self.tournament,
            team=self.team,
            registered_by=self.captain,
            status="approved",
            payment_status="unpaid",
        )
        self.tournament.registration_fee = 250
        self.tournament.save(update_fields=["registration_fee"])
        self.set_profile_session(self.captain)

        page = self.client.get(reverse("my_registrations"))
        self.assertContains(page, "Card payment demo")
        self.assertContains(page, "DEMO ONLY · NO REAL CHARGE")
        self.assertContains(page, "checksum % 10")
        self.assertContains(page, "expiryValid")
        self.assertContains(page, 'type="text" inputmode="numeric" autocomplete="off" placeholder="1234 5678 9012 3456"')
        self.assertContains(page, 'placeholder="MM/YY"')
        self.assertContains(page, 'type="password" inputmode="numeric" autocomplete="off" placeholder="CVC"')
        self.assertContains(page, "-webkit-text-fill-color:#182033!important")
        self.assertContains(page, 'data-card-result hidden role="status"')
        self.assertContains(page, "demo-card-check")
        self.assertContains(page, 'headers: { "X-Requested-With": "XMLHttpRequest" }')

        with patch(
            "setup.payments._razorpay_request",
            side_effect=AssertionError("Demo card payment must not contact Razorpay."),
        ):
            response = self.client.post(
                reverse("retry_registration_payment", args=[registration.id]),
                {"payment_method": "card", "demo_card_validated": "1"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "paid")
        self.assertIn("No money was transferred", response.json()["message"])
        self.assertEqual(
            set(response.wsgi_request.POST.keys()),
            {"payment_method", "demo_card_validated"},
        )
        registration.refresh_from_db()
        payment = RegistrationPayment.objects.get(registration=registration)
        self.assertEqual(registration.payment_status, "paid")
        self.assertEqual(payment.status, "paid")
        self.assertTrue(payment.provider_payment_id.startswith("demo_pay_"))
        RegistrationPayment.objects.create(
            registration=registration,
            provider_order_id="demo_order_duplicate",
            provider_payment_id="demo_pay_duplicate",
            amount=250,
            status="paid",
        )
        self.set_profile_session(self.organizer)
        organizer_page = self.client.get(reverse("organizer_registrations"))
        self.assertContains(organizer_page, "Demo payment · no money was transferred")
        self.assertEqual(
            organizer_page.content.count(b"Demo payment \xc2\xb7 no money was transferred"),
            1,
        )

    @override_settings(RAZORPAY_WEBHOOK_SECRET="webhook_test_secret")
    def test_signed_payment_webhook_confirms_registration_and_rejects_bad_signatures(self):
        registration = TournamentRegistration.objects.create(
            tournament=self.tournament,
            team=self.team,
            registered_by=self.captain,
            status="approved",
            payment_status="unpaid",
        )
        payment = RegistrationPayment.objects.create(
            registration=registration,
            provider_order_id="order_webhook_123",
            amount=250,
        )
        body = json.dumps({
            "event": "payment.captured",
            "payload": {
                "payment": {
                    "entity": {
                        "id": "pay_webhook_456",
                        "order_id": payment.provider_order_id,
                        "amount": 25000,
                        "currency": "INR",
                        "status": "captured",
                    }
                }
            },
        }).encode("utf-8")
        signature = hmac.new(
            b"webhook_test_secret",
            body,
            hashlib.sha256,
        ).hexdigest()

        rejected = self.client.post(
            reverse("razorpay_webhook"),
            data=body,
            content_type="application/json",
            HTTP_X_RAZORPAY_SIGNATURE="invalid",
        )
        self.assertEqual(rejected.status_code, 400)
        registration.refresh_from_db()
        self.assertEqual(registration.payment_status, "unpaid")

        response = self.client.post(
            reverse("razorpay_webhook"),
            data=body,
            content_type="application/json",
            HTTP_X_RAZORPAY_SIGNATURE=signature,
        )

        registration.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(registration.payment_status, "paid")
        self.assertEqual(payment.status, "paid")
        self.assertEqual(payment.provider_payment_id, "pay_webhook_456")

    def test_only_tournament_organizer_can_approve_registrations(self):
        registration = TournamentRegistration.objects.create(
            tournament=self.tournament,
            team=self.team,
            status="pending",
        )
        other_organizer = UserProfile.objects.create(
            username="other.organizer",
            full_name="Other Organizer",
            email="other-organizer@example.com",
            role="organizer",
        )
        self.set_profile_session(other_organizer)

        response = self.client.post(
            reverse("organizer_registrations"),
            {"action": "approve", "registration_id": registration.id},
            follow=True,
        )

        registration.refresh_from_db()
        self.assertEqual(registration.status, "pending")
        self.assertContains(response, "That registration is not available to you.")

    def test_organizer_can_reject_registration_and_captain_sees_status(self):
        registration = TournamentRegistration.objects.create(
            tournament=self.tournament,
            team=self.team,
            registered_by=self.captain,
            status="pending",
        )
        self.set_profile_session(self.organizer)
        response = self.client.post(
            reverse("organizer_registrations"),
            {"action": "reject", "registration_id": registration.id},
        )
        self.assertEqual(response.status_code, 302)
        registration.refresh_from_db()
        self.assertEqual(registration.status, "rejected")

        self.set_profile_session(self.captain)
        response = self.client.get(reverse("my_registrations"))
        self.assertContains(response, "Rejected")

    def test_organizer_can_remove_approved_team_and_refund_registration(self):
        self.tournament.registration_fee = 250
        self.tournament.save(update_fields=["registration_fee"])
        registration = TournamentRegistration.objects.create(
            tournament=self.tournament,
            team=self.team,
            registered_by=self.captain,
            status="approved",
            payment_status="paid",
        )
        payment = RegistrationPayment.objects.create(
            registration=registration,
            provider_order_id="order_remove_123",
            provider_payment_id="pay_remove_456",
            amount=250,
            status="paid",
        )
        fixture = Match.objects.create(
            tournament=self.tournament,
            home_team=self.team,
            away_team=Team.objects.create(
                name="Removal Opponent",
                sport="football",
                captain=UserProfile.objects.create(
                    username="removal.opponent",
                    full_name="Removal Opponent",
                    email="removal-opponent@example.com",
                    role="captain",
                    sport="football",
                ),
            ),
            scheduled_at="2027-04-10T10:00:00Z",
        )
        self.set_profile_session(self.organizer)

        registrations_page = self.client.get(reverse("organizer_registrations"))
        detail_page = self.client.get(
            reverse("tournament_detail", args=[self.tournament.id])
        )
        self.assertContains(registrations_page, "Remove from tournament and refund")
        self.assertContains(detail_page, "Approved Teams")

        with patch("setup.competition_views.refund_registration_payment") as refund:
            response = self.client.post(
                reverse("remove_approved_registration", args=[registration.id]),
                follow=True,
            )

        registration.refresh_from_db()
        payment.refresh_from_db()
        fixture.refresh_from_db()
        self.assertContains(response, "was removed from City Cup")
        self.assertEqual(registration.status, "withdrawn")
        self.assertEqual(registration.payment_status, "refunded")
        self.assertEqual(payment.status, "refunded")
        self.assertEqual(fixture.status, "cancelled")
        self.assertTrue(Team.objects.filter(id=self.team.id).exists())
        self.assertTrue(TeamMembership.objects.filter(team=self.team).exists())
        refund.assert_called_once_with("pay_remove_456", payment.amount, "INR")
        self.assertTrue(Notification.objects.filter(recipient=self.captain).exists())
        self.set_profile_session(self.captain)
        captain_page = self.client.get(reverse("my_registrations"))
        self.assertContains(captain_page, "registration and refunded the entry fee")

    def test_organizer_removal_keeps_approved_registration_if_refund_fails(self):
        registration = TournamentRegistration.objects.create(
            tournament=self.tournament,
            team=self.team,
            status="approved",
            payment_status="paid",
        )
        payment = RegistrationPayment.objects.create(
            registration=registration,
            provider_order_id="order_remove_fail",
            provider_payment_id="pay_remove_fail",
            amount=250,
            status="paid",
        )
        self.set_profile_session(self.organizer)

        with patch(
            "setup.competition_views.refund_registration_payment",
            side_effect=PaymentGatewayError("Refund unavailable."),
        ):
            response = self.client.post(
                reverse("remove_approved_registration", args=[registration.id]),
                follow=True,
            )

        registration.refresh_from_db()
        payment.refresh_from_db()
        self.assertContains(response, "Refund unavailable.")
        self.assertEqual(registration.status, "approved")
        self.assertEqual(registration.payment_status, "paid")
        self.assertEqual(payment.status, "paid")

    def test_non_organizer_cannot_remove_approved_team(self):
        registration = TournamentRegistration.objects.create(
            tournament=self.tournament,
            team=self.team,
            status="approved",
        )
        self.set_profile_session(self.captain)

        response = self.client.post(
            reverse("remove_approved_registration", args=[registration.id]),
            follow=True,
        )

        registration.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(registration.status, "approved")

    def test_organizer_generates_round_robin_fixtures_after_approval(self):
        opponents = []
        for username in ("captain.two", "captain.three", "captain.four"):
            captain = UserProfile.objects.create(
                username=username,
                full_name=username,
                email=f"{username}@example.com",
                role="captain",
                sport="football",
            )
            team = Team.objects.create(name=username, sport="football", captain=captain)
            TeamMembership.objects.create(team=team, player=captain, status="approved")
            opponents.append(team)
        for team in [self.team, *opponents]:
            TournamentRegistration.objects.create(
                tournament=self.tournament,
                team=team,
                status="approved",
            )
        self.set_profile_session(self.organizer)

        response = self.client.post(
            reverse("tournament_detail", args=[self.tournament.id]),
            {"action": "generate_fixtures"},
        )

        self.assertRedirects(response, reverse("tournament_detail", args=[self.tournament.id]))
        self.assertEqual(self.tournament.matches.count(), 6)
        self.tournament.refresh_from_db()
        self.assertEqual(self.tournament.status, "in_progress")

    @patch("setup.competition_views.timezone.localdate", return_value=date(2027, 4, 11))
    def test_staff_allocation_only_lists_matches_scheduled_for_today(self, _today):
        opponent = UserProfile.objects.create(
            username="captain.today.opponent",
            full_name="Today Opponent",
            email="today-opponent@example.com",
            role="captain",
            sport="football",
        )
        away_team = Team.objects.create(
            name="Today Opponent",
            sport="football",
            captain=opponent,
        )
        today_match = Match.objects.create(
            tournament=self.tournament,
            home_team=self.team,
            away_team=away_team,
            scheduled_at=timezone.make_aware(
                datetime.combine(date(2027, 4, 11), time(hour=10))
            ),
        )
        future_match = Match.objects.create(
            tournament=self.tournament,
            home_team=self.team,
            away_team=away_team,
            scheduled_at=timezone.make_aware(
                datetime.combine(date(2027, 4, 12), time(hour=10))
            ),
        )
        self.set_profile_session(self.organizer)

        response = self.client.get(reverse("tournament_detail", args=[self.tournament.id]))

        self.assertEqual(
            list(response.context["staff_allocation_matches"].values_list("id", flat=True)),
            [today_match.id],
        )
        self.assertEqual(
            response.content.decode().count('value="assign_scoring_staff"'),
            1,
        )
        staff = UserProfile.objects.create(
            username="today.scoring.staff",
            full_name="Today Scoring Staff",
            email="today-scoring-staff@example.com",
            role="scoring_staff",
            scoring_staff_owner=self.organizer,
        )
        assignment_response = self.client.post(
            reverse("tournament_detail", args=[self.tournament.id]),
            {
                "action": "assign_scoring_staff",
                "match_id": future_match.id,
                "staff_id": staff.id,
            },
            follow=True,
        )
        self.assertContains(
            assignment_response,
            "Scoring staff can only be assigned to matches scheduled for today.",
        )
        self.assertFalse(MatchScorerAssignment.objects.filter(match=future_match).exists())

    @patch("setup.competition_views.timezone.localdate", return_value=date(2027, 4, 11))
    def test_staff_allocation_shows_no_fixtures_when_none_are_today(self, _today):
        opponent = UserProfile.objects.create(
            username="captain.future.opponent",
            full_name="Future Opponent",
            email="future-opponent@example.com",
            role="captain",
            sport="football",
        )
        away_team = Team.objects.create(
            name="Future Opponent",
            sport="football",
            captain=opponent,
        )
        Match.objects.create(
            tournament=self.tournament,
            home_team=self.team,
            away_team=away_team,
            scheduled_at=timezone.make_aware(
                datetime.combine(date(2027, 4, 12), time(hour=10))
            ),
        )
        self.set_profile_session(self.organizer)

        response = self.client.get(reverse("tournament_detail", args=[self.tournament.id]))

        self.assertFalse(response.context["staff_allocation_matches"].exists())
        self.assertContains(response, "No matches are scheduled for today.")
        self.assertNotContains(response, 'value="assign_scoring_staff"')

    def test_organizer_can_reschedule_fixture_only_within_tournament_dates(self):
        opponent = UserProfile.objects.create(
            username="captain.schedule.opponent",
            full_name="Schedule Opponent",
            email="schedule-opponent@example.com",
            role="captain",
            sport="football",
        )
        away_team = Team.objects.create(
            name="Schedule Opponent",
            sport="football",
            captain=opponent,
        )
        match = Match.objects.create(
            tournament=self.tournament,
            home_team=self.team,
            away_team=away_team,
            scheduled_at="2027-04-10T10:00:00Z",
        )
        self.set_profile_session(self.organizer)

        page = self.client.get(reverse("tournament_detail", args=[self.tournament.id]))
        self.assertContains(page, 'name="scheduled_at"')
        self.assertContains(page, 'min="2027-04-10T00:00"')
        self.assertContains(page, 'max="2027-04-12T23:59"')

        response = self.client.post(
            reverse("tournament_detail", args=[self.tournament.id]),
            {
                "action": "reschedule_fixture",
                "match_id": match.id,
                "scheduled_at": "2027-04-11T15:30",
            },
            follow=True,
        )

        self.assertContains(response, "Match date and time updated.")
        match.refresh_from_db()
        self.assertEqual(timezone.localtime(match.scheduled_at).date(), date(2027, 4, 11))
        self.assertEqual(timezone.localtime(match.scheduled_at).hour, 15)
        self.assertEqual(timezone.localtime(match.scheduled_at).minute, 30)

        response = self.client.post(
            reverse("tournament_detail", args=[self.tournament.id]),
            {
                "action": "reschedule_fixture",
                "match_id": match.id,
                "scheduled_at": "2027-04-13T10:00",
            },
            follow=True,
        )

        self.assertContains(response, "Match date must be between Apr 10, 2027 and Apr 12, 2027.")
        match.refresh_from_db()
        self.assertEqual(timezone.localtime(match.scheduled_at).date(), date(2027, 4, 11))

    def test_organizer_can_delete_an_individual_fixture(self):
        opponent = UserProfile.objects.create(
            username="captain.delete.opponent",
            full_name="Delete Opponent",
            email="delete-opponent@example.com",
            role="captain",
            sport="football",
        )
        away_team = Team.objects.create(
            name="Delete Opponent",
            sport="football",
            captain=opponent,
        )
        match = Match.objects.create(
            tournament=self.tournament,
            home_team=self.team,
            away_team=away_team,
            scheduled_at="2027-04-10T10:00:00Z",
        )
        event = MatchEvent.objects.create(
            match=match,
            event_type="Goal",
            description="Recorded goal",
        )
        self.tournament.status = "in_progress"
        self.tournament.save(update_fields=["status"])
        self.set_profile_session(self.captain)

        response = self.client.post(
            reverse("tournament_detail", args=[self.tournament.id]),
            {"action": "delete_fixture", "match_id": match.id},
        )
        self.assertTrue(Match.objects.filter(id=match.id).exists())
        self.set_profile_session(self.organizer)

        response = self.client.post(
            reverse("tournament_detail", args=[self.tournament.id]),
            {"action": "delete_fixture", "match_id": match.id},
            follow=True,
        )

        self.assertContains(response, "Deleted fixture:")
        self.assertFalse(Match.objects.filter(id=match.id).exists())
        self.assertEqual(self.tournament.matches.count(), 0)
        self.assertFalse(MatchEvent.objects.filter(id=event.id).exists())

    def test_completed_tournament_is_read_only_for_fixture_removal(self):
        opponent = UserProfile.objects.create(
            username="captain.fixture.opponent",
            full_name="Fixture Opponent",
            email="fixture.opponent@example.com",
            role="captain",
            sport="football",
        )
        away_team = Team.objects.create(
            name="Fixture Opponent",
            sport="football",
            captain=opponent,
        )
        match = Match.objects.create(
            tournament=self.tournament,
            home_team=self.team,
            away_team=away_team,
            scheduled_at="2027-04-10T10:00:00Z",
            status="completed",
        )
        event = MatchEvent.objects.create(
            match=match,
            event_type="goal",
            description="Goal",
        )
        statistic = PlayerStatistic.objects.create(
            player=self.captain,
            tournament=self.tournament,
            matches_played=1,
            wins=1,
        )
        self.tournament.status = "completed"
        self.tournament.save(update_fields=["status"])
        self.set_profile_session(self.organizer)

        detail_response = self.client.get(
            reverse("tournament_detail", args=[self.tournament.id])
        )
        self.assertNotContains(detail_response, "Remove all fixtures")
        self.assertNotContains(detail_response, 'value="remove_all_fixtures"')
        self.assertNotContains(detail_response, "Organizer Controls")

        response = self.client.post(
            reverse("tournament_detail", args=[self.tournament.id]),
            {"action": "remove_all_fixtures"},
        )

        self.assertRedirects(response, reverse("tournament_detail", args=[self.tournament.id]))
        self.assertTrue(Match.objects.filter(id=match.id).exists())
        self.assertTrue(MatchEvent.objects.filter(id=event.id).exists())
        self.assertTrue(PlayerStatistic.objects.filter(id=statistic.id).exists())
        self.tournament.refresh_from_db()
        self.assertEqual(self.tournament.status, "completed")

    def test_completed_tournament_archive_shows_leading_run_scorer_and_top_three_bowlers(self):
        home_captain = UserProfile.objects.create(
            username="archive.home.captain",
            full_name="Archive Player",
            email="archive.home@example.com",
            role="captain",
            sport="cricket",
        )
        away_captain = UserProfile.objects.create(
            username="archive.away.captain",
            full_name="Runner Up",
            email="archive.away@example.com",
            role="captain",
            sport="cricket",
        )
        bench_batter = UserProfile.objects.create(
            username="archive.bench.batter",
            full_name="Bench Batter",
            email="archive.bench@example.com",
            role="player",
            sport="cricket",
        )
        additional_batters = [
            UserProfile.objects.create(
                username=f"archive.batter.{number}",
                full_name=f"Batter {number}",
                email=f"archive.batter.{number}@example.com",
                role="player",
                sport="cricket",
            )
            for number in range(4, 7)
        ]
        second_bowler = UserProfile.objects.create(
            username="archive.second.bowler",
            full_name="Second Bowler",
            email="archive.second@example.com",
            role="player",
            sport="cricket",
        )
        third_bowler = UserProfile.objects.create(
            username="archive.third.bowler",
            full_name="Third Bowler",
            email="archive.third@example.com",
            role="player",
            sport="cricket",
        )
        fourth_bowler = UserProfile.objects.create(
            username="archive.fourth.bowler",
            full_name="Fourth Bowler",
            email="archive.fourth@example.com",
            role="player",
            sport="cricket",
        )
        home_team = Team.objects.create(
            name="Archive XI",
            sport="cricket",
            captain=home_captain,
        )
        away_team = Team.objects.create(
            name="Challengers",
            sport="cricket",
            captain=away_captain,
        )
        TeamMembership.objects.create(
            team=home_team,
            player=home_captain,
            status="approved",
        )
        tournament = Tournament.objects.create(
            name="Cricket Archive Cup",
            sport="cricket",
            organizer=self.organizer,
            start_date="2027-04-10",
            end_date="2027-04-12",
            registration_deadline="2027-04-01",
            registration_status="closed",
            status="completed",
        )
        Match.objects.create(
            tournament=tournament,
            home_team=home_team,
            away_team=away_team,
            sport="cricket",
            round_name="Final",
            scheduled_at=timezone.now(),
            status="completed",
            home_score=120,
            away_score=100,
            sport_state={
                "cricket": {
                    "batter_scores": {
                        str(home_captain.id): {"runs": 50},
                        str(away_captain.id): {"runs": 40},
                        str(bench_batter.id): {"runs": 30},
                        str(additional_batters[0].id): {"runs": 20},
                        str(additional_batters[1].id): {"runs": 10},
                        str(additional_batters[2].id): {"runs": 5},
                    },
                    "bowler_stats": {
                        str(away_captain.id): {
                            "wickets": 4,
                            "runs_conceded": 20,
                            "balls": 18,
                        },
                        str(second_bowler.id): {
                            "wickets": 3,
                            "runs_conceded": 30,
                            "balls": 24,
                        },
                        str(third_bowler.id): {
                            "wickets": 2,
                            "runs_conceded": 10,
                            "balls": 12,
                        },
                        str(fourth_bowler.id): {
                            "wickets": 1,
                            "runs_conceded": 10,
                            "balls": 6,
                        },
                    },
                },
            },
        )
        registration = TournamentRegistration.objects.create(
            tournament=tournament,
            team=home_team,
            status="approved",
        )
        previous_tournament = Tournament.objects.create(
            name="Previous Cricket Cup",
            sport="cricket",
            organizer=self.organizer,
            start_date="2026-04-10",
            end_date="2026-04-12",
            registration_deadline="2026-04-01",
            status="completed",
        )
        Match.objects.create(
            tournament=previous_tournament,
            home_team=home_team,
            away_team=away_team,
            sport="cricket",
            scheduled_at=timezone.now(),
            status="completed",
            sport_state={
                "cricket": {
                    "batter_scores": {str(home_captain.id): {"runs": 45}},
                },
            },
        )
        self.set_profile_session(self.organizer)

        organizer_detail = self.client.get(
            reverse("tournament_detail", args=[tournament.id])
        )
        self.assertContains(organizer_detail, "Tournament completed")
        self.assertContains(organizer_detail, "Archive XI")
        self.assertContains(organizer_detail, "Top 5 run-scorers")
        self.assertContains(organizer_detail, "Top 3 bowlers")
        self.assertContains(organizer_detail, "Tournament analysis")
        self.assertContains(organizer_detail, "1 completed match")
        self.assertContains(organizer_detail, "Leading run-scorer:")
        self.assertContains(organizer_detail, "Leading bowler:")
        self.assertContains(organizer_detail, "50")
        self.assertContains(organizer_detail, "Bench Batter")
        self.assertContains(organizer_detail, "Batter 5")
        self.assertNotContains(organizer_detail, "Batter 6")
        self.assertContains(organizer_detail, "Runner Up")
        self.assertContains(organizer_detail, "Second Bowler")
        self.assertContains(organizer_detail, "Third Bowler")
        self.assertNotContains(organizer_detail, "Fourth Bowler")
        self.assertNotContains(organizer_detail, "Player career records")
        self.assertNotContains(organizer_detail, "Organizer Controls")
        self.assertNotContains(organizer_detail, "Schedule a Match")
        self.assertNotContains(organizer_detail, "Edit tournament")
        self.assertNotContains(organizer_detail, "Tournament Rules")

        self.set_profile_session(home_captain)
        self.client.post(
            reverse("my_registrations"),
            {"action": "withdraw", "registration_id": registration.id},
        )
        registration.refresh_from_db()
        self.assertEqual(registration.withdrawal_request_status, "")
        public_detail = self.client.get(
            reverse("tournament_detail", args=[tournament.id])
        )
        directory = self.client.get(
            reverse("tournament_list"),
            {"sport": "cricket"},
        )
        self.assertContains(public_detail, "Tournament completed")
        self.assertNotContains(public_detail, "Register your team")
        self.assertNotContains(public_detail, "Tournament Rules")
        self.assertContains(directory, "Cricket champion:")
        self.assertContains(directory, "View results")
        self.assertNotContains(directory, "Request tournament spot")

    def test_multi_sport_fixtures_never_pair_teams_from_different_sports(self):
        self.tournament.tournament_type = "multi_sport"
        self.tournament.sports = ["football", "cricket"]
        self.tournament.save(update_fields=["tournament_type", "sports"])
        teams = [self.team]
        second_football_captain = UserProfile.objects.create(
            username="captain.football.two",
            full_name="Football Captain Two",
            email="football.two@example.com",
            role="captain",
            sport="football",
        )
        teams.append(Team.objects.create(
            name="Football Two",
            sport="football",
            captain=second_football_captain,
        ))
        for number in (1, 2):
            captain = UserProfile.objects.create(
                username=f"captain.cricket.{number}",
                full_name=f"Cricket Captain {number}",
                email=f"cricket.{number}@example.com",
                role="captain",
                sport="cricket",
            )
            teams.append(Team.objects.create(
                name=f"Cricket {number}",
                sport="cricket",
                captain=captain,
            ))
        for team in teams:
            TournamentRegistration.objects.create(
                tournament=self.tournament,
                team=team,
                status="approved",
            )
        self.set_profile_session(self.organizer)

        response = self.client.post(
            reverse("tournament_detail", args=[self.tournament.id]),
            {"action": "generate_fixtures"},
        )

        self.assertRedirects(response, reverse("tournament_detail", args=[self.tournament.id]))
        matches = list(self.tournament.matches.select_related("home_team", "away_team"))
        self.assertEqual(len(matches), 2)
        self.assertTrue(all(match.home_team.sport == match.away_team.sport for match in matches))

    def test_only_organizer_can_update_match_scores_and_completed_scores_update_standings(self):
        opponent = UserProfile.objects.create(
            username="captain.two",
            full_name="Captain Two",
            email="captain2@example.com",
            role="captain",
            sport="football",
        )
        away_team = Team.objects.create(
            name="United B",
            sport="football",
            captain=opponent,
        )
        TeamMembership.objects.create(team=away_team, player=opponent, status="approved")
        for team in (self.team, away_team):
            TournamentRegistration.objects.create(
                tournament=self.tournament,
                team=team,
                status="approved",
            )
        match = Match.objects.create(
            tournament=self.tournament,
            home_team=self.team,
            away_team=away_team,
            scheduled_at="2027-04-10T10:00:00Z",
        )

        self.set_profile_session(self.captain)
        self.client.post(
            reverse("match_detail", args=[match.id]),
            {"status": "completed", "home_score": 3, "away_score": 1},
        )
        match.refresh_from_db()
        self.assertEqual(match.status, "scheduled")

        self.set_profile_session(self.organizer)
        organizer_match_page = self.client.get(
            reverse("match_detail", args=[match.id])
        )
        self.assertContains(organizer_match_page, "organizer-sidebar")
        self.assertNotContains(organizer_match_page, "breadcrumb-section")
        self.assertContains(organizer_match_page, "organizer-topbar")
        response = self.client.post(
            reverse("match_detail", args=[match.id]),
            {
                "status": "completed",
                "home_score": "3",
                "away_score": "1",
                "home_statistics": '{"shots": 8}',
                "away_statistics": '{"shots": 3}',
                "result_summary": "Home team wins",
                "event_type": "Goal",
                "minute_or_period": "12",
                "event_description": "Opening score",
            },
        )
        self.assertRedirects(response, reverse("match_detail", args=[match.id]))
        match.refresh_from_db()
        self.assertEqual(match.home_score, 3)
        self.assertEqual(match.home_statistics, {"shots": 8})
        self.assertEqual(match.events.count(), 1)
        self.assertEqual(
            PlayerStatistic.objects.get(player=self.captain, tournament=self.tournament).wins,
            1,
        )

    def test_full_time_football_group_result_updates_provisional_standings(self):
        teams = [self.team]
        for number in range(2, 7):
            captain = UserProfile.objects.create(
                username=f"captain.standings.{number}",
                full_name=f"Standings Captain {number}",
                email=f"standings{number}@example.com",
                role="captain",
                sport="football",
            )
            teams.append(Team.objects.create(
                name=f"Group Team {number}",
                sport="football",
                captain=captain,
            ))

        self.tournament.format = "group_knockout"
        self.tournament.max_teams = 6
        self.tournament.save(update_fields=["format", "max_teams"])
        for index, team in enumerate(teams):
            TournamentRegistration.objects.create(
                tournament=self.tournament,
                team=team,
                status="approved",
                payment_status="paid",
                group_name="Group A" if index < 3 else "Group B",
            )

        Match.objects.create(
            tournament=self.tournament,
            home_team=teams[0],
            away_team=teams[1],
            sport="football",
            round_name="Group A",
            scheduled_at=timezone.now(),
            status="live",
            home_score=3,
            away_score=6,
            sport_state={
                "football_clock": {
                    "phase": "full_time",
                    "elapsed_seconds": 90 * 60,
                    "running": False,
                }
            },
        )
        self.set_profile_session(self.organizer)

        response = self.client.get(
            reverse("tournament_detail", args=[self.tournament.id])
        )

        self.assertEqual(response.status_code, 200)
        group_a = next(
            group
            for group in response.context["standings_by_sport"][0]["groups"]
            if group["name"] == "Group A"
        )
        away_row = next(row for row in group_a["rows"] if row["team"] == teams[1])
        home_row = next(row for row in group_a["rows"] if row["team"] == teams[0])
        self.assertEqual(
            (away_row["played"], away_row["won"], away_row["points"]),
            (1, 1, 3),
        )
        self.assertEqual(
            (home_row["played"], home_row["lost"], home_row["points"]),
            (1, 1, 0),
        )
        self.assertTrue(group_a["has_provisional_results"])
        self.assertContains(
            response,
            "Full-time scores are provisional until the organizer confirms the official result.",
        )
        self.assertEqual(self.tournament.matches.count(), 1)

    def test_finished_semifinals_automatically_advance_winners_and_show_finalists(self):
        teams = [self.team]
        for number in range(2, 7):
            captain = UserProfile.objects.create(
                username=f"captain.bracket.{number}",
                full_name=f"Bracket Captain {number}",
                email=f"bracket{number}@example.com",
                role="captain",
                sport="football",
            )
            teams.append(Team.objects.create(
                name=f"Bracket Team {number}",
                sport="football",
                captain=captain,
            ))

        self.tournament.format = "group_knockout"
        self.tournament.max_teams = 6
        self.tournament.save(update_fields=["format", "max_teams"])
        for index, team in enumerate(teams):
            TournamentRegistration.objects.create(
                tournament=self.tournament,
                team=team,
                status="approved",
                payment_status="paid",
                group_name="Group A" if index < 3 else "Group B",
            )

        group_matches = []
        for first, second, base in ((0, 3, 0), (3, 6, 3)):
            for home_index, away_index, home_score, away_score in (
                (first, first + 1, 1, 0),
                (first, first + 2, 2, 0),
                (first + 1, first + 2, 1, 0),
            ):
                group_matches.append(Match.objects.create(
                    tournament=self.tournament,
                    home_team=teams[home_index],
                    away_team=teams[away_index],
                    sport="football",
                    round_name=f"Group {chr(ord('A') + base // 3)}",
                    scheduled_at=timezone.now(),
                    status="scheduled",
                ))

        semi_finals = [
            Match.objects.create(
                tournament=self.tournament,
                sport="football",
                round_name="Semi-final",
                scheduled_at=timezone.now() + timedelta(days=1, hours=index),
            )
            for index in range(2)
        ]
        final = Match.objects.create(
            tournament=self.tournament,
            sport="football",
            round_name="Final",
            home_source_match=semi_finals[0],
            away_source_match=semi_finals[1],
            scheduled_at=timezone.now() + timedelta(days=2),
        )
        staff = UserProfile.objects.create(
            username="bracket.scoring.staff",
            full_name="Bracket Scoring Staff",
            email="bracket.staff@example.com",
            role="scoring_staff",
            scoring_staff_owner=self.organizer,
        )
        MatchScorerAssignment.objects.create(
            match=group_matches[0],
            scorer=staff,
            assigned_by=self.organizer,
        )

        self.set_profile_session(self.organizer)
        detail_url = reverse("tournament_detail", args=[self.tournament.id])
        before_group_results = self.client.get(detail_url)
        self.assertContains(before_group_results, "Schedule semifinal")
        self.assertContains(before_group_results, "Schedule final")
        self.assertContains(before_group_results, "Scoring staff")
        self.assertContains(
            before_group_results,
            "Standings are still provisional.",
        )
        self.assertContains(
            before_group_results,
            'name="action" value="confirm_group_semifinals"',
        )
        self.assertContains(before_group_results, 'name="pairing_0_home_team_id"')
        self.assertContains(before_group_results, 'name="pairing_1_away_team_id"')
        self.assertContains(before_group_results, "Recommended · Group")
        self.assertContains(before_group_results, "Winner of Semi-final 1")
        self.assertContains(before_group_results, "winner of Semi-final 2")
        self.assertEqual(
            before_group_results.content.decode().count('class="group-knockout-form"'),
            3,
        )
        pairings_config = before_group_results.context[
            "semifinal_selection_configs"
        ][0]
        qualifier_ids = [
            qualifier["team"].id
            for qualifier in pairings_config["qualifiers"]
        ]
        first_pairing_save = self.client.post(
            detail_url,
            {
                "action": "confirm_group_semifinals",
                "sport": "football",
                "pairing_0_home_team_id": str(qualifier_ids[0]),
                "pairing_0_away_team_id": str(qualifier_ids[2]),
                "pairing_1_home_team_id": str(qualifier_ids[1]),
                "pairing_1_away_team_id": str(qualifier_ids[3]),
            },
            follow=True,
        )
        self.assertContains(
            first_pairing_save,
            "Semifinal pairings saved.",
        )
        second_pairing_save = self.client.post(
            detail_url,
            {
                "action": "confirm_group_semifinals",
                "sport": "football",
                "pairing_0_home_team_id": str(qualifier_ids[0]),
                "pairing_0_away_team_id": str(qualifier_ids[1]),
                "pairing_1_home_team_id": str(qualifier_ids[2]),
                "pairing_1_away_team_id": str(qualifier_ids[3]),
            },
            follow=True,
        )
        self.assertContains(second_pairing_save, "Semifinal pairings saved.")
        semi_finals = list(
            self.tournament.matches.filter(round_name="Semi-final").order_by("id")
        )
        self.assertEqual(
            [(match.home_team_id, match.away_team_id) for match in semi_finals],
            [
                (qualifier_ids[0], qualifier_ids[1]),
                (qualifier_ids[2], qualifier_ids[3]),
            ],
        )
        provisional_schedule = self.client.post(
            detail_url,
            {
                "action": "schedule_knockout_fixture",
                "sport": "football",
                "match_id": str(semi_finals[0].id),
                "scheduled_at": "2027-04-11T12:00",
                "staff_id": str(staff.id),
            },
            follow=True,
        )
        self.assertContains(
            provisional_schedule,
            (
                "Knockout match scheduled. Semi-final: "
                f"{semi_finals[0].home_team.name} vs "
                f"{semi_finals[0].away_team.name}."
            ),
        )
        self.assertEqual(
            MatchScorerAssignment.objects.get(match=semi_finals[0]).scorer_id,
            staff.id,
        )
        for match, (home_score, away_score) in zip(
            group_matches,
            ((1, 0), (2, 0), (1, 0), (1, 0), (2, 0), (1, 0)),
        ):
            response = self.client.post(
                reverse("match_detail", args=[match.id]),
                {
                    "status": "completed",
                    "home_score": str(home_score),
                    "away_score": str(away_score),
                    "home_statistics": "{}",
                    "away_statistics": "{}",
                },
            )
            self.assertEqual(response.status_code, 302)

        staff_pairings = {
            "action": "confirm_group_semifinals",
            "sport": "football",
            "pairing_0_home_team_id": str(teams[0].id),
            "pairing_0_away_team_id": str(teams[3].id),
            "pairing_1_home_team_id": str(teams[1].id),
            "pairing_1_away_team_id": str(teams[4].id),
        }
        organizer_accept = self.client.post(
            detail_url,
            {
                "action": "use_suggested_group_semifinals",
                "sport": "football",
            },
            follow=True,
        )
        self.assertContains(organizer_accept, "Recommended semifinal pairings accepted.")
        semi_finals = list(
            self.tournament.matches.filter(round_name="Semi-final").order_by("id")
        )
        self.assertEqual(
            [(match.home_team_id, match.away_team_id) for match in semi_finals],
            [(teams[0].id, teams[4].id), (teams[3].id, teams[1].id)],
        )
        Match.objects.filter(id__in=[match.id for match in semi_finals]).update(
            home_team=None,
            away_team=None,
        )
        semi_finals = list(
            self.tournament.matches.filter(round_name="Semi-final").order_by("id")
        )
        self.assertTrue(all(
            not match.home_team_id and not match.away_team_id
            for match in semi_finals
        ))

        unassigned_staff = UserProfile.objects.create(
            username="unassigned.bracket.staff",
            full_name="Unassigned Bracket Staff",
            email="unassigned.bracket.staff@example.com",
            role="scoring_staff",
            scoring_staff_owner=self.organizer,
        )
        self.set_profile_session(unassigned_staff)
        unassigned_attempt = self.client.post(detail_url, staff_pairings)
        self.assertRedirects(unassigned_attempt, detail_url)
        original_semi_time = semi_finals[0].scheduled_at
        denied_schedule = self.client.post(
            detail_url,
            {
                "action": "schedule_knockout_fixture",
                "sport": "football",
                "match_id": str(semi_finals[0].id),
                "scheduled_at": "2027-04-11T12:00",
            },
        )
        self.assertRedirects(denied_schedule, detail_url)
        semi_finals[0].refresh_from_db()
        self.assertEqual(semi_finals[0].scheduled_at, original_semi_time)
        self.assertTrue(all(
            not match.home_team_id and not match.away_team_id
            for match in semi_finals
        ))

        self.set_profile_session(staff)
        page = self.client.get(detail_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Bracket Team 4")
        self.assertContains(page, "Recommended matchup")
        self.assertContains(page, "Bracket Team 2")
        self.assertContains(page, "Schedule semifinal")
        self.assertContains(page, 'value="schedule_knockout_fixture"')

        invalid_pairings = dict(staff_pairings)
        invalid_pairings["pairing_1_away_team_id"] = str(teams[3].id)
        invalid_response = self.client.post(
            detail_url,
            invalid_pairings,
            follow=True,
        )
        self.assertContains(
            invalid_response,
            "Use each team currently ranked in the top two of its group exactly once",
        )
        self.assertTrue(all(
            not match.home_team_id and not match.away_team_id
            for match in semi_finals
        ))

        response = self.client.post(detail_url, staff_pairings)
        self.assertRedirects(response, detail_url)
        semi_finals = list(
            self.tournament.matches.filter(round_name="Semi-final").order_by("id")
        )
        self.assertEqual(
            [(match.home_team_id, match.away_team_id) for match in semi_finals],
            [(teams[0].id, teams[3].id), (teams[1].id, teams[4].id)],
        )
        final.refresh_from_db()
        self.assertEqual(final.home_source_match_id, semi_finals[0].id)
        self.assertEqual(final.away_source_match_id, semi_finals[1].id)
        self.assertIsNone(final.home_team_id)
        self.assertIsNone(final.away_team_id)
        for match, scheduled_at in (
            (semi_finals[0], "2027-04-11T12:00"),
            (final, "2027-04-12T10:00"),
        ):
            response = self.client.post(
                detail_url,
                {
                    "action": "schedule_knockout_fixture",
                    "sport": "football",
                    "match_id": str(match.id),
                    "scheduled_at": scheduled_at,
                },
                follow=True,
            )
            self.assertContains(response, "Knockout match scheduled.")
            match.refresh_from_db()
            self.assertEqual(
                timezone.localtime(match.scheduled_at).strftime("%Y-%m-%dT%H:%M"),
                scheduled_at,
            )
        self.set_profile_session(self.organizer)
        for match in [*semi_finals, final]:
            staff_assignment_response = self.client.post(
                detail_url,
                {
                    "action": "assign_scoring_staff",
                    "knockout_staff_assignment": "1",
                    "match_id": str(match.id),
                    "staff_id": str(staff.id),
                },
                follow=True,
            )
            self.assertContains(
                staff_assignment_response,
                "Bracket Scoring Staff can now score this fixture.",
            )
            self.assertEqual(
                MatchScorerAssignment.objects.get(match=match).scorer_id,
                staff.id,
            )
        for index, (match, home_score, away_score, expected_final_team_id) in enumerate((
            (semi_finals[0], 2, 0, "home"),
            (semi_finals[1], 0, 1, "away"),
        )):
            match.status = "live"
            match.home_score = home_score
            match.away_score = away_score
            match.sport_state = {
                "football_clock": {
                    "phase": "full_time" if index == 0 else "second_half",
                    "elapsed_seconds": 90 * 60,
                    "running": False,
                }
            }
            match.save(update_fields=[
                "status", "home_score", "away_score", "sport_state",
            ])
            if index == 0:
                self.set_profile_session(self.organizer)
                response = self.client.get(detail_url)
            else:
                self.set_profile_session(staff)
                response = self.client.post(
                    reverse("scoring_match", args=[match.id]),
                    {"action": "football_full_time"},
                    follow=True,
                )
            self.assertEqual(response.status_code, 200)
            match.refresh_from_db()
            final.refresh_from_db()
            self.assertEqual(match.status, "completed")
            if expected_final_team_id == "home":
                self.assertEqual(final.home_team_id, match.home_team_id)
            else:
                self.assertEqual(final.away_team_id, match.away_team_id)
            if index == 0:
                self.assertContains(response, match.winner.name)
                self.assertContains(response, "winner of Semi-final 2")
            else:
                self.assertContains(
                    response,
                    f"Semifinal completed. {match.winner.name} advanced to the final",
                )
                self.set_profile_session(self.organizer)
                tournament_page = self.client.get(detail_url)
                self.assertContains(tournament_page, teams[0].name)
                self.assertContains(tournament_page, teams[4].name)

        final.refresh_from_db()
        final_choice_page = self.client.get(detail_url)
        self.assertContains(
            final_choice_page,
            "Both semifinal winners are confirmed.",
        )
        self.assertContains(final_choice_page, teams[0].name)
        self.assertContains(final_choice_page, teams[4].name)
        self.assertContains(final_choice_page, 'name="action" value="choose_group_final"')
        invalid_final_choice = self.client.post(
            detail_url,
            {
                "action": "choose_group_final",
                "sport": "football",
                "home_team_id": str(teams[2].id),
                "away_team_id": str(teams[0].id),
            },
            follow=True,
        )
        self.assertContains(invalid_final_choice, "Choose each semifinal winner exactly once")
        final.refresh_from_db()
        self.assertEqual((final.home_team_id, final.away_team_id), (teams[0].id, teams[4].id))

        final_choice = self.client.post(
            detail_url,
            {
                "action": "choose_group_final",
                "sport": "football",
                "home_team_id": str(teams[4].id),
                "away_team_id": str(teams[0].id),
            },
            follow=True,
        )
        self.assertContains(final_choice, "Final pairing saved using the semifinal winners.")
        final.refresh_from_db()
        self.assertEqual((final.home_team_id, final.away_team_id), (teams[4].id, teams[0].id))
        self.assertEqual(final.home_source_match_id, semi_finals[1].id)
        self.assertEqual(final.away_source_match_id, semi_finals[0].id)

    def test_group_knockout_uses_three_match_knockout_for_four_teams(self):
        teams = [self.team]
        for username in ("captain.two", "captain.three", "captain.four"):
            captain = UserProfile.objects.create(
                username=username,
                full_name=username,
                email=f"{username}@example.com",
                role="captain",
                sport="football",
            )
            teams.append(Team.objects.create(name=username, sport="football", captain=captain))
        self.tournament.format = "group_knockout"
        self.tournament.save(update_fields=["format"])
        for team in teams:
            TournamentRegistration.objects.create(
                tournament=self.tournament,
                team=team,
                status="approved",
                group_name="Group A",
            )
        self.set_profile_session(self.organizer)

        response = self.client.post(
            reverse("tournament_detail", args=[self.tournament.id]),
            {"action": "generate_fixtures"},
        )

        self.assertEqual(response.status_code, 302)
        semi_finals = list(self.tournament.matches.filter(round_name="Semi-final"))
        final = self.tournament.matches.get(round_name="Final")
        self.assertEqual(len(semi_finals), 2)
        self.assertEqual(self.tournament.matches.count(), 3)
        self.assertFalse(self.tournament.matches.filter(round_name__startswith="Group ").exists())
        self.assertTrue(all(match.home_team_id and match.away_team_id for match in semi_finals))
        self.assertIsNone(final.home_team)
        self.assertIsNone(final.away_team)
        self.assertEqual(
            set(TournamentRegistration.objects.filter(
                tournament=self.tournament
            ).values_list("group_name", flat=True)),
            {""},
        )
        detail_response = self.client.get(
            reverse("tournament_detail", args=[self.tournament.id])
        )
        self.assertContains(detail_response, "Four teams use a direct knockout bracket")
        self.assertContains(detail_response, "Winner of Semi-final")
        self.assertNotContains(detail_response, 'name="group_count_football"')
        public_detail_response = Client().get(
            reverse("tournament_detail", args=[self.tournament.id])
        )
        self.assertNotContains(public_detail_response, "Group A standings")
        for semi_final in semi_finals:
            response = self.client.post(
                reverse("match_detail", args=[semi_final.id]),
                {
                    "status": "completed",
                    "home_score": "1",
                    "away_score": "0",
                    "home_statistics": "{}",
                    "away_statistics": "{}",
                },
            )
            self.assertEqual(response.status_code, 302)

        final.refresh_from_db()
        self.assertIsNotNone(final.home_team_id)
        self.assertIsNotNone(final.away_team_id)
        response = self.client.post(
            reverse("match_detail", args=[final.id]),
            {
                "status": "completed",
                "home_score": "1",
                "away_score": "0",
                "home_statistics": "{}",
                "away_statistics": "{}",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.tournament.refresh_from_db()
        self.assertEqual(self.tournament.status, "completed")

    def test_group_knockout_allows_custom_balanced_group_count(self):
        teams = [self.team]
        for number in range(2, 9):
            captain = UserProfile.objects.create(
                username=f"captain.group.{number}",
                full_name=f"Group Captain {number}",
                email=f"group{number}@example.com",
                role="captain",
                sport="football",
            )
            teams.append(Team.objects.create(
                name=f"Group Team {number}",
                sport="football",
                captain=captain,
            ))
        self.tournament.format = "group_knockout"
        self.tournament.max_teams = 8
        self.tournament.save(update_fields=["format", "max_teams"])
        for team in teams:
            TournamentRegistration.objects.create(
                tournament=self.tournament,
                team=team,
                status="approved",
            )
        self.set_profile_session(self.organizer)

        settings_response = self.client.get(
            reverse("tournament_detail", args=[self.tournament.id])
        )
        self.assertContains(settings_response, 'value="2" selected')

        response = self.client.post(
            reverse("tournament_detail", args=[self.tournament.id]),
            {
                "action": "generate_fixtures",
                "group_count_football": "4",
            },
        )

        self.assertEqual(response.status_code, 302)
        group_counts = {}
        for group_name in TournamentRegistration.objects.filter(
            tournament=self.tournament
        ).values_list("group_name", flat=True):
            group_counts[group_name] = group_counts.get(group_name, 0) + 1
        self.assertEqual(group_counts, {
            "Group A": 2,
            "Group B": 2,
            "Group C": 2,
            "Group D": 2,
        })
        self.assertEqual(
            self.tournament.matches.filter(round_name__startswith="Group ").count(),
            4,
        )
        self.assertEqual(self.tournament.matches.filter(round_name="Quarter-final").count(), 4)
        self.assertEqual(self.tournament.matches.filter(round_name="Semi-final").count(), 2)
        self.assertEqual(self.tournament.matches.filter(round_name="Final").count(), 1)

    def test_knockout_generates_full_bracket_and_advances_winners(self):
        teams = [self.team]
        for username in ("captain.two", "captain.three", "captain.four"):
            captain = UserProfile.objects.create(
                username=username,
                full_name=username,
                email=f"{username}@example.com",
                role="captain",
                sport="football",
            )
            teams.append(Team.objects.create(name=username, sport="football", captain=captain))
        self.tournament.format = "knockout"
        self.tournament.save(update_fields=["format"])
        for team in teams:
            TournamentRegistration.objects.create(
                tournament=self.tournament,
                team=team,
                status="approved",
            )
        self.set_profile_session(self.organizer)

        self.client.post(
            reverse("tournament_detail", args=[self.tournament.id]),
            {"action": "generate_fixtures"},
        )

        semi_finals = list(self.tournament.matches.filter(round_name="Semi-final"))
        final = self.tournament.matches.get(round_name="Final")
        self.assertEqual(len(semi_finals), 2)
        self.assertEqual(self.tournament.matches.count(), 3)
        self.assertIsNone(final.home_team)
        self.assertIsNone(final.away_team)

        for semi_final in semi_finals:
            response = self.client.post(
                reverse("match_detail", args=[semi_final.id]),
                {
                    "status": "completed",
                    "home_score": "2",
                    "away_score": "1",
                    "home_statistics": "{}",
                    "away_statistics": "{}",
                },
            )
            self.assertEqual(response.status_code, 302)

        final.refresh_from_db()
        self.assertEqual(
            {final.home_team_id, final.away_team_id},
            {semi_final.home_team_id for semi_final in semi_finals},
        )

    def test_round_robin_organizer_manually_selects_final_teams_after_league(self):
        teams = [self.team]
        for username in ("captain.two", "captain.three", "captain.four"):
            captain = UserProfile.objects.create(
                username=username,
                full_name=username,
                email=f"{username}@example.com",
                role="captain",
                sport="football",
            )
            teams.append(Team.objects.create(name=username, sport="football", captain=captain))
        self.tournament.format = "round_robin"
        self.tournament.save(update_fields=["format"])
        for team in teams:
            TournamentRegistration.objects.create(
                tournament=self.tournament,
                team=team,
                status="approved",
            )
        self.set_profile_session(self.organizer)
        self.client.post(
            reverse("tournament_detail", args=[self.tournament.id]),
            {"action": "generate_fixtures"},
        )

        league_matches = list(self.tournament.matches.order_by("id"))
        self.assertEqual(len(league_matches), 6)
        self.assertFalse(self.tournament.matches.filter(round_name="Final").exists())
        for match in league_matches[:-1]:
            if match.home_team_id == teams[0].id:
                winner = teams[0]
            elif match.away_team_id == teams[0].id:
                winner = teams[0]
            elif match.home_team_id == teams[1].id:
                winner = teams[1]
            else:
                winner = teams[1]
            match.status = "completed"
            match.home_score = 1 if match.home_team_id == winner.id else 0
            match.away_score = 1 if match.away_team_id == winner.id else 0
            match.save(update_fields=["status", "home_score", "away_score"])

        self.client.post(
            reverse("tournament_detail", args=[self.tournament.id]),
            {
                "action": "create_league_final",
                "sport": "football",
                "home_team_id": teams[2].id,
                "away_team_id": teams[3].id,
            },
        )
        self.assertFalse(self.tournament.matches.filter(round_name="Final").exists())

        last_match = league_matches[-1]
        response = self.client.post(
            reverse("match_detail", args=[last_match.id]),
            {
                "status": "completed",
                "home_score": "1",
                "away_score": "0",
                "home_statistics": "{}",
                "away_statistics": "{}",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(self.tournament.matches.filter(round_name="Final").exists())
        page = self.client.get(reverse("tournament_detail", args=[self.tournament.id]))
        self.assertContains(page, "choose two teams manually")
        self.assertContains(page, "Set the championship matchup")

        invalid_selection = self.client.post(
            reverse("tournament_detail", args=[self.tournament.id]),
            {
                "action": "create_league_final",
                "sport": "football",
                "home_team_id": teams[2].id,
                "away_team_id": teams[2].id,
            },
        )
        self.assertRedirects(
            invalid_selection,
            reverse("tournament_detail", args=[self.tournament.id]),
        )
        self.assertFalse(self.tournament.matches.filter(round_name="Final").exists())

        response = self.client.post(
            reverse("tournament_detail", args=[self.tournament.id]),
            {
                "action": "create_league_final",
                "sport": "football",
                "home_team_id": teams[2].id,
                "away_team_id": teams[3].id,
            },
        )
        self.assertRedirects(
            response,
            reverse("tournament_detail", args=[self.tournament.id]),
        )
        final = self.tournament.matches.get(round_name="Final")
        self.assertEqual(final.home_team_id, teams[2].id)
        self.assertEqual(final.away_team_id, teams[3].id)

        tied_final = self.client.post(
            reverse("match_detail", args=[final.id]),
            {
                "status": "completed",
                "home_score": "1",
                "away_score": "1",
                "home_statistics": "{}",
                "away_statistics": "{}",
            },
        )
        self.assertEqual(tied_final.status_code, 200)
        final.refresh_from_db()
        self.assertEqual(final.status, "scheduled")

        self.client.post(
            reverse("match_detail", args=[final.id]),
            {
                "status": "completed",
                "home_score": "2",
                "away_score": "1",
                "home_statistics": "{}",
                "away_statistics": "{}",
            },
        )
        self.tournament.refresh_from_db()
        self.assertEqual(self.tournament.status, "completed")

    def test_knockout_generates_byes_for_non_power_of_two_team_count(self):
        teams = [self.team]
        for username in ("captain.two", "captain.three", "captain.four", "captain.five"):
            captain = UserProfile.objects.create(
                username=username,
                full_name=username,
                email=f"{username}@example.com",
                role="captain",
                sport="football",
            )
            teams.append(Team.objects.create(name=username, sport="football", captain=captain))
        self.tournament.format = "knockout"
        self.tournament.max_teams = 5
        self.tournament.save(update_fields=["format", "max_teams"])
        for team in teams:
            TournamentRegistration.objects.create(
                tournament=self.tournament,
                team=team,
                status="approved",
            )
        self.set_profile_session(self.organizer)

        self.client.post(
            reverse("tournament_detail", args=[self.tournament.id]),
            {"action": "generate_fixtures"},
        )

        first_round = self.tournament.matches.get(round_name="Round 1")
        semi_finals = list(self.tournament.matches.filter(round_name="Semi-final"))
        final = self.tournament.matches.get(round_name="Final")
        self.assertEqual(self.tournament.matches.count(), 4)
        self.assertEqual(len(semi_finals), 2)
        self.assertIsNone(final.home_team)
        self.assertIsNone(final.away_team)

        response = self.client.post(
            reverse("match_detail", args=[first_round.id]),
            {
                "status": "completed",
                "home_score": "1",
                "away_score": "0",
                "home_statistics": "{}",
                "away_statistics": "{}",
            },
        )
        self.assertEqual(response.status_code, 302)
        semi_finals = list(self.tournament.matches.filter(round_name="Semi-final"))
        self.assertTrue(all(match.home_team_id and match.away_team_id for match in semi_finals))


class ScoringStaffTests(TestCase):
    def setUp(self):
        self.organizer = UserProfile.objects.create(
            username="scoring.organizer",
            full_name="Scoring Organizer",
            email="scoring.organizer@example.com",
            role="organizer",
        )
        self.staff = UserProfile.objects.create(
            username="scoring.staff",
            full_name="Assigned Staff",
            email="scoring.staff@example.com",
            role="scoring_staff",
            scoring_staff_owner=self.organizer,
        )
        self.staff.user = get_user_model().objects.create_user(
            username="scoring.staff",
            email="scoring.staff@example.com",
            password="OldStrongPassword123!",
        )
        self.staff.save(update_fields=["user"])
        venue = Venue.objects.create(name="Test Ground", location="Main", sport="cricket")
        tournament = Tournament.objects.create(
            name="Scoring Test Cup",
            sport="cricket",
            organizer=self.organizer,
            start_date=date.today(),
            end_date=date.today(),
            registration_deadline=date.today(),
            venue=venue,
        )
        home_captain = UserProfile.objects.create(
            username="scoring.home.captain",
            full_name="Home Captain",
            email="scoring.home@example.com",
            role="captain",
        )
        away_captain = UserProfile.objects.create(
            username="scoring.away.captain",
            full_name="Away Captain",
            email="scoring.away@example.com",
            role="captain",
        )
        home = Team.objects.create(name="Home XI", sport="cricket", captain=home_captain)
        away = Team.objects.create(name="Away XI", sport="cricket", captain=away_captain)
        self.second_batter = UserProfile.objects.create(
            username="scoring.home.batter",
            full_name="Second Batter",
            email="scoring.batter@example.com",
            role="player",
            sport="cricket",
        )
        TeamMembership.objects.create(
            team=home,
            player=self.second_batter,
            status="approved",
        )
        self.match = Match.objects.create(
            tournament=tournament,
            home_team=home,
            away_team=away,
            sport="cricket",
            scheduled_at=timezone.now(),
            venue=venue,
        )
        MatchScorerAssignment.objects.create(
            match=self.match,
            scorer=self.staff,
            assigned_by=self.organizer,
        )

    def set_profile_session(self, profile):
        session = self.client.session
        session["user_id"] = profile.id
        session.save()

    def test_completed_tournament_hides_and_rejects_scoring_controls(self):
        self.match.tournament.status = "completed"
        self.match.tournament.save(update_fields=["status"])
        self.set_profile_session(self.staff)

        detail = self.client.get(reverse("match_detail", args=[self.match.id]))
        self.assertNotContains(detail, "Score and result controls")

        response = self.client.post(
            reverse("match_detail", args=[self.match.id]),
            {"status": "completed", "home_score": 20, "away_score": 0},
        )

        self.assertRedirects(response, reverse("match_detail", args=[self.match.id]))
        self.match.refresh_from_db()
        self.assertEqual(self.match.status, "scheduled")
        self.assertEqual(self.match.home_score, 0)
        self.assertEqual(self.match.away_score, 0)

    def set_cricket_lineup(self, overs_limit=20):
        return self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {
                "action": "set_cricket_players",
                "batting_team_id": str(self.match.home_team_id),
                "striker_id": str(self.match.home_team.captain_id),
                "non_striker_id": str(self.second_batter.id),
                "bowler_id": str(self.match.away_team.captain_id),
                "overs_limit": str(overs_limit),
            },
        )

    def test_assigned_staff_opens_scoring_page(self):
        self.set_profile_session(self.staff)
        response = self.client.get(reverse("scoring_match", args=[self.match.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="public-cricket-scoreboard"')
        self.assertContains(response, 'id="site-confirm-dialog"')
        page_html = response.content.decode()
        self.assertLess(
            page_html.index('class="organizer-detail-card scoring-live-score-card"'),
            page_html.index('class="organizer-detail-card scoring-match-control-card"'),
        )
        self.assertLess(
            page_html.index('id="public-over-balls"'),
            page_html.index('class="scoring-async-form scoring-score-form"'),
        )
        self.assertLess(
            page_html.index('class="scoring-async-form scoring-score-form"'),
            page_html.index('id="cricket-lineup-setup"'),
        )
        self.assertContains(response, "cricket-scoreboard-team")
        self.assertContains(response, 'id="innings-overs"')
        self.assertContains(response, "Dismissal")
        self.assertContains(response, "Quick keys")
        self.assertContains(response, "/static/js/scoring-match.js")

    def test_scoring_matches_dashboard_route_opens_assigned_fixtures(self):
        self.set_profile_session(self.staff)
        response = self.client.get(reverse("scoring_matches_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.match.home_team.name)
        self.assertContains(response, self.match.away_team.name)

    def test_unassigned_staff_cannot_open_fixture(self):
        unassigned = UserProfile.objects.create(
            username="scoring.unassigned",
            full_name="Unassigned Staff",
            email="scoring.unassigned@example.com",
            role="scoring_staff",
        )
        self.set_profile_session(unassigned)
        response = self.client.get(reverse("scoring_match", args=[self.match.id]))
        self.assertEqual(response.status_code, 404)

    def test_match_cannot_start_before_its_scheduled_date(self):
        self.set_profile_session(self.staff)
        with patch("setup.scoring_views.timezone.localdate", return_value=date(2000, 1, 1)):
            response = self.client.post(
                reverse("scoring_match", args=[self.match.id]),
                {"action": "start"},
                follow=True,
            )

        self.assertContains(response, "Match can only be started on")
        self.match.refresh_from_db()
        self.assertEqual(self.match.status, "scheduled")

    def test_match_can_start_on_its_scheduled_date(self):
        self.set_profile_session(self.staff)
        match_date = timezone.localtime(self.match.scheduled_at).date()
        with patch("setup.scoring_views.timezone.localdate", return_value=match_date):
            response = self.client.post(
                reverse("scoring_match", args=[self.match.id]),
                {"action": "start"},
            )

        self.assertEqual(response.status_code, 302)
        self.match.refresh_from_db()
        self.assertEqual(self.match.status, "live")
        live_page = self.client.get(reverse("scoring_match", args=[self.match.id]))
        self.assertNotContains(live_page, 'value="start"')
        self.assertContains(live_page, 'value="pause"')

    def test_football_staff_controls_clock_half_time_and_full_time(self):
        self.match.sport = "football"
        self.match.home_score = 3
        self.match.away_score = 6
        self.match.save(update_fields=["sport", "home_score", "away_score"])
        self.set_profile_session(self.staff)
        match_url = reverse("scoring_match", args=[self.match.id])
        started_at = timezone.now()

        with patch("setup.scoring_views.timezone.now", return_value=started_at):
            start_response = self.client.post(match_url, {"action": "start"})

        self.assertEqual(start_response.status_code, 302)
        self.match.refresh_from_db()
        clock = self.match.sport_state["football_clock"]
        self.assertEqual(clock["phase"], "first_half")
        self.assertTrue(clock["running"])
        self.assertContains(self.client.get(match_url), ">LIVE</span>")
        self.assertContains(
            self.client.get(reverse("match_detail", args=[self.match.id])),
            ">LIVE</span>",
        )

        halftime_at = started_at + timedelta(minutes=45, seconds=5)
        with patch("setup.scoring_views.timezone.now", return_value=halftime_at):
            halftime_response = self.client.post(
                match_url,
                {"action": "football_half_time"},
            )

        self.assertEqual(halftime_response.status_code, 302)
        self.match.refresh_from_db()
        clock = self.match.sport_state["football_clock"]
        self.assertEqual(clock["phase"], "half_time")
        self.assertEqual(clock["elapsed_seconds"], 45 * 60 + 5)
        self.assertFalse(clock["running"])
        self.assertContains(self.client.get(match_url), "Start second half")

        second_half_at = halftime_at + timedelta(minutes=15)
        with patch("setup.scoring_views.timezone.now", return_value=second_half_at):
            second_half_response = self.client.post(
                match_url,
                {"action": "football_start_second_half"},
            )

        self.assertEqual(second_half_response.status_code, 302)
        self.match.refresh_from_db()
        clock = self.match.sport_state["football_clock"]
        self.assertEqual(clock["phase"], "second_half")
        self.assertEqual(clock["elapsed_seconds"], 45 * 60 + 5)
        self.assertTrue(clock["running"])

        full_time_at = second_half_at + timedelta(minutes=45)
        with patch("setup.scoring_views.timezone.now", return_value=full_time_at):
            full_time_response = self.client.post(
                match_url,
                {"action": "football_full_time"},
            )

        self.assertEqual(full_time_response.status_code, 302)
        self.match.refresh_from_db()
        clock = self.match.sport_state["football_clock"]
        self.assertEqual(clock["phase"], "full_time")
        self.assertEqual(clock["elapsed_seconds"], 90 * 60 + 5)
        self.assertFalse(clock["running"])
        self.assertEqual(self.match.status, "live")

        staff_page = self.client.get(match_url)
        self.assertContains(staff_page, "Ended")
        self.assertContains(staff_page, "Away XI leads at full-time")
        self.assertContains(staff_page, "Full-time leader · official result pending")
        self.assertContains(staff_page, 'data-match-winner="true"')
        self.assertContains(staff_page, "/static/js/match-celebration.js")
        public_page = self.client.get(reverse("match_detail", args=[self.match.id]))
        self.assertContains(public_page, "football-match-clock.js")
        self.assertContains(public_page, "football-match-hero")
        self.assertContains(public_page, "data-match-tabs")
        self.assertContains(public_page, "Line-ups")
        self.assertContains(public_page, "Match ended at full-time")
        self.assertContains(public_page, "Ended")
        matches_page = self.client.get(reverse("match_list"))
        self.assertContains(matches_page, "Ended")
        staff_dashboard = self.client.get(reverse("scoring_matches_dashboard"))
        self.assertContains(staff_dashboard, "Ended")
        score_api = self.client.get(reverse("match_score_api", args=[self.match.id]))
        self.assertEqual(score_api.json()["football_clock"]["phase"], "full_time")

        blocked_score = self.client.post(
            match_url,
            {"action": "goal", "team_id": self.match.home_team_id},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(blocked_score.status_code, 400)
        self.assertIn("Full-time has been recorded", blocked_score.json()["messages"][0]["text"])
        self.match.refresh_from_db()
        self.assertEqual(self.match.home_score, 3)

        self.match.away_score = self.match.home_score
        self.match.save(update_fields=["away_score"])
        tied_staff_page = self.client.get(match_url)
        self.assertContains(tied_staff_page, "Level at full-time")
        self.assertContains(tied_staff_page, 'data-match-winner="false"')
        self.assertNotContains(tied_staff_page, 'data-match-winner="true"')

    def test_live_match_cannot_be_started_twice(self):
        self.set_profile_session(self.staff)
        self.match.status = "live"
        self.match.save(update_fields=["status"])

        response = self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {"action": "start"},
            HTTP_ACCEPT="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("only be started", response.json()["messages"][0]["text"])
        self.match.refresh_from_db()
        self.assertEqual(self.match.status, "live")

    def test_paused_match_can_be_resumed_after_its_scheduled_date(self):
        self.set_profile_session(self.staff)
        self.match.status = "postponed"
        self.match.save(update_fields=["status"])
        paused_page = self.client.get(reverse("scoring_match", args=[self.match.id]))
        self.assertContains(paused_page, 'value="resume"')
        self.assertContains(paused_page, 'value="restart"')

        with patch("setup.scoring_views.timezone.localdate", return_value=date(2000, 1, 1)):
            response = self.client.post(
                reverse("scoring_match", args=[self.match.id]),
                {"action": "resume"},
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.match.refresh_from_db()
        self.assertEqual(self.match.status, "live")

    def test_restart_resets_scores_and_allows_starting_again(self):
        self.set_profile_session(self.staff)
        self.set_cricket_lineup()
        self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {"action": "run_1", "team_id": str(self.match.home_team_id)},
        )
        self.match.refresh_from_db()
        self.match.status = "live"
        self.match.result_summary = "Old result"
        self.match.save(update_fields=["status", "result_summary"])
        live_page = self.client.get(reverse("scoring_match", args=[self.match.id]))
        self.assertContains(live_page, 'value="restart"')
        self.assertTrue(self.match.score_events.exists())

        with patch("setup.scoring_views.timezone.localdate", return_value=date(2000, 1, 1)):
            response = self.client.post(
                reverse("scoring_match", args=[self.match.id]),
                {"action": "restart"},
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.match.refresh_from_db()
        self.assertEqual(self.match.status, "scheduled")
        self.assertEqual(self.match.home_score, 0)
        self.assertEqual(self.match.away_score, 0)
        self.assertEqual(self.match.home_statistics, {})
        self.assertEqual(self.match.away_statistics, {})
        self.assertEqual(self.match.result_summary, "")
        self.assertEqual(self.match.sport_state, {"restart_pending_start": True})
        self.assertFalse(self.match.score_events.exists())
        self.assertTrue(self.match.events.filter(description__startswith="Match restarted.").exists())
        self.assertTrue(
            self.client.get(reverse("match_score_api", args=[self.match.id])).json()["can_start_match"]
        )

        with patch("setup.scoring_views.timezone.localdate", return_value=date(2000, 1, 1)):
            start_response = self.client.post(
                reverse("scoring_match", args=[self.match.id]),
                {"action": "start"},
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(start_response.status_code, 200)
        self.match.refresh_from_db()
        self.assertEqual(self.match.status, "live")
        self.assertEqual(self.match.sport_state, {})

    def test_undo_is_available_only_when_there_is_a_reversible_score(self):
        self.set_profile_session(self.staff)
        score_api = reverse("match_score_api", args=[self.match.id])
        self.assertFalse(self.client.get(score_api).json()["can_undo"])

        self.set_cricket_lineup()
        self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {"action": "run_1", "team_id": str(self.match.home_team_id)},
        )
        self.assertTrue(self.client.get(score_api).json()["can_undo"])

        self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {"action": "undo"},
        )
        self.assertFalse(self.client.get(score_api).json()["can_undo"])

    def test_cricket_score_action_updates_database(self):
        self.set_profile_session(self.staff)
        response = self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {
                "action": "set_cricket_players",
                "batting_team_id": str(self.match.home_team_id),
                "striker_id": str(self.match.home_team.captain_id),
                "non_striker_id": str(self.second_batter.id),
                "bowler_id": str(self.match.away_team.captain_id),
            },
        )
        self.assertEqual(response.status_code, 302)
        self.match.refresh_from_db()
        self.assertEqual(
            self.match.sport_state["cricket"]["striker_id"],
            self.match.home_team.captain_id,
        )
        response = self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {"action": "run_4", "team_id": str(self.match.home_team_id)},
        )
        self.assertEqual(response.status_code, 302)
        self.match.refresh_from_db()
        self.assertEqual(self.match.home_score, 4)
        self.assertEqual(self.match.home_statistics["balls"], 1)
        batter_score = self.match.sport_state["cricket"]["batter_scores"]
        self.assertEqual(batter_score[str(self.match.home_team.captain_id)]["runs"], 4)
        self.assertEqual(batter_score[str(self.match.home_team.captain_id)]["fours"], 1)
        bowler_stats = self.match.sport_state["cricket"]["bowler_stats"]
        self.assertEqual(bowler_stats[str(self.match.away_team.captain_id)]["runs_conceded"], 4)
        self.assertEqual(bowler_stats[str(self.match.away_team.captain_id)]["economy"], 24)

    def test_ajax_cricket_score_action_returns_json_without_redirect(self):
        self.set_profile_session(self.staff)
        self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {
                "action": "set_cricket_players",
                "batting_team_id": str(self.match.home_team_id),
                "striker_id": str(self.match.home_team.captain_id),
                "non_striker_id": str(self.second_batter.id),
                "bowler_id": str(self.match.away_team.captain_id),
            },
        )

        response = self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {"action": "run_4", "team_id": str(self.match.home_team_id)},
            HTTP_ACCEPT="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"])
        self.assertEqual(response.json()["messages"][0]["text"], "Live score updated.")
        self.match.refresh_from_db()
        self.assertEqual(self.match.home_score, 4)

    def test_wide_and_no_ball_capture_run_details_and_bowler_figures(self):
        self.set_profile_session(self.staff)
        self.set_cricket_lineup()

        self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {
                "action": "wide",
                "team_id": str(self.match.home_team_id),
                "extra_runs": "2",
            },
        )
        self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {
                "action": "no_ball",
                "team_id": str(self.match.home_team_id),
                "extra_runs": "2",
            },
        )

        self.match.refresh_from_db()
        state = self.match.sport_state["cricket"]
        striker_stats = state["batter_scores"][str(self.match.home_team.captain_id)]
        bowler_stats = state["bowler_stats"][str(self.match.away_team.captain_id)]
        self.assertEqual(self.match.home_score, 6)
        self.assertEqual(self.match.home_statistics["balls"], 0)
        self.assertEqual(self.match.home_statistics["extras"], 4)
        self.assertEqual(
            self.match.home_statistics["extras_by_type"],
            {"wides": 3, "no_balls": 1},
        )
        self.assertEqual(striker_stats["runs"], 2)
        self.assertEqual(striker_stats["balls"], 1)
        self.assertEqual(bowler_stats["runs_conceded"], 6)
        self.assertEqual(bowler_stats["balls"], 0)
        self.assertEqual(state["current_over_extras"], ["Wd+2", "Nb+2"])

    def test_byes_score_as_extras_without_conceding_bowler_runs(self):
        self.set_profile_session(self.staff)
        self.set_cricket_lineup()

        response = self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {
                "action": "bye",
                "team_id": str(self.match.home_team_id),
                "extra_runs": "2",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.match.refresh_from_db()
        self.assertEqual(self.match.home_score, 2)
        self.assertEqual(self.match.home_statistics["balls"], 1)
        self.assertEqual(
            self.match.sport_state["cricket"]["bowler_stats"][
                str(self.match.away_team.captain_id)
            ]["runs_conceded"],
            0,
        )

    def test_leg_bye_defaults_to_one_run_and_scores_as_an_extra(self):
        self.set_profile_session(self.staff)
        self.set_cricket_lineup()

        response = self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {
                "action": "leg_bye",
                "team_id": str(self.match.home_team_id),
            },
            HTTP_ACCEPT="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.match.refresh_from_db()
        self.assertEqual(self.match.home_score, 1)
        self.assertEqual(self.match.home_statistics["balls"], 1)
        self.assertEqual(self.match.home_statistics["extras"], 1)
        self.assertEqual(self.match.home_statistics["extras_by_type"], {"leg_byes": 1})
        state = self.match.sport_state["cricket"]
        self.assertEqual(state["batter_scores"][str(self.match.home_team.captain_id)]["balls"], 1)
        self.assertEqual(
            state["bowler_stats"][str(self.match.away_team.captain_id)]["runs_conceded"],
            0,
        )

    def test_run_out_is_audited_and_requires_an_incoming_batter(self):
        incoming_batter = UserProfile.objects.create(
            username="scoring.incoming.batter",
            full_name="Incoming Batter",
            email="scoring.incoming@example.com",
            role="player",
            sport="cricket",
        )
        TeamMembership.objects.create(
            team=self.match.home_team,
            player=incoming_batter,
            status="approved",
        )
        self.set_profile_session(self.staff)
        self.set_cricket_lineup()

        response = self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {
                "action": "wicket",
                "team_id": str(self.match.home_team_id),
                "wicket_type": "run_out",
                "dismissed_batter_id": str(self.second_batter.id),
            },
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 200)

        self.match.refresh_from_db()
        state = self.match.sport_state["cricket"]
        self.assertEqual(self.match.home_statistics["wickets"], 1)
        self.assertTrue(state["awaiting_batter"])
        self.assertEqual(state["awaiting_batter_id"], self.second_batter.id)
        self.assertTrue(state["batter_scores"][str(self.second_batter.id)]["out"])
        self.assertEqual(
            state["bowler_stats"][str(self.match.away_team.captain_id)]["wickets"],
            0,
        )
        run_out_event = self.match.score_events.get(action="wicket")
        self.assertEqual(run_out_event.metadata["wicket_type"], "run_out")
        self.assertEqual(
            run_out_event.metadata["dismissed_batter_id"],
            self.second_batter.id,
        )

        blocked_response = self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {"action": "run_1", "team_id": str(self.match.home_team_id)},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(blocked_response.status_code, 400)
        self.assertIn("incoming batter", blocked_response.json()["messages"][0]["text"])

        lineup_response = self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {
                "action": "set_cricket_players",
                "batting_team_id": str(self.match.home_team_id),
                "striker_id": str(self.match.home_team.captain_id),
                "non_striker_id": str(incoming_batter.id),
                "bowler_id": str(self.match.away_team.captain_id),
                "overs_limit": "20",
            },
        )
        self.assertEqual(lineup_response.status_code, 302)
        self.match.refresh_from_db()
        self.assertFalse(self.match.sport_state["cricket"]["awaiting_batter"])
        self.assertIsNone(self.match.sport_state["cricket"]["awaiting_batter_id"])

    def test_innings_limit_stops_scoring_and_starts_second_innings_with_target(self):
        away_batter = UserProfile.objects.create(
            username="scoring.away.batter",
            full_name="Away Batter",
            email="scoring.away.batter@example.com",
            role="player",
            sport="cricket",
        )
        TeamMembership.objects.create(
            team=self.match.away_team,
            player=away_batter,
            status="approved",
        )
        self.set_profile_session(self.staff)
        self.set_cricket_lineup(overs_limit=1)

        for _ in range(6):
            self.client.post(
                reverse("scoring_match", args=[self.match.id]),
                {"action": "run_0", "team_id": str(self.match.home_team_id)},
            )

        self.match.refresh_from_db()
        first_innings_state = self.match.sport_state["cricket"]
        self.assertTrue(first_innings_state["innings_complete"])
        self.assertEqual(self.match.home_statistics["balls"], 6)
        blocked_response = self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {"action": "run_1", "team_id": str(self.match.home_team_id)},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(blocked_response.status_code, 400)

        response = self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {"action": "start_second_innings"},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.match.refresh_from_db()
        second_innings = self.match.sport_state["cricket"]
        self.assertEqual(second_innings["innings_number"], 2)
        self.assertEqual(second_innings["batting_team_id"], self.match.away_team_id)
        self.assertEqual(second_innings["target"], self.match.home_score + 1)
        self.assertIsNone(second_innings["striker_id"])

        self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {
                "action": "set_cricket_players",
                "batting_team_id": str(self.match.away_team_id),
                "striker_id": str(self.match.away_team.captain_id),
                "non_striker_id": str(away_batter.id),
                "bowler_id": str(self.match.home_team.captain_id),
                "overs_limit": "1",
            },
        )
        self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {"action": "run_1", "team_id": str(self.match.away_team_id)},
        )
        self.match.refresh_from_db()
        second_innings = self.match.sport_state["cricket"]
        self.assertTrue(second_innings["innings_complete"])
        self.assertEqual(second_innings["innings_completion_reason"], "target")
        self.assertEqual(self.match.away_score, 1)
        self.assertEqual(self.match.status, "completed")
        self.assertEqual(
            self.match.result_summary,
            f"{self.match.away_team.name} won by 1 wicket",
        )
        self.assertEqual(self.match.winner, self.match.away_team)
        staff_match_page = self.client.get(reverse("scoring_match", args=[self.match.id]))
        self.assertContains(staff_match_page, f"Winner: {self.match.away_team.name}")
        self.assertContains(staff_match_page, 'id="scoring-dashboard-tools" hidden')
        self.assertContains(staff_match_page, 'id="public-home-team-role"')
        self.assertContains(staff_match_page, 'id="public-away-team-role"')
        self.assertContains(staff_match_page, "Batting team")
        self.assertContains(staff_match_page, "Bowling team")
        self.assertContains(
            staff_match_page,
            '<details class="cricket-full-scorecard" id="public-full-scorecard" open>',
        )
        completed_dashboard = self.client.get(
            reverse("scoring_matches_dashboard"),
            {"status": "completed"},
        )
        self.assertContains(
            completed_dashboard,
            f"Winner: {self.match.away_team.name}",
        )

    def test_scoring_dashboard_recovers_finished_innings_as_completed(self):
        self.match.status = "live"
        self.match.home_score = 10
        self.match.away_score = 11
        self.match.sport_state = {
            "cricket": {
                "innings_number": 2,
                "innings_complete": True,
                "innings_completion_reason": "target",
                "batting_team_id": self.match.away_team_id,
                "max_wickets": 10,
            },
        }
        self.match.save(update_fields=[
            "status", "home_score", "away_score", "sport_state",
        ])
        self.set_profile_session(self.staff)

        response = self.client.get(
            reverse("scoring_matches_dashboard"),
            {"status": "completed"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"Winner: {self.match.away_team.name}")
        self.match.refresh_from_db()
        self.assertEqual(self.match.status, "completed")

    def test_bowler_must_change_before_the_next_over(self):
        self.set_profile_session(self.staff)
        self.set_cricket_lineup()
        for _ in range(6):
            self.client.post(
                reverse("scoring_match", args=[self.match.id]),
                {"action": "run_0", "team_id": str(self.match.home_team_id)},
            )

        response = self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {"action": "run_1", "team_id": str(self.match.home_team_id)},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("next bowler", response.json()["messages"][0]["text"])

    def test_all_supported_non_cricket_sports_persist_typed_scoring_events(self):
        self.set_profile_session(self.staff)
        cases = [
            ("football", "football_goal", 1, "Goal"),
            ("volleyball", "service_ace", 1, "Service ace"),
            ("basketball", "three_point", 3, "3-point basket"),
            ("tennis", "ace", 1, "Ace"),
            ("pickleball", "winner", 1, "Winner"),
            ("badminton", "point", 1, "Point"),
            ("table_tennis", "ace", 1, "Ace"),
        ]
        expected_score = 0
        for sport, action, points, label in cases:
            self.match.sport = sport
            self.match.save(update_fields=["sport"])
            if sport == "football":
                self.client.post(
                    reverse("scoring_match", args=[self.match.id]),
                    {"action": "start"},
                )
            page = self.client.get(reverse("scoring_match", args=[self.match.id]))
            self.assertContains(page, f'value="{action}"')
            if sport == "football":
                self.assertContains(page, 'name="scorer_id"')
                self.assertContains(page, 'name="minute"')
            response = self.client.post(
                reverse("scoring_match", args=[self.match.id]),
                {
                    "action": action,
                    "team_id": str(self.match.home_team_id),
                    **({
                        "goal_type": "goal",
                        "scorer_id": str(self.match.home_team.captain_id),
                        "minute": "1",
                    } if sport == "football" else {}),
                },
                HTTP_ACCEPT="application/json",
            )
            self.assertEqual(response.status_code, 200)
            expected_score += points
            self.match.refresh_from_db()
            score_event = self.match.score_events.filter(action=action).first()
            self.assertEqual(score_event.runs, points)
            self.assertEqual(score_event.metadata["sport_event"], label)
        self.assertEqual(self.match.home_score, expected_score)
        self.assertEqual(
            self.match.home_statistics["scoring_events"]["three_point"],
            1,
        )

    def test_football_goal_types_record_scorer_minute_and_correct_team(self):
        self.match.sport = "football"
        self.match.sport_state = {
            "football_clock": {
                "phase": "first_half",
                "elapsed_seconds": 80 * 60,
                "running": False,
                "started_at": None,
            }
        }
        self.match.save(update_fields=["sport", "sport_state"])
        self.set_profile_session(self.staff)
        match_url = reverse("scoring_match", args=[self.match.id])
        self.client.post(match_url, {"action": "start"})
        goals = [
            ("goal", self.match.home_team_id, self.match.home_team.captain_id, "12"),
            ("penalty", self.match.home_team_id, self.match.home_team.captain_id, "45+2"),
            ("own_goal", self.match.home_team_id, self.match.away_team.captain_id, "78"),
        ]

        for goal_type, credited_team_id, scorer_id, minute in goals:
            response = self.client.post(
                match_url,
                {
                    "action": "football_goal",
                    "team_id": str(credited_team_id),
                    "goal_type": goal_type,
                    "scorer_id": str(scorer_id),
                    "minute": minute,
                },
                HTTP_ACCEPT="application/json",
            )
            self.assertEqual(response.status_code, 200)

        self.match.refresh_from_db()
        self.assertEqual(self.match.home_score, 3)
        self.assertEqual(self.match.away_score, 0)
        self.assertEqual(
            list(
                self.match.score_events.order_by("id").values_list(
                    "metadata__goal_type", flat=True
                )
            ),
            ["goal", "penalty", "own_goal"],
        )
        own_goal_event = self.match.score_events.filter(
            metadata__goal_type="own_goal"
        ).first()
        self.assertEqual(own_goal_event.team_id, self.match.home_team_id)
        self.assertEqual(
            own_goal_event.metadata["scorer_team"],
            self.match.away_team.name,
        )
        self.assertEqual(own_goal_event.metadata["goal_minute"], "78")

        detail_page = self.client.get(reverse("match_detail", args=[self.match.id]))
        self.assertContains(detail_page, "Home Captain")
        self.assertContains(detail_page, "45+2")
        self.assertContains(detail_page, "Own goal")
        score_data = self.client.get(
            reverse("match_score_api", args=[self.match.id])
        ).json()
        own_goal_event_data = next(
            event for event in score_data["events"]
            if event["sport_event"] == "Own goal"
        )
        self.assertEqual(own_goal_event_data["scorer_name"], "Away Captain")
        self.assertEqual(own_goal_event_data["goal_minute"], "78")
        timeline_goal = next(
            event for event in score_data["football_timeline"]
            if event["label"] == "Penalty goal"
        )
        self.assertIn("Home Captain", timeline_goal["description"])
        self.assertIn("45+2", timeline_goal["description"])

        invalid_minute = self.client.post(
            match_url,
            {
                "action": "football_goal",
                "team_id": str(self.match.home_team_id),
                "goal_type": "goal",
                "scorer_id": str(self.match.home_team.captain_id),
                "minute": "121",
            },
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(invalid_minute.status_code, 400)
        self.assertIn("valid match minute", invalid_minute.json()["messages"][0]["text"])

        invalid_scorer = self.client.post(
            match_url,
            {
                "action": "football_goal",
                "team_id": str(self.match.home_team_id),
                "goal_type": "goal",
                "scorer_id": str(self.match.away_team.captain_id),
                "minute": "80",
            },
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(invalid_scorer.status_code, 400)
        self.assertIn("active goal scorer", invalid_scorer.json()["messages"][0]["text"])
        self.assertEqual(self.match.home_score, 3)

    def test_football_goal_forms_are_team_specific_and_credit_the_selected_side(self):
        self.match.sport = "football"
        self.match.save(update_fields=["sport"])
        self.set_profile_session(self.staff)
        match_url = reverse("scoring_match", args=[self.match.id])

        page = self.client.get(match_url)
        page_html = page.content.decode()
        self.assertEqual(page_html.count("data-football-goal-form"), 2)
        self.assertIn(
            f'data-credited-team-id="{self.match.home_team_id}" '
            f'data-opposing-team-id="{self.match.away_team_id}"',
            page_html,
        )
        self.assertIn(
            f'data-credited-team-id="{self.match.away_team_id}" '
            f'data-opposing-team-id="{self.match.home_team_id}"',
            page_html,
        )

        self.client.post(match_url, {"action": "start"})
        response = self.client.post(
            match_url,
            {
                "action": "football_goal",
                "team_id": str(self.match.away_team_id),
                "goal_type": "goal",
                "scorer_id": str(self.match.away_team.captain_id),
                "minute": "1",
            },
            HTTP_ACCEPT="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.match.refresh_from_db()
        self.assertEqual(self.match.home_score, 0)
        self.assertEqual(self.match.away_score, 1)

    def test_football_goal_cannot_be_recorded_ahead_of_the_match_clock(self):
        self.match.sport = "football"
        self.match.sport_state = {
            "football_clock": {
                "phase": "first_half",
                "elapsed_seconds": 3 * 60,
                "running": False,
                "started_at": None,
            }
        }
        self.match.save(update_fields=["sport", "sport_state"])
        self.set_profile_session(self.staff)
        match_url = reverse("scoring_match", args=[self.match.id])
        self.client.post(match_url, {"action": "start"})

        future_goal = self.client.post(
            match_url,
            {
                "action": "football_goal",
                "team_id": str(self.match.home_team_id),
                "goal_type": "goal",
                "scorer_id": str(self.match.home_team.captain_id),
                "minute": "5",
            },
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(future_goal.status_code, 400)
        self.assertIn(
            "cannot be ahead of the match clock",
            future_goal.json()["messages"][0]["text"],
        )
        self.match.refresh_from_db()
        self.assertEqual(self.match.home_score, 0)

        current_goal = self.client.post(
            match_url,
            {
                "action": "football_goal",
                "team_id": str(self.match.home_team_id),
                "goal_type": "goal",
                "scorer_id": str(self.match.home_team.captain_id),
                "minute": "3",
            },
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(current_goal.status_code, 200)
        self.match.refresh_from_db()
        self.assertEqual(self.match.home_score, 1)

    def test_football_goals_are_locked_until_the_clock_is_running(self):
        self.match.sport = "football"
        self.match.save(update_fields=["sport"])
        self.set_profile_session(self.staff)
        match_url = reverse("scoring_match", args=[self.match.id])
        goal = {
            "action": "football_goal",
            "team_id": str(self.match.home_team_id),
            "goal_type": "goal",
            "scorer_id": str(self.match.home_team.captain_id),
            "minute": "1",
        }

        scheduled_page = self.client.get(match_url)
        self.assertContains(scheduled_page, "Start the match before recording a goal.")
        rejected_before_start = self.client.post(
            match_url,
            goal,
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(rejected_before_start.status_code, 400)
        self.assertIn(
            "Start the match",
            rejected_before_start.json()["messages"][0]["text"],
        )

        self.client.post(match_url, {"action": "start"})
        self.client.post(match_url, {"action": "football_clock_pause"})
        rejected_while_paused = self.client.post(
            match_url,
            goal,
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(rejected_while_paused.status_code, 400)
        self.assertIn(
            "Resume the football clock",
            rejected_while_paused.json()["messages"][0]["text"],
        )

        self.client.post(match_url, {"action": "football_half_time"})
        rejected_at_half_time = self.client.post(
            match_url,
            goal,
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(rejected_at_half_time.status_code, 400)
        self.assertIn(
            "Start the second half",
            rejected_at_half_time.json()["messages"][0]["text"],
        )

        self.client.post(match_url, {"action": "football_start_second_half"})
        allowed_in_second_half = self.client.post(
            match_url,
            goal,
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(allowed_in_second_half.status_code, 200)
        self.match.refresh_from_db()
        self.assertEqual(self.match.home_score, 1)

    def test_undo_restores_score_and_records_the_corrected_action(self):
        self.set_profile_session(self.staff)
        self.set_cricket_lineup()
        self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {"action": "run_4", "team_id": str(self.match.home_team_id)},
        )

        response = self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {"action": "undo"},
            HTTP_ACCEPT="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.match.refresh_from_db()
        self.assertEqual(self.match.home_score, 0)
        self.assertTrue(self.match.score_events.get(action="run_4").is_correction)
        correction = self.match.score_events.get(action="undo")
        self.assertTrue(correction.is_correction)
        self.assertEqual(correction.metadata["corrected_action"], "run_4")
        score_data = self.client.get(
            reverse("match_score_api", args=[self.match.id])
        ).json()
        self.assertTrue(score_data["events"][0]["is_correction"])
        self.assertEqual(score_data["events"][0]["correction_action"], "run_4")
        self.assertTrue(score_data["events"][1]["was_corrected"])

    def test_ajax_scoring_validation_returns_json_error(self):
        self.set_profile_session(self.staff)

        response = self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {"action": "run_4", "team_id": str(self.match.home_team_id)},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["success"])
        self.assertIn("Set the batting team", response.json()["messages"][0]["text"])

    def test_cricket_lineup_rejects_players_from_wrong_team(self):
        self.set_profile_session(self.staff)
        response = self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {
                "action": "set_cricket_players",
                "batting_team_id": str(self.match.home_team_id),
                "striker_id": str(self.match.away_team.captain_id),
                "non_striker_id": str(self.second_batter.id),
                "bowler_id": str(self.match.away_team.captain_id),
            },
        )
        self.assertEqual(response.status_code, 302)
        self.match.refresh_from_db()
        self.assertNotIn("cricket", self.match.sport_state)

    def test_completed_cricket_scoreboard_shows_winner_and_opens_scorecard(self):
        self.match.status = "completed"
        self.match.home_score = 3
        self.match.away_score = 1
        self.match.save(update_fields=["status", "home_score", "away_score"])

        public_client = Client()
        match_page = public_client.get(reverse("match_detail", args=[self.match.id]))
        self.assertEqual(match_page.status_code, 200)
        page_html = match_page.content.decode()
        self.assertIn("Winner: Home XI", page_html)
        self.assertIn(
            '<details class="cricket-full-scorecard" id="public-full-scorecard" open>',
            page_html,
        )
        self.assertIn(
            'id="public-over-tracker" aria-live="polite" hidden',
            page_html,
        )
        self.assertIn(
            'id="public-scoreboard-players" hidden',
            page_html,
        )
        self.assertIn('data-hide-after-completion="true" hidden', page_html)

        score_response = public_client.get(reverse("match_score_api", args=[self.match.id]))
        self.assertEqual(score_response.status_code, 200)
        self.assertEqual(score_response.json()["winner"], "Home XI")
        self.assertContains(match_page, 'data-match-winner="true"')
        self.assertContains(match_page, "/static/js/match-celebration.js")

        self.set_profile_session(self.staff)
        staff_page = self.client.get(reverse("scoring_match", args=[self.match.id]))
        self.assertEqual(staff_page.status_code, 200)
        self.assertContains(staff_page, "Winner: Home XI")
        self.assertContains(staff_page, 'id="scoring-dashboard-tools" hidden')
        self.assertContains(staff_page, "/static/js/match-celebration.js")

    def test_public_cricket_scoreboard_shows_live_score_and_players(self):
        self.set_profile_session(self.staff)
        self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {
                "action": "set_cricket_players",
                "batting_team_id": str(self.match.home_team_id),
                "striker_id": str(self.match.home_team.captain_id),
                "non_striker_id": str(self.second_batter.id),
                "bowler_id": str(self.match.away_team.captain_id),
            },
        )
        for action in ("run_1", "run_0", "run_4"):
            self.client.post(
                reverse("scoring_match", args=[self.match.id]),
                {"action": action, "team_id": str(self.match.home_team_id)},
            )
        self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {"action": "wide", "team_id": str(self.match.home_team_id)},
        )

        public_client = Client()
        match_page = public_client.get(reverse("match_detail", args=[self.match.id]))
        self.assertEqual(match_page.status_code, 200)
        self.assertContains(match_page, 'id="public-cricket-scoreboard"')
        self.assertContains(match_page, 'id="site-confirm-dialog"')
        self.assertContains(match_page, "Full scorecard")
        self.assertContains(match_page, 'id="public-innings-scorecard-1"')
        self.assertContains(match_page, 'id="public-innings-scorecard-2"')
        self.assertContains(match_page, 'id="public-batting-scorecard-1"')
        self.assertContains(match_page, 'id="public-bowling-scorecard-1"')
        self.assertContains(match_page, 'id="public-batting-scorecard-2"')
        self.assertContains(match_page, 'id="public-bowling-scorecard-2"')
        self.assertContains(match_page, 'id="public-match-live-indicator"')
        self.assertNotContains(match_page, "scoring-score-form")
        self.assertContains(match_page, "6/0")
        self.assertContains(match_page, "Over 1 · 3/6 balls")
        self.assertContains(match_page, "3 balls pending")
        self.assertContains(match_page, "/static/js/cricket-scoreboard.js")
        self.assertEqual(match_page.content.decode().count('class="cricket-over-ball '), 4)
        self.assertContains(match_page, "Home Captain")
        self.assertContains(match_page, "Away Captain")
        self.assertContains(match_page, 'id="public-home-team-role"')
        self.assertContains(match_page, 'id="public-away-team-role"')
        self.assertContains(match_page, "Batting team")
        self.assertContains(match_page, "Bowling team")
        self.assertNotContains(match_page, "Save batting and bowling lineup")

        score_response = public_client.get(reverse("match_score_api", args=[self.match.id]))
        self.assertEqual(score_response.status_code, 200)
        score_data = score_response.json()
        self.assertEqual(score_data["home_score"], 6)
        self.assertEqual(score_data["home_statistics"]["run_rate"], 12.0)
        self.assertEqual(score_data["current_over_balls"], ["1", "0", "4"])
        self.assertEqual(score_data["current_over_extras"], ["Wd"])
        self.assertEqual(
            score_data["recent_deliveries"],
            [
                {"marker": "1", "over": 1, "innings": 1},
                {"marker": "0", "over": 1, "innings": 1},
                {"marker": "4", "over": 1, "innings": 1},
                {"marker": "Wd", "over": 1, "innings": 1},
            ],
        )
        self.assertEqual(
            score_data["cricket_players"][str(self.match.home_team.captain_id)],
            "Home Captain",
        )
        self.assertEqual(
            score_data["batting_team_by_innings"],
            {"1": self.match.home_team_id, "2": self.match.away_team_id},
        )
        for action in ("run_0", "run_0", "run_0"):
            self.client.post(
                reverse("scoring_match", args=[self.match.id]),
                {"action": action, "team_id": str(self.match.home_team_id)},
            )
        next_bowler = UserProfile.objects.create(
            username="scoring.next.bowler",
            full_name="Next Bowler",
            email="scoring.next.bowler@example.com",
            role="player",
            sport="cricket",
        )
        TeamMembership.objects.create(
            team=self.match.away_team,
            player=next_bowler,
            status="approved",
        )
        self.match.refresh_from_db()
        cricket_state = self.match.sport_state["cricket"]
        self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {
                "action": "set_cricket_players",
                "batting_team_id": str(self.match.home_team_id),
                "striker_id": str(cricket_state["striker_id"]),
                "non_striker_id": str(cricket_state["non_striker_id"]),
                "bowler_id": str(next_bowler.id),
                "overs_limit": "20",
            },
        )
        self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {"action": "run_1", "team_id": str(self.match.home_team_id)},
        )
        score_data = public_client.get(
            reverse("match_score_api", args=[self.match.id])
        ).json()
        self.assertEqual(score_data["current_over_balls"], ["1"])
        self.assertEqual(
            score_data["recent_deliveries"][-1],
            {"marker": "1", "over": 2, "innings": 1},
        )

    def test_run_rates_and_scorecard_data_are_correct_across_both_innings(self):
        self.set_profile_session(self.staff)
        self.set_cricket_lineup(overs_limit=1)
        for _ in range(6):
            self.client.post(
                reverse("scoring_match", args=[self.match.id]),
                {"action": "run_1", "team_id": str(self.match.home_team_id)},
            )

        self.match.refresh_from_db()
        self.assertEqual(self.match.home_statistics["run_rate"], 6.0)
        self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {"action": "start_second_innings"},
        )
        away_batter = UserProfile.objects.create(
            username="scoring.away.batter",
            full_name="Away Batter",
            email="scoring.away.batter@example.com",
            role="player",
            sport="cricket",
        )
        TeamMembership.objects.create(
            team=self.match.away_team,
            player=away_batter,
            status="approved",
        )
        self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {
                "action": "set_cricket_players",
                "batting_team_id": str(self.match.away_team_id),
                "striker_id": str(self.match.away_team.captain_id),
                "non_striker_id": str(away_batter.id),
                "bowler_id": str(self.match.home_team.captain_id),
                "overs_limit": "1",
            },
        )
        score_api = reverse("match_score_api", args=[self.match.id])
        initial_chase = self.client.get(score_api).json()
        self.assertEqual(initial_chase["required_run_rate"], 7.0)
        self.assertEqual(
            initial_chase["batting_team_by_innings"],
            {"1": self.match.home_team_id, "2": self.match.away_team_id},
        )
        self.assertEqual(
            initial_chase["cricket_players"][str(away_batter.id)],
            "Away Batter",
        )
        self.client.post(
            reverse("scoring_match", args=[self.match.id]),
            {"action": "run_1", "team_id": str(self.match.away_team_id)},
        )
        chase = self.client.get(score_api).json()
        self.assertEqual(chase["away_statistics"]["run_rate"], 6.0)
        self.assertEqual(chase["required_run_rate"], 7.2)
        self.assertEqual(
            chase["sport_state"]["cricket"]["batting_order_by_innings"],
            {
                "1": [
                    self.match.home_team.captain_id,
                    self.second_batter.id,
                ],
                "2": [
                    self.match.away_team.captain_id,
                    away_batter.id,
                ],
            },
        )
        self.assertEqual(
            chase["sport_state"]["cricket"]["batter_scores"][
                str(self.match.home_team.captain_id)
            ]["innings"],
            1,
        )

    def test_organizer_creates_staff_with_chosen_password_once(self):
        self.set_profile_session(self.organizer)
        response = self.client.post(
            reverse("tournament_detail", args=[self.match.tournament_id]),
            {
                "action": "create_scoring_staff",
                "staff_name": "New Scoring Staff",
                "staff_email": "new.scoring.staff@example.com",
                "staff_username": "simplelogin",
                "staff_password": "simplelogin",
            },
        )
        self.assertEqual(response.status_code, 302)
        staff = UserProfile.objects.get(email="new.scoring.staff@example.com")
        self.assertEqual(staff.scoring_staff_owner_id, self.organizer.id)
        self.assertEqual(staff.username, "simplelogin")
        self.assertTrue(staff.user.check_password("simplelogin"))
        detail = self.client.get(reverse("tournament_detail", args=[self.match.tournament_id]))
        self.assertNotContains(detail, "simplelogin")
        assignment_response = self.client.post(
            reverse("tournament_detail", args=[self.match.tournament_id]),
            {
                "action": "assign_scoring_staff",
                "match_id": str(self.match.id),
                "staff_id": str(staff.id),
            },
        )
        self.assertEqual(assignment_response.status_code, 302)
        match_page = self.client.get(reverse("match_detail", args=[self.match.id]))
        self.assertContains(match_page, "New Scoring Staff")
        self.assertContains(match_page, "simplelogin")
        self.assertContains(match_page, "new.scoring.staff@example.com")
        self.assertContains(match_page, "Password:")
        self.assertContains(match_page, "simplelogin</code>")
        refreshed_match_page = self.client.get(
            reverse("match_detail", args=[self.match.id])
        )
        self.assertNotContains(refreshed_match_page, "simplelogin</code>")
        self.assertNotContains(refreshed_match_page, "Set or reset staff password")
        login_client = Client()
        login_response = login_client.post(
            reverse("login"),
            {"email": "simplelogin", "password": "simplelogin"},
        )
        self.assertRedirects(login_response, reverse("scoring_dashboard"))
