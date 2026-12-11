"""URL routes for voter ballot workflows, public results, and precinct declarations."""

from django.urls import path

from . import views

app_name = "voting"

urlpatterns = [
    path("vote", views.vote_home, name="vote_home"),
    path("vote/ballot", views.vote_ballot, name="vote_ballot"),
    path("vote/review", views.vote_review, name="vote_review"),
    path("vote/cast", views.vote_cast, name="vote_cast"),
    path("vote/done", views.vote_done, name="vote_done"),
    path("results", views.results, name="results"),
    path("results/declare", views.declare_results, name="declare_results"),
]
