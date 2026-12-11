"""Root URL configuration for Elections Center."""

from django.contrib import admin
from django.urls import include, path

handler404 = "accounts.views.not_found_view"

urlpatterns = [
    path("django-admin/", admin.site.urls),
    path("", include("accounts.urls")),
    path("", include("geography.urls")),
    path("", include("elections.urls")),
    path("", include("voting.urls")),
]
