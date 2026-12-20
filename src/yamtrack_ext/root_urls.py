"""Upstream's URLs, with the extras mounted at /api/ext/v1/."""

from django.urls import include, path

from config.urls import urlpatterns as upstream_urlpatterns

urlpatterns = [
    path("api/ext/v1/", include("yamtrack_ext.urls")),
    *upstream_urlpatterns,
]
