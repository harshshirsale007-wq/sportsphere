"""
URL configuration for sportsphere project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.conf import settings
from django.conf.urls.static import static
from django.urls import path
from setup import account_views, views, admin_views, competition_views, scoring_views
urlpatterns = [
    path('django-admin/', admin.site.urls),
    
    path('', competition_views.home_dashboard, name="home"),


    #================================= admin panel ==========================================
    path('admin/',admin_views.admin, name="admin"),
    path('admin/customers/', admin_views.admin_customers, name="admin_customers"),
    path('admin/customers/<int:customer_id>/toggle-active/', admin_views.admin_toggle_customer, name="admin_toggle_customer"),
    path('admin/teams/', admin_views.admin_teams, name="admin_teams"),
    path('admin/teams/<int:team_id>/delete/', admin_views.admin_delete_team, name="admin_delete_team"),
    path('admin/tournaments/', admin_views.admin_tournaments, name="admin_tournaments"),
    path('admin/tournaments/<int:tournament_id>/delete/', admin_views.admin_delete_tournament, name="admin_delete_tournament"),
    path('admin/matches/', admin_views.admin_matches, name="admin_matches"),
    path('admin/matches/<int:match_id>/delete/', admin_views.admin_delete_match, name="admin_delete_match"),
    path('admin/venues/', admin_views.admin_venues, name="admin_venues"),
    path('admin/venues/<int:venue_id>/delete/', admin_views.admin_delete_venue, name="admin_delete_venue"),
    path('admin/news/', admin_views.admin_news, name="admin_news"),
    path('admin/news/<int:article_id>/delete/', admin_views.admin_delete_news, name="admin_delete_news"),
    path('admin/login/',admin_views.admin_login, name="admin_login"),
    path('admin/logout/',admin_views.admin_logout, name="admin_logout"),
    path('organizer/', competition_views.organizer_dashboard, name="organizer_dashboard"),
    path('scoring/', scoring_views.scoring_dashboard, name="scoring_dashboard"),
    path('scoring/matches/', scoring_views.scoring_dashboard, name="scoring_matches_dashboard"),
    path('scoring/matches/<int:match_id>/', scoring_views.scoring_match, name="scoring_match"),
    path('api/matches/<int:match_id>/score/', scoring_views.score_api, name="match_score_api"),
    path('login/', account_views.login, name="login"),
    path('logout/', account_views.logout, name="logout"),
    path('profile/', views.profile, name="profile"),
    path('teams/', views.teams, name="teams"),
    path('teams/<int:team_id>/', views.team_detail, name="team_detail"),
    path('tournaments/', competition_views.tournament_list, name="tournament_list"),
    path('tournaments/<int:tournament_id>/', competition_views.tournament_detail, name="tournament_detail"),
    path('tournaments/<int:tournament_id>/register/', competition_views.register_team, name="register_team"),
    path('registrations/<int:registration_id>/payment/', competition_views.registration_payment, name="registration_payment"),
    path('registrations/<int:registration_id>/payment/retry/', competition_views.retry_registration_payment, name="retry_registration_payment"),
    path('registrations/<int:registration_id>/payment/verify/', competition_views.verify_registration_payment, name="verify_registration_payment"),
    path('registrations/demo-payment/<str:token>/', competition_views.demo_registration_payment, name="demo_registration_payment"),
    path('registrations/demo-payment/<int:payment_id>/status/', competition_views.demo_registration_payment_status, name="demo_registration_payment_status"),
    path('payments/razorpay/webhook/', competition_views.razorpay_webhook, name="razorpay_webhook"),
    path('my-registrations/', competition_views.my_registrations, name="my_registrations"),
    path('organizer/registrations/', competition_views.organizer_registrations, name="organizer_registrations"),
    path('organizer/registrations/<int:registration_id>/remove/', competition_views.remove_approved_registration, name="remove_approved_registration"),
    path('organizer/tournaments/<int:tournament_id>/edit/', competition_views.edit_tournament, name="edit_tournament"),
    path('teams/create/', competition_views.create_team, name="create_team"),
    path('matches/', competition_views.match_list, name="match_list"),
    path('matches/<int:match_id>/', competition_views.match_detail, name="match_detail"),
    path('analytics/', competition_views.analytics, name="analytics"),
    path('notifications/', competition_views.notifications, name="notifications"),
    path('news/', competition_views.news, name="news"),
    path('signup/', account_views.signup, name="signup"),
    path('forgot-password/', views.forgot_password, name="email_forgotpw"),
    path('verify-otp/', views.verify_otp, name="verify_otp"),
    path('new-password/', views.new_password, name="new_password"),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
