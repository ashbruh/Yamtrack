"""Record a watch (or undo one) for a resolved Target.

Uses Yamtrack's own models and tracking helpers, so status cascades (season
completion, TV status, auto-completing anime at the last episode, history)
behave exactly as in the web UI and the official API.
"""

import logging
from datetime import timedelta

from django.utils import timezone

from app import tracking
from app.models import Anime, Episode, MediaTypes, Movie, Season, Status
from app.providers import services

logger = logging.getLogger(__name__)

# A second scrobble of the same episode/movie within this window is a duplicate
# (players report completion more than once; apps retry on flaky networks).
DUPLICATE_WINDOW = timedelta(hours=3)

RECORDED = "recorded"
DUPLICATE = "duplicate"
REMOVED = "removed"
NOTHING = "nothing_to_remove"


def _now():
    return timezone.now().replace(second=0, microsecond=0)


def record(user, target, *, watched=True, watched_at=None):
    """Mark the target watched (or unwatched). Returns one of the constants."""
    when = watched_at or _now()
    if target.media_type == "tv":
        if target.season_number is None or target.episode_number is None:
            msg = "season and episode are required for TV episodes"
            raise ValueError(msg)
        return _tv(user, target, watched=watched, when=when)
    if target.media_type == "movie":
        return _movie(user, target, watched=watched, when=when)
    if target.media_type == "anime":
        return _anime(user, target, watched=watched, when=when)
    msg = f"Unsupported media type {target.media_type}"
    raise ValueError(msg)


def _tv(user, target, *, watched, when):
    season = Season.objects.filter(
        user=user,
        item__media_id=target.media_id,
        item__source=target.source,
        item__season_number=target.season_number,
        item__episode_number=None,
    ).first()
    latest = None
    if season is not None:
        latest = (
            Episode.objects.filter(
                related_season=season,
                item__episode_number=target.episode_number,
            )
            .order_by("-end_date", "-created_at")
            .first()
        )

    if not watched:
        if latest is None:
            return NOTHING
        season.unwatch(target.episode_number)
        return REMOVED

    if latest and latest.end_date and abs(when - latest.end_date) < DUPLICATE_WINDOW:
        return DUPLICATE
    tracking.watch_episode(
        user,
        target.media_id,
        target.source,
        target.season_number,
        target.episode_number,
        end_date=when,
    )
    return RECORDED


def _latest(model, user, target):
    return (
        model.objects.filter(
            user=user,
            item__media_id=target.media_id,
            item__source=target.source,
        )
        .order_by("-created_at")
        .first()
    )


def _item(media_type, target):
    return tracking.get_or_create_item(media_type, target.media_id, target.source)


def _movie(user, target, *, watched, when):
    current = _latest(Movie, user, target)

    if not watched:
        if current is None or current.status != Status.COMPLETED.value:
            return NOTHING
        current.status = Status.IN_PROGRESS.value
        current.end_date = None
        current.progress = 0
        current.save()
        return REMOVED

    if current is not None and current.status == Status.COMPLETED.value:
        if current.end_date and abs(when - current.end_date) < DUPLICATE_WINDOW:
            return DUPLICATE
        # A completed movie watched again is a rewatch: a new entry.
        Movie.objects.create(
            item=current.item,
            user=user,
            status=Status.COMPLETED.value,
            progress=1,
            start_date=when,
            end_date=when,
        )
        return RECORDED

    if current is not None:
        current.status = Status.COMPLETED.value
        current.progress = 1
        current.end_date = when
        if current.start_date is None:
            current.start_date = when
        current.save()
        return RECORDED

    Movie.objects.create(
        item=_item(MediaTypes.MOVIE.value, target),
        user=user,
        status=Status.COMPLETED.value,
        progress=1,
        start_date=when,
        end_date=when,
    )
    return RECORDED


def _anime(user, target, *, watched, when):
    episode = target.episode_number or 1
    current = _latest(Anime, user, target)

    if not watched:
        if current is None or current.progress < episode:
            return NOTHING
        current.progress = episode - 1
        current.status = Status.IN_PROGRESS.value
        current.end_date = None
        current.save()
        return REMOVED

    max_progress = services.get_media_metadata(
        MediaTypes.ANIME.value,
        target.media_id,
        target.source,
    ).get("max_progress")
    finished = bool(max_progress) and episode >= max_progress

    if current is None:
        Anime.objects.create(
            item=_item(MediaTypes.ANIME.value, target),
            user=user,
            status=Status.COMPLETED.value if finished else Status.IN_PROGRESS.value,
            progress=max_progress if finished else episode,
            start_date=when,
            end_date=when if finished else None,
        )
        return RECORDED

    if current.status == Status.COMPLETED.value or current.progress >= episode:
        # Already at or past this episode (rewatches of anime aren't scrobbled).
        return DUPLICATE

    if current.status != Status.IN_PROGRESS.value:
        # Planning / paused / dropped: watching an episode resumes it.
        current.status = Status.IN_PROGRESS.value
        if current.start_date is None:
            current.start_date = when
    current.progress = episode
    if finished:
        current.status = Status.COMPLETED.value
        current.end_date = when
    current.save()
    return RECORDED

