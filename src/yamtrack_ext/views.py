"""DRF endpoints for the extras, using the official API's auth and error format."""

import logging
from http import HTTPStatus as HTTP  # noqa: N814

from django.conf import settings
from django.contrib.auth import authenticate
from django.core.cache import cache
from django.utils.dateparse import parse_datetime
from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework import views as drf_views
from rest_framework.response import Response

from api.exceptions import ApiError

from . import EXT_VERSION, recorder, resolver

logger = logging.getLogger(__name__)

ID_KEYS = ("imdb", "tmdb", "tvdb", "mal", "anilist")
LOGIN_FAILURE_LIMIT = 10
LOGIN_FAILURE_WINDOW = 15 * 60
IDEMPOTENCY_TTL = 24 * 60 * 60


def _int(value, name):
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        msg = f"'{name}' must be an integer."
        raise ApiError(msg, HTTP.BAD_REQUEST) from None


def _ids(source):
    ids = source.get("ids")
    if isinstance(ids, dict):
        return {k: ids.get(k) for k in ID_KEYS}
    return {k: source.get(k) for k in ID_KEYS}


def _resolve(request, data):
    kind = data.get("type") or ""
    try:
        return resolver.resolve(
            request.user,
            kind,
            _ids(data),
            _int(data.get("season"), "season"),
            _int(data.get("episode"), "episode"),
        )
    except resolver.ResolveError as error:
        raise ApiError(str(error), HTTP.NOT_FOUND) from None


def _client_ip(request):
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("HTTP_X_REAL_IP") or request.META.get("REMOTE_ADDR", "")


@extend_schema(exclude=True)
class ExtInfoView(drf_views.APIView):
    """Unauthenticated: which extras this server offers (feature detection)."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def get(self, _request):  # noqa: D102
        return Response(
            {
                "service": "yamtrack-ext",
                "ext_version": EXT_VERSION,
                "yamtrack_version": getattr(settings, "VERSION", None),
                "features": ["auth_token", "resolve", "scrobble", "up_next", "season_episodes"],
            },
        )


@extend_schema(exclude=True)
class TokenView(drf_views.APIView):
    """Exchange a username and password for the user's API token.

    The official API authenticates with the token shown in Yamtrack's
    settings; this lets apps offer a normal sign-in instead of asking users
    to copy it. Failed attempts are rate limited per IP.
    """

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def post(self, request):  # noqa: D102
        key = f"yamtrack_ext_login_fail_{_client_ip(request)}"
        if (cache.get(key) or 0) >= LOGIN_FAILURE_LIMIT:
            msg = "Too many failed sign-in attempts. Try again in 15 minutes."
            raise ApiError(msg, HTTP.TOO_MANY_REQUESTS)

        username = (request.data.get("username") or "").strip()
        password = request.data.get("password") or ""
        if not username or not password:
            msg = "'username' and 'password' are required."
            raise ApiError(msg, HTTP.BAD_REQUEST)

        user = authenticate(request, username=username, password=password)
        if user is None or not user.is_active:
            try:
                cache.incr(key)
            except ValueError:
                cache.set(key, 1, LOGIN_FAILURE_WINDOW)
            msg = "Incorrect username or password."
            raise ApiError(msg, HTTP.UNAUTHORIZED)

        cache.delete(key)
        return Response({"token": user.token, "username": user.username})


@extend_schema(exclude=True)
class ResolveView(drf_views.APIView):
    """GET: map external IDs to the user's Yamtrack media and its watch state.

    Query: type=movie|show|episode, any of imdb/tmdb/tvdb/mal/anilist,
    and season/episode for shows.
    """

    def get(self, request):  # noqa: D102
        target = _resolve(request, request.query_params)
        return Response(
            {
                "target": target.as_dict(),
                "tracking": resolver.tracking_summary(request.user, target),
            },
        )


@extend_schema(exclude=True)
class ScrobbleView(drf_views.APIView):
    """POST: record (or undo) a watch identified by external IDs.

    Body: {"type": "movie"|"episode", "ids": {"imdb": ..., "tmdb": ...},
    "season": 1, "episode": 2, "action": "watched"|"unwatched",
    "watched_at": ISO 8601 (optional), "idempotency_key": str (optional)}
    """

    def post(self, request):  # noqa: D102
        data = request.data
        action = data.get("action", "watched")
        if action not in ("watched", "unwatched"):
            msg = "'action' must be 'watched' or 'unwatched'."
            raise ApiError(msg, HTTP.BAD_REQUEST)

        idem = (data.get("idempotency_key") or "").strip()[:128]
        idem_key = f"yamtrack_ext_scrobble_{request.user.pk}_{idem}" if idem else None
        if idem_key and (previous := cache.get(idem_key)):
            return Response({**previous, "result": recorder.DUPLICATE})

        watched_at = None
        if data.get("watched_at"):
            watched_at = parse_datetime(str(data["watched_at"]))
            if watched_at is None:
                msg = "'watched_at' must be an ISO 8601 datetime."
                raise ApiError(msg, HTTP.BAD_REQUEST)

        target = _resolve(request, data)
        try:
            result = recorder.record(
                request.user,
                target,
                watched=action == "watched",
                watched_at=watched_at,
            )
        except ValueError as error:
            raise ApiError(str(error), HTTP.BAD_REQUEST) from None

        payload = {
            "result": result,
            "target": target.as_dict(),
            "tracking": resolver.tracking_summary(request.user, target),
        }
        if idem_key:
            cache.set(idem_key, payload, IDEMPOTENCY_TTL)
        status = HTTP.CREATED if result == recorder.RECORDED else HTTP.OK
        return Response(payload, status=status)


@extend_schema(exclude=True)
class UpNextView(drf_views.APIView):
    """GET: in-progress and planned media, like Yamtrack's home page.

    The official media list doesn't carry how many episodes have aired or when
    the next one airs; this adds `max_progress` (released episodes) and
    `next_event` to each official media object. Query: sort=upcoming|recent|
    completion|episodes_left|title, media_types=tv,anime (comma separated).
    """

    def get(self, request):  # noqa: D102
        from api.serializers import MixedMediaSerializer  # noqa: PLC0415
        from app.models import BasicMedia, Status  # noqa: PLC0415
        from users.models import HomeSortChoices  # noqa: PLC0415

        sort = request.query_params.get("sort", HomeSortChoices.UPCOMING.value)
        if sort not in HomeSortChoices.values:
            sort = HomeSortChoices.UPCOMING.value
        wanted = request.query_params.get("media_types")
        wanted = {t for t in wanted.split(",") if t} if wanted else None

        sections = []
        for status in (Status.IN_PROGRESS.value, Status.PLANNING.value):
            grouped = BasicMedia.objects.get_home_status(
                user=request.user,
                status=status,
                sort_by=sort,
                items_limit=None,
            )
            items = []
            for media_type, payload in grouped.items():
                if wanted and media_type not in wanted:
                    continue
                for media in payload["items"]:
                    data = MixedMediaSerializer(media).data
                    data["media_type"] = media_type
                    data["max_progress"] = getattr(media, "max_progress", None)
                    event = getattr(media, "next_event", None)
                    data["next_event"] = (
                        {
                            "datetime": event.datetime.isoformat(),
                            "content_number": event.content_number,
                        }
                        if event is not None and not event.is_max_datetime
                        else None
                    )
                    items.append(data)
            sections.append({"status": status, "sort": sort, "results": items})
        return Response({"sections": sections})


@extend_schema(exclude=True)
class SeasonEpisodesView(drf_views.APIView):
    """GET: a season's episodes with metadata, exact air time and the user's watches.

    The official season detail lists episodes as media objects without their
    air date, synopsis or runtime; this returns everything a season screen
    needs in one call. Air times come from Yamtrack's release events (TVMaze
    airstamps), so they include the time of day when it is known.
    """

    def get(self, request, source, media_id, season_number):  # noqa: D102
        from app.models import Episode, MediaTypes, Sources  # noqa: PLC0415
        from app.providers import manual, services, tmdb  # noqa: PLC0415
        from events.models import Event  # noqa: PLC0415

        season_number = int(season_number)
        if source not in Sources.values:
            msg = "Invalid source."
            raise ApiError(msg, HTTP.BAD_REQUEST)
        metadata = services.get_media_metadata(
            "tv_with_seasons",
            media_id,
            source,
            [season_number],
        )
        season = dict(metadata[f"season/{season_number}"])
        watches = list(
            Episode.objects.filter(
                related_season__user=request.user,
                related_season__item__media_id=media_id,
                related_season__item__source=source,
                related_season__item__season_number=season_number,
            ).select_related("item"),
        )
        processor = (
            manual.process_episodes if source == Sources.MANUAL.value else tmdb.process_episodes
        )
        watches_by_number = {}
        for watch in watches:
            watches_by_number.setdefault(watch.item.episode_number, []).append(watch)
        episodes = processor(season, watches_by_number)
        events = {
            e.content_number: e
            for e in Event.objects.filter(
                item__media_id=media_id,
                item__source=source,
                item__media_type=MediaTypes.SEASON.value,
                item__season_number=season_number,
                content_number__isnull=False,
            )
        }
        results = []
        for episode in episodes:
            event = events.get(episode["episode_number"])
            history = sorted(
                episode.get("history", []),
                key=lambda w: (w.end_date is None, w.end_date),
                reverse=True,
            )
            results.append(
                {
                    "episode_number": episode["episode_number"],
                    "title": episode.get("title"),
                    "overview": episode.get("overview"),
                    "image": episode.get("image"),
                    "air_date": episode.get("air_date"),
                    "air_datetime": event.datetime.isoformat()
                    if event and not event.is_max_datetime
                    else None,
                    "air_time_known": bool(event and not event.is_sentinel_time),
                    "runtime_minutes": episode.get("runtime_minutes"),
                    "watched": bool(history),
                    "watches": [
                        {
                            "consumption_id": w.id,
                            "end_date": w.end_date.isoformat() if w.end_date else None,
                            "notes": w.notes,
                        }
                        for w in history
                    ],
                },
            )
        return Response(
            {
                "media_id": str(media_id),
                "source": source,
                "season_number": season_number,
                "title": metadata.get("title"),
                "season_title": season.get("season_title"),
                "image": season.get("image"),
                "show_image": metadata.get("image"),
                "season_count": (metadata.get("details") or {}).get("seasons"),
                "episodes": results,
            },
        )
