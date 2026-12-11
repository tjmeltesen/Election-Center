"""URL routes for election management and precinct ballots."""

from django.urls import path

from elections import views

app_name = "elections"

urlpatterns = [
    path("elections", views.election_dashboard, name="election_dashboard"),
    path("elections/new", views.election_create, name="election_create"),
    path("elections/edit", views.election_edit, name="election_edit"),
    path("elections/delete", views.election_delete, name="election_delete"),
    path("elections/races/release", views.race_release, name="race_release"),
    path("ballots", views.ballot_list, name="ballot_list"),
    path("ballots/new", views.ballot_new, name="ballot_new"),
    path("ballots/preview", views.ballot_preview, name="ballot_preview"),
    path("ballots/generate", views.ballot_generate, name="ballot_generate"),
    path("ballots/activate", views.ballot_activate, name="ballot_activate"),
]
