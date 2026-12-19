from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login as auth_login, logout as auth_logout
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render

from .models import UserProfile


def _login_destination(profile):
    if profile.role == "organizer":
        return "organizer_dashboard"
    if profile.role == "scoring_staff":
        return "scoring_dashboard"
    return "home"


def login(request):
    if request.session.get("user_id"):
        profile = UserProfile.objects.filter(
            id=request.session.get("user_id"),
            is_active=True,
        ).first()
        if profile:
            return redirect(_login_destination(profile))
        request.session.pop("user_id", None)
    if request.method == "POST":
        email = (request.POST.get("email") or "").strip()
        password = request.POST.get("password") or ""
        profile = UserProfile.objects.select_related("user").filter(
            email__iexact=email
        ).first()
        if profile is None:
            profile = UserProfile.objects.select_related("user").filter(
                username__iexact=email
            ).first()
        if profile and not profile.is_active:
            messages.error(request, "Invalid email or password.")
            return render(request, "login.html")
        user_model = get_user_model()
        email_user = user_model.objects.filter(email__iexact=email).first()
        if email_user is None:
            email_user = user_model.objects.filter(username__iexact=email).first()
        user = None
        if profile and profile.user_id:
            user = authenticate(
                request,
                username=profile.user.username,
                password=password,
            )
        elif email_user:
            user = authenticate(
                request,
                username=email_user.username,
                password=password,
            )

        if user is not None and user.is_active:
            if profile is None:
                username = user.username
                if UserProfile.objects.filter(username=username).exists():
                    username = f"sportsphere_{user.id}"
                profile = UserProfile.objects.create(
                    user=user,
                    username=username,
                    full_name=user.get_full_name() or username,
                    email=user.email or email,
                    role="player",
                )
            elif profile.user_id is None:
                profile.user = user
                profile.save(update_fields=["user"])
            elif profile.password is None:
                profile.password = user.password
                profile.save(update_fields=["password"])
        elif profile is None or not profile.is_active:
            messages.error(request, "Invalid email or password.")
            return render(request, "login.html")
        elif profile.password and (
            profile.password == password or check_password(password, profile.password)
        ):
            username = profile.username
            if user_model.objects.filter(username=username).exists():
                username = f"sportsphere_{profile.id}"
            with transaction.atomic():
                user = user_model.objects.create_user(
                    username=username,
                    email=profile.email,
                    password=password,
                )
                profile.user = user
                profile.password = user.password
                profile.save(update_fields=["user", "password"])

        if user is None or not user.is_active:
            messages.error(request, "Invalid email or password.")
            return render(request, "login.html")

        auth_login(request, user)
        request.session["user_id"] = profile.id
        messages.success(request, "Login successful.")
        return redirect(_login_destination(profile))
    return render(request, "login.html")


def signup(request):
    signup_context = {"sport_choices": UserProfile.SPORT_CHOICES}
    if request.method != "POST":
        return render(request, "signup.html", signup_context)

    username = (request.POST.get("username") or "").strip()
    full_name = (request.POST.get("full_name") or "").strip()
    email = (request.POST.get("email") or "").strip().lower()
    phone = (request.POST.get("phone") or "").strip()
    password = request.POST.get("password") or ""
    confirm_password = request.POST.get("confirm_password") or ""
    role = request.POST.get("role") or ""
    organizer_tournament_type = request.POST.get("organizer_tournament_type") or ""
    organizer_sport = request.POST.get("organizer_sport") or ""
    username = username or email
    errors = []

    if not username or len(username) > 100:
        errors.append("Enter a username of 100 characters or fewer.")
    if not full_name or len(full_name) > 150:
        errors.append("Enter your full name.")
    if len(phone) > 15:
        errors.append("Phone number must be 15 characters or fewer.")
    if role not in dict(UserProfile.ROLE_CHOICES):
        errors.append("Select a valid account role.")
    if role == "scoring_staff":
        errors.append("Scoring accounts must be generated by a tournament organizer.")
    if role == "organizer":
        if organizer_tournament_type not in dict(UserProfile.TOURNAMENT_TYPE_CHOICES):
            errors.append("Choose whether you organize single-sport or multi-sport tournaments.")
        if organizer_tournament_type == "single_sport":
            if organizer_sport not in dict(UserProfile.SPORT_CHOICES):
                errors.append("Choose the sport you organize.")
        else:
            organizer_sport = ""
    else:
        organizer_tournament_type = "single_sport"
        organizer_sport = ""
    if password != confirm_password:
        errors.append("Passwords do not match.")
    if UserProfile.objects.filter(email__iexact=email).exists():
        errors.append("An account with this email already exists.")
    if UserProfile.objects.filter(username=username).exists():
        errors.append("Username already exists.")
    try:
        validate_password(password)
    except ValidationError as error:
        errors.extend(error.messages)

    if errors:
        for error in errors:
            messages.error(request, error)
        return render(request, "signup.html", signup_context)

    user_model = get_user_model()
    if user_model.objects.filter(username=username).exists():
        messages.error(request, "Username already exists.")
        return render(request, "signup.html", signup_context)

    try:
        with transaction.atomic():
            user = user_model.objects.create_user(
                username=username,
                email=email,
                password=password,
            )
            UserProfile.objects.create(
                user=user,
                username=username,
                full_name=full_name,
                email=email,
                phone=phone,
                role=role,
                organizer_tournament_type=organizer_tournament_type,
                sport=organizer_sport,
                password=make_password(password),
            )
    except IntegrityError:
        messages.error(request, "An account with these details already exists.")
        return render(request, "signup.html", signup_context)

    auth_logout(request)
    messages.success(request, "Account created successfully.")
    return redirect("login")


def logout(request):
    auth_logout(request)
    messages.success(request, "You have logged out successfully.")
    return redirect("home")
