"""Upstream's URLs, with the extras mounted at /api/ext/v1/."""

from django.urls import include, path

from config import urls as upstream_urls


def __getattr__(name):
    # Built on each lookup rather than copied at import, so upstream tests
    # that reload config.urls (e.g. to apply SOCIALACCOUNT_ONLY) still see
    # their changes through this root URLconf.
    if name == "urlpatterns":
        return [
            path("api/ext/v1/", include("yamtrack_ext.urls")),
            *upstream_urls.urlpatterns,
        ]
    raise AttributeError(name)
