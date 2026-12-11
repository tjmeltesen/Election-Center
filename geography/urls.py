"""URL routes for geographic hierarchy and precinct management."""

from django.urls import path

from geography import views

urlpatterns = [
    path("geography", views.geography_dashboard, name="geography_dashboard"),
    path("geography/new", views.geography_new, name="geography_new"),
    path("geography/edit", views.geography_edit, name="geography_edit"),
    path("geography/delete", views.geography_delete, name="geography_delete"),
    path("precincts", views.precinct_list, name="precinct_list"),
    path("precincts/new", views.precinct_new, name="precinct_new"),
    path("precincts/manage", views.precinct_manage, name="precinct_manage"),
    path("precincts/profile", views.precinct_profile, name="precinct_profile"),
    path(
        "precincts/coverage/add",
        views.precinct_coverage_add,
        name="precinct_coverage_add",
    ),
    path(
        "precincts/coverage/remove",
        views.precinct_coverage_remove,
        name="precinct_coverage_remove",
    ),
    path(
        "precincts/manager/assign",
        views.precinct_manager_assign,
        name="precinct_manager_assign",
    ),
    path(
        "precincts/manager/unassign",
        views.precinct_manager_unassign,
        name="precinct_manager_unassign",
    ),
]
