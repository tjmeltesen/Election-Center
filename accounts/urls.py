"""URL routing for accounts, authentication, recovery, reviews, and voter directory."""

from django.urls import path

from accounts import views

app_name = "accounts"

urlpatterns = [
    # Public pages & auth
    path("", views.index, name="index"),
    path("help", views.help_view, name="help"),
    path("voting-guide", views.voting_guide_view, name="voting_guide"),
    path("404.html", views.not_found_view, name="not_found"),
    path("login_form.html", views.login_form_view, name="login_form"),
    path("login", views.login_view, name="login"),
    path("logout", views.logout_view, name="logout"),
    path("register_form.html", views.register_form_view, name="register_form"),
    path("register", views.register_view, name="register"),
    path("recovery.html", views.recovery_view, name="recovery"),
    path("password-recovery", views.password_recovery_view, name="password_recovery"),
    path("code_confirmation.html", views.code_confirmation_view, name="code_confirmation"),
    path(
        "code-confirmation",
        views.code_confirmation_submit_view,
        name="code_confirmation_submit",
    ),
    path("new_password.html", views.new_password_view, name="new_password"),
    path("new-password", views.new_password_submit_view, name="new_password_submit"),
    # Password setup (temporary credentials)
    path("password-setup", views.password_setup_view, name="password_setup"),
    # Authenticated home & profile
    path("home", views.home_view, name="home"),
    path("account_settings", views.account_settings_view, name="account_settings"),
    path("users/update", views.update_account_view, name="update_account"),
    # Admin & Poll Manager account management
    path("users", views.users_list_view, name="users_list"),
    path("users/create", views.create_user_view, name="create_user"),
    path("users/account", views.account_detail_view, name="account_detail"),
    path(
        "users/account/resend",
        views.resend_credentials_view,
        name="resend_credentials",
    ),
    path("users/account/role", views.change_role_view, name="change_role"),
    path("users/account/status", views.change_status_view, name="change_status"),
    path(
        "users/account/precinct",
        views.change_precinct_view,
        name="change_precinct",
    ),
    # Registration request review & document streaming
    path("requests/review", views.review_request_view, name="review_request"),
    path("requests/document", views.review_document_view, name="review_document"),
    path("requests/decision", views.decide_request_view, name="decide_request"),
    # Voter directory & profile
    path("voters", views.voter_directory_view, name="voter_directory"),
    path("voters/profile", views.voter_profile_view, name="voter_profile"),
]
