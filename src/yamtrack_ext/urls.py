from django.urls import re_path

from . import views

urlpatterns = [
    re_path(r"^info/?$", views.ExtInfoView.as_view(), name="ext_info"),
    re_path(r"^auth/token/?$", views.TokenView.as_view(), name="ext_auth_token"),
    re_path(r"^resolve/?$", views.ResolveView.as_view(), name="ext_resolve"),
    re_path(r"^scrobble/?$", views.ScrobbleView.as_view(), name="ext_scrobble"),
    re_path(r"^up_next/?$", views.UpNextView.as_view(), name="ext_up_next"),
    re_path(
        r"^seasons/(?P<source>[^/]+)/(?P<media_id>[^/]+)/(?P<season_number>\d+)/?$",
        views.SeasonEpisodesView.as_view(),
        name="ext_season_episodes",
    ),
]
