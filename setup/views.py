from datetime import date

from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login as auth_login, logout as auth_logout
from django.contrib.auth.hashers import make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date
from django.utils import timezone
import secrets
import time
from smtplib import SMTPException
from django.core.mail import send_mail
from .forms import ProfilePhotoForm, TeamForm
from .models import (
    Match,
    PlayerStatistic,
    Team,
    TeamMembership,
    TournamentRegistration,
    UserProfile,
)


PASSWORD_RESET_OTP_KEY = "password_reset_otp"
PASSWORD_RESET_OTP_EXPIRY_KEY = "password_reset_otp_expiry"
PASSWORD_RESET_EMAIL_KEY = "password_reset_email"
PASSWORD_RESET_VERIFIED_KEY = "password_reset_verified"
PASSWORD_RESET_OTP_TTL = 59


def home(request):
    return render(request, "index.html")


def profile(request):
    user_id = request.session.get("user_id")
    if not user_id:
        messages.info(request, "Please log in to view your profile.")
        return redirect("login")

    user_profile = UserProfile.objects.filter(id=user_id).first()
    if user_profile is None or not user_profile.is_active:
        request.session.pop("user_id", None)
        messages.error(request, "Your account is unavailable. Please log in again.")
        return redirect("login")

    if request.method == "POST":
        if request.POST.get("action") == "upload_photo":
            photo_form = ProfilePhotoForm(request.POST, request.FILES)
            if photo_form.is_valid() and photo_form.cleaned_data.get("photo"):
                user_profile.photo = photo_form.cleaned_data["photo"]
                user_profile.save(update_fields=["photo"])
                messages.success(request, "Profile photo updated.")
            else:
                if photo_form.errors:
                    for error in photo_form.errors.get("photo", []):
                        messages.error(request, error)
                else:
                    messages.error(request, "Choose an image to upload.")
            return redirect("profile")

        phone = (request.POST.get("phone") or "").strip()
        sport = (request.POST.get("sport") or "").strip()
        allowed_sports = dict(UserProfile.SPORT_CHOICES)
        has_error = False

        if len(phone) > 15:
            messages.error(request, "Phone number must be 15 characters or fewer.")
            has_error = True
        if sport and sport not in allowed_sports:
            messages.error(request, "Select a valid sport.")
            has_error = True

        updates = {"phone": phone, "sport": sport}
        if user_profile.role in {"player", "captain"}:
            date_of_birth_value = (request.POST.get("date_of_birth") or "").strip()
            date_of_birth = parse_date(date_of_birth_value) if date_of_birth_value else None
            position = (request.POST.get("position") or "").strip()
            team_name = (request.POST.get("team_name") or "").strip()
            allowed_positions = dict(UserProfile.SPORT_POSITION_CHOICES.get(sport, []))
            if date_of_birth_value and date_of_birth is None:
                messages.error(request, "Enter a valid date of birth.")
                has_error = True
            elif date_of_birth and date_of_birth >= date.today():
                messages.error(request, "Date of birth must be in the past.")
                has_error = True
            if position and position not in allowed_positions:
                messages.error(request, "Choose a playing position that matches your selected sport.")
                has_error = True
            if len(position) > 100 or len(team_name) > 120:
                messages.error(request, "Position or team name is too long.")
                has_error = True
            updates.update({
                "date_of_birth": date_of_birth,
                "position": position,
                "team_name": team_name,
            })

        if user_profile.role == "organizer":
            organization_name = (request.POST.get("organization_name") or "").strip()
            if len(organization_name) > 150:
                messages.error(request, "Organization name must be 150 characters or fewer.")
                has_error = True
            updates["organization_name"] = organization_name

        if not has_error:
            for field, value in updates.items():
                setattr(user_profile, field, value)
            user_profile.save(update_fields=list(updates))
            messages.success(request, "Profile updated successfully.")

    membership_team_ids = TeamMembership.objects.filter(
        player=user_profile,
        status="approved",
    ).values_list("team_id", flat=True)
    career_statistics = PlayerStatistic.objects.filter(
        player=user_profile,
        tournament__isnull=True,
    ).first()
    career_win_percentage = (
        round(100 * career_statistics.wins / career_statistics.matches_played, 1)
        if career_statistics and career_statistics.matches_played
        else 0
    )
    return render(request, "profile.html", {
        "profile": user_profile,
        "sports": UserProfile.SPORT_CHOICES,
        "sport_positions": UserProfile.SPORT_POSITION_CHOICES,
        "is_player_or_captain": user_profile.role in {"player", "captain"},
        "is_organizer": user_profile.role == "organizer",
        "my_teams": Team.objects.filter(id__in=membership_team_ids).select_related("captain"),
        "my_tournaments": TournamentRegistration.objects.filter(
            team__memberships__player=user_profile,
            team__memberships__status="approved",
            status="approved",
            payment_status="paid",
        ).select_related("tournament", "team").distinct(),
        "my_matches": Match.objects.filter(
            (
                Q(home_team_id__in=membership_team_ids)
                | Q(away_team_id__in=membership_team_ids)
            )
            & (
                Q(status="live")
                | Q(status="scheduled", scheduled_at__gte=timezone.now())
            )
        ).select_related("tournament", "home_team", "away_team").order_by("scheduled_at")[:8],
        "career_statistics": career_statistics,
        "career_win_percentage": career_win_percentage,
    })


def teams(request):
    current_profile = (
        _get_current_profile(request) if request.session.get("user_id") else None
    )
    if request.method == "POST" and current_profile is None:
        return redirect("login")

    form = TeamForm()
    if request.method == "POST":
        if current_profile.role != "captain":
            messages.error(request, "Only team captains can create teams.")
            return redirect("teams")
        form = TeamForm(request.POST, request.FILES)
        if form.is_valid():
            team = form.save(commit=False)
            team.captain = current_profile
            with transaction.atomic():
                team.save()
                TeamMembership.objects.create(
                    team=team,
                    player=current_profile,
                    status="approved",
                )
            messages.success(request, f"{team.name} has been created.")
            return redirect("team_detail", team_id=team.id)

    return render(request, "teams.html", {
        "teams": Team.objects.select_related("captain").filter(is_synthetic=False),
        "form": form,
        "profile": current_profile,
    })


def team_detail(request, team_id):
    current_profile = (
        _get_current_profile(request) if request.session.get("user_id") else None
    )
    if request.method == "POST" and current_profile is None:
        return redirect("login")

    team = get_object_or_404(
        Team.objects.select_related("captain").prefetch_related(
            "memberships__player"
        ),
        id=team_id,
        is_synthetic=False,
    )
    membership = (
        TeamMembership.objects.filter(team=team, player=current_profile).first()
        if current_profile else None
    )
    original_sport = team.sport
    team_form = TeamForm(instance=team)

    if request.method == "POST" and request.POST.get("action") == "update_team":
        if current_profile.id != team.captain_id:
            messages.error(request, "Only this team's captain can update team details.")
            return redirect("team_detail", team_id=team.id)
        team_form = TeamForm(request.POST, request.FILES, instance=team)
        if team_form.is_valid():
            new_sport = team_form.cleaned_data["sport"]
            has_players = team.memberships.filter(status="approved").exclude(
                player_id=team.captain_id
            ).exists()
            if new_sport != original_sport and has_players:
                team_form.add_error(
                    "sport",
                    "Remove approved players before changing the team's sport.",
                )
            else:
                team = team_form.save()
                messages.success(request, "Team details updated.")
                return redirect("team_detail", team_id=team.id)
        messages.error(request, "Please correct the team details below.")

    if request.method == "POST" and request.POST.get("action") != "update_team":
        action = request.POST.get("action")
        if action == "request_join":
            if current_profile.role not in {"player", "captain"}:
                messages.error(request, "Only players and captains can join a team.")
            elif current_profile.sport and current_profile.sport != team.sport:
                messages.error(request, "Your selected sport does not match this team.")
            elif membership is not None and membership.status != "rejected":
                messages.info(request, "You already have a membership request for this team.")
            elif membership is not None:
                membership.status = "pending"
                membership.save(update_fields=["status"])
                messages.success(request, "Your request to join the team has been sent again.")
            else:
                TeamMembership.objects.create(team=team, player=current_profile)
                messages.success(request, "Your request to join the team has been sent.")
            return redirect("team_detail", team_id=team.id)

        membership_id = request.POST.get("membership_id")
        if action not in {"approve", "reject", "remove", "set_vice_captain"}:
            messages.error(request, "That team action is not available.")
            return redirect("team_detail", team_id=team.id)
        if current_profile.id != team.captain_id:
            messages.error(request, "Only this team's captain can manage team members.")
            return redirect("team_detail", team_id=team.id)
        member = get_object_or_404(TeamMembership, id=membership_id, team=team)
        if action == "approve" and member.status == "pending":
            if member.player.sport and member.player.sport != team.sport:
                messages.error(request, "This player's selected sport does not match the team.")
                return redirect("team_detail", team_id=team.id)
            member.status = "approved"
            member.save(update_fields=["status"])
            messages.success(request, f"{member.player.full_name} has joined the team.")
        elif action == "reject" and member.status == "pending":
            member.status = "rejected"
            member.save(update_fields=["status"])
            messages.success(request, "The membership request was declined.")
        elif action == "set_vice_captain" and member.status == "approved" and member.player_id != team.captain_id:
            team.vice_captain = member.player
            team.save(update_fields=["vice_captain"])
            messages.success(request, f"{member.player.full_name} is now vice captain.")
        elif action == "remove" and member.status == "approved" and member.player_id != team.captain_id:
            if team.vice_captain_id == member.player_id:
                team.vice_captain = None
                team.save(update_fields=["vice_captain"])
            member.delete()
            messages.success(request, "The player was removed from the team.")
        else:
            messages.error(request, "That membership action is not available.")
        return redirect("team_detail", team_id=team.id)

    return render(request, "team_detail.html", {
        "team": team,
        "team_form": team_form,
        "membership": membership,
        "is_captain": current_profile is not None and current_profile.id == team.captain_id,
        "pending_memberships": team.memberships.filter(
            status="pending"
        ).select_related("player"),
        "approved_members": team.memberships.filter(status="approved").select_related("player"),
    })


def _get_current_profile(request):
    user_id = request.session.get("user_id")
    if not user_id:
        messages.info(request, "Please log in to continue.")
        return None
    current_profile = UserProfile.objects.filter(id=user_id, is_active=True).first()
    if current_profile is None:
        request.session.pop("user_id", None)
        messages.error(request, "Your account could not be found. Please log in again.")
    return current_profile


def login(request):
    if request.session.get("user_id"):
        return redirect("home")

    if request.method == "POST":
        email = request.POST.get("email")
        password = request.POST.get("password")

        try:
            user = UserProfile.objects.get(email=email, password=password)

            if not user.is_active:
                messages.error(request, "This account is inactive. Contact an administrator.")
                return render(request, "login.html")

            # Store user information in the session
            request.session["user_id"] = user.id

            messages.success(request, "Login successful!")
            return redirect("home")

        except UserProfile.DoesNotExist:
            messages.error(request, "Invalid email or password.")

    return render(request, "login.html")
   

def signup(request):
    if request.method == "POST":
        username = request.POST.get("username")
        full_name = request.POST.get("full_name")
        email = request.POST.get("email")
        username = username or email
        phone = request.POST.get("phone")
        password = request.POST.get("password")
        role = request.POST.get("role")

        # Validate email
        try:
            validate_email(email)
        except ValidationError:
            messages.error(request, "Invalid email address.")
            return render(request, "signup.html")

        # Validate password
        try:
            validate_password(password)
        except ValidationError as e:
            messages.error(request, f"Password validation error: {e}")
            return render(request, "signup.html")

        # Create user profile
        try:
            with transaction.atomic():
                user_profile = UserProfile.objects.create(
                    username=username,
                    full_name=full_name,
                    email=email,
                    phone=phone,
                    password=password,
                    role=role
                )
                user_profile.save()
                messages.success(request, "User registered successfully.")
                return redirect("login")
        except IntegrityError:
            messages.error(request, "Username already exists.")
            return render(request, "signup.html")
    return render(request, "signup.html")

def logout(request):
    request.session.flush()  # Clear the session
    messages.success(request, "You have logged out successfully.")
    return redirect("login")


def forgot_password(request):
    if request.method == "POST":
        email = (request.POST.get("email") or "").strip()
        if not email:
            messages.error(request, "Enter the email address used to create your account.")
            return render(request, "email_forgotpw.html")

        user = UserProfile.objects.filter(email__iexact=email).first()
        if user is None:
            messages.error(request, "Email address not found.")
            return render(request, "email_forgotpw.html")

        if _send_password_reset_otp(request, user.email):
            messages.success(request, "A verification code has been sent to your email address.")
            return redirect("verify_otp")

        messages.error(request, "Unable to send the verification code. Please try again.")
    return render(request, "email_forgotpw.html")


def _send_password_reset_otp(request, email):
    for key in (
        PASSWORD_RESET_OTP_KEY,
        PASSWORD_RESET_OTP_EXPIRY_KEY,
        PASSWORD_RESET_EMAIL_KEY,
        PASSWORD_RESET_VERIFIED_KEY,
    ):
        request.session.pop(key, None)

    otp = f"{secrets.randbelow(1_000_000):06d}"
    try:
        sent_count = send_mail(
            "Sportsphere password reset code",
            f"Your password reset code is {otp}. It expires in 59 seconds.",
            None,
            [email],
            fail_silently=False,
        )
    except (SMTPException, OSError):
        return False

    if sent_count != 1:
        return False

    request.session[PASSWORD_RESET_OTP_KEY] = otp
    request.session[PASSWORD_RESET_OTP_EXPIRY_KEY] = time.time() + PASSWORD_RESET_OTP_TTL
    request.session[PASSWORD_RESET_EMAIL_KEY] = email
    return True


def verify_otp(request):
    email = request.session.get(PASSWORD_RESET_EMAIL_KEY)
    if not email:
        messages.error(request, "Start the password reset process again.")
        return redirect("email_forgotpw")

    if request.method == "POST" and request.POST.get("action") == "resend":
        user = UserProfile.objects.filter(email__iexact=email).first()
        if user is None:
            messages.error(request, "Email address not found. Start the password reset process again.")
            return redirect("email_forgotpw")
        if _send_password_reset_otp(request, user.email):
            messages.success(request, "A new verification code has been sent.")
        else:
            messages.error(request, "Unable to send the verification code. Please try again.")
        expires_at = request.session.get(PASSWORD_RESET_OTP_EXPIRY_KEY, 0)
        return render(request, "otp.html", {
            "email": email,
            "otp_remaining": max(0, int(expires_at - time.time() + 0.999)),
        })

    if request.method == "POST":
        otp = (request.POST.get("otp") or "").strip()
        expected_otp = request.session.get(PASSWORD_RESET_OTP_KEY)
        expires_at = request.session.get(PASSWORD_RESET_OTP_EXPIRY_KEY, 0)
        if not expected_otp or time.time() >= expires_at:
            request.session.pop(PASSWORD_RESET_OTP_KEY, None)
            request.session.pop(PASSWORD_RESET_OTP_EXPIRY_KEY, None)
            messages.error(request, "The verification code has expired. Request a new one.")
        elif secrets.compare_digest(otp, expected_otp):
            request.session[PASSWORD_RESET_VERIFIED_KEY] = True
            request.session.pop(PASSWORD_RESET_OTP_KEY, None)
            request.session.pop(PASSWORD_RESET_OTP_EXPIRY_KEY, None)
            return redirect("new_password")
        else:
            messages.error(request, "Incorrect verification code.")

    expires_at = request.session.get(PASSWORD_RESET_OTP_EXPIRY_KEY, 0)
    otp_remaining = max(0, int(expires_at - time.time() + 0.999))
    return render(request, "otp.html", {
        "email": email,
        "otp_remaining": otp_remaining,
    })


def new_password(request):
    email = request.session.get(PASSWORD_RESET_EMAIL_KEY)
    if not email or not request.session.get(PASSWORD_RESET_VERIFIED_KEY):
        messages.error(request, "Verify your email before changing your password.")
        return redirect("email_forgotpw")

    if request.method == "POST":
        new_password = request.POST.get("new_password")
        confirm_password = request.POST.get("confirm_password")

        if not new_password:
            messages.error(request, "Enter a new password.")
            return render(request, "new_pw.html")

        if new_password != confirm_password:
            messages.error(request, "Passwords do not match.")
            return render(request, "new_pw.html")

        # Validate password
        try:
            validate_password(new_password)
        except ValidationError as e:
            messages.error(request, f"Password validation error: {e}")
            return render(request, "new_pw.html")

        # Update the user's password
        user = UserProfile.objects.filter(email__iexact=email).first()
        if user is None:
            messages.error(request, "User not found. Start the password reset process again.")
            return redirect("email_forgotpw")

        if user.user_id:
            user.user.set_password(new_password)
            user.user.save(update_fields=["password"])
            user.password = user.user.password
        else:
            user.password = make_password(new_password)
        user.save(update_fields=["password"])
        for key in (
            PASSWORD_RESET_EMAIL_KEY,
            PASSWORD_RESET_VERIFIED_KEY,
            PASSWORD_RESET_OTP_KEY,
            PASSWORD_RESET_OTP_EXPIRY_KEY,
        ):
            request.session.pop(key, None)
        messages.success(request, "Password updated successfully. Please sign in.")
        return redirect("login")

    return render(request, "new_pw.html")
   
