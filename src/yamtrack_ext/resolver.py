"""Map external IDs (IMDb, TMDB, TVDB, MAL, AniList) to the user's Yamtrack media.

Streaming apps such as Nuvio identify titles by IMDb/TMDB IDs plus season and
episode numbers, while Yamtrack tracks shows by TMDB ID and anime by MAL or
AniList ID. This module decides which Yamtrack media an external ID points to,
preferring whatever the user already tracks (a show they track as a TV show
stays a TV show even if it is an anime), then falling back to the AniBridge
anime mappings Yamtrack's Jellyfin/Plex webhooks use.
"""

import logging
from dataclasses import asdict, dataclass

from app.models import TV, Anime, Movie, Season, Sources
from app.providers import services, tmdb
from integrations.webhooks import anime_mappings

logger = logging.getLogger(__name__)

MOVIE = "movie"
EPISODE = "episode"
SHOW = "show"
KINDS = (MOVIE, EPISODE, SHOW)


class ResolveError(Exception):
    """Raised when the IDs can't be mapped to any media."""


@dataclass
class Target:
    """The Yamtrack media an external ID resolved to."""

    media_type: str  # "movie", "tv" or "anime"
    source: str  # "tmdb", "mal" or "anilist"
    media_id: str
    season_number: int | None = None
    episode_number: int | None = None
    matched_by: str = ""

    def as_dict(self):
        """Serialize for API responses."""
        return asdict(self)


def _clean_id(value):
    if value in (None, ""):
        return None
    return str(value).strip()


def _find(external_id, source):
    """TMDB /find, tolerating provider errors (treated as no match)."""
    try:
        return tmdb.find(external_id, source) or {}
    except Exception:  # noqa: BLE001 - provider errors mean "no match" here
        logger.warning("TMDB find failed for %s %s", source, external_id)
        return {}


def _mapping_data():
    try:
        return anime_mappings.fetch_mapping_data() or {}
    except Exception:  # noqa: BLE001 - anime detection is best effort
        logger.warning("Could not load AniBridge anime mappings")
        return {}


def _anime_targets(mapping_data, descriptor, episode_number=None):
    """Return {"mal": (id, ep), "anilist": (id, ep)} for an AniBridge descriptor."""
    found = {}
    for target, ranges in mapping_data.get(descriptor, {}).items():
        prefix, _, raw_id = target.partition(":")
        if prefix not in ("mal", "anilist") or prefix in found:
            continue
        media_id = raw_id.split(",")[0].split(":")[0]
        if not media_id.isdigit():
            continue
        if episode_number is None:
            found[prefix] = (media_id, None)
            continue
        mapped = anime_mappings._map_episode_number(ranges, episode_number)  # noqa: SLF001
        if mapped is not None:
            found[prefix] = (media_id, int(mapped))
    return found


def _tracked_anime(user, candidates):
    """Return (source, media_id, episode) of a candidate anime the user tracks."""
    for source in (Sources.MAL.value, Sources.ANILIST.value):
        if source not in candidates:
            continue
        media_id, episode = candidates[source]
        if Anime.objects.filter(
            user=user,
            item__source=source,
            item__media_id=media_id,
        ).exists():
            return source, media_id, episode
    return None


def _preferred_anime(candidates):
    """Untracked anime: MAL first (Yamtrack's default anime source)."""
    for source in (Sources.MAL.value, Sources.ANILIST.value):
        if source in candidates:
            media_id, episode = candidates[source]
            return source, media_id, episode
    return None


def _show_tmdb_id(ids):
    """Return (tmdb_show_id, season, episode) from show- or episode-level IDs."""
    if ids.get("tmdb"):
        return ids["tmdb"], None, None
    for key, source in (("imdb", "imdb_id"), ("tvdb", "tvdb_id")):
        value = ids.get(key)
        if not value:
            continue
        found = _find(value, source)
        if found.get("tv_results"):
            return str(found["tv_results"][0]["id"]), None, None
        if found.get("tv_episode_results"):
            episode = found["tv_episode_results"][0]
            return (
                str(episode.get("show_id")),
                episode.get("season_number"),
                episode.get("episode_number"),
            )
    return None, None, None


def _movie_tmdb_id(ids):
    if ids.get("tmdb"):
        return ids["tmdb"]
    for key, source in (("imdb", "imdb_id"), ("tvdb", "tvdb_id")):
        value = ids.get(key)
        if value:
            found = _find(value, source)
            if found.get("movie_results"):
                return str(found["movie_results"][0]["id"])
    return None


def _direct_anime(user, ids, episode_number):
    """Resolve IDs that are already MAL / AniList IDs (anime addons)."""
    mal_id, anilist_id = ids.get("mal"), ids.get("anilist")
    if not (mal_id or anilist_id):
        return None
    candidates = {}
    if mal_id:
        candidates[Sources.MAL.value] = (mal_id, episode_number)
    if anilist_id:
        candidates[Sources.ANILIST.value] = (anilist_id, episode_number)
        if not mal_id:
            # Also offer the MAL twin, in case the user tracks it from MAL.
            twins = _anime_targets(_mapping_data(), f"anilist:{anilist_id}")
            if Sources.MAL.value in twins:
                candidates[Sources.MAL.value] = (twins["mal"][0], episode_number)
    elif mal_id:
        twins = _anime_targets(_mapping_data(), f"mal:{mal_id}")
        if Sources.ANILIST.value in twins:
            candidates[Sources.ANILIST.value] = (twins["anilist"][0], episode_number)
    choice = _tracked_anime(user, candidates) or _preferred_anime(candidates)
    source, media_id, episode = choice
    return Target("anime", source, str(media_id), None, episode, f"{source}_id")


def resolve(user, kind, ids, season_number=None, episode_number=None):
    """Return the Target the external IDs point to for this user."""
    if kind not in KINDS:
        msg = f"type must be one of {', '.join(KINDS)}"
        raise ResolveError(msg)
    ids = {k: _clean_id(v) for k, v in (ids or {}).items()}
    if not any(ids.values()):
        msg = "At least one ID (imdb, tmdb, tvdb, mal, anilist) is required."
        raise ResolveError(msg)

    anime = _direct_anime(user, ids, episode_number)
    if anime:
        return anime

    if kind == MOVIE:
        return _resolve_movie(user, ids)
    return _resolve_show(user, ids, season_number, episode_number)


def _resolve_movie(user, ids):
    tmdb_id = _movie_tmdb_id(ids)
    tracks_movie = tmdb_id and Movie.objects.filter(
        user=user,
        item__source=Sources.TMDB.value,
        item__media_id=tmdb_id,
    ).exists()

    candidates = {}
    if not tracks_movie and user.anime_enabled:
        mapping = _mapping_data()
        if tmdb_id:
            candidates = _anime_targets(mapping, f"tmdb_movie:{tmdb_id}", 1)
        if not candidates and ids.get("imdb"):
            candidates = _anime_targets(mapping, f"imdb_movie:{ids['imdb']}", 1)
    tracked = _tracked_anime(user, candidates) if candidates else None
    if tracked:
        return Target("anime", tracked[0], tracked[1], None, 1, "anime_mapping")
    if tmdb_id:
        return Target("movie", Sources.TMDB.value, tmdb_id, matched_by="tmdb_id")
    if candidates:
        source, media_id, _ = _preferred_anime(candidates)
        return Target("anime", source, media_id, None, 1, "anime_mapping")
    msg = "No movie matches these IDs."
    raise ResolveError(msg)


def _resolve_show(user, ids, season_number, episode_number):
    tmdb_id, found_season, found_episode = _show_tmdb_id(ids)
    if found_season is not None and season_number is None:
        season_number, episode_number = found_season, found_episode
    if not tmdb_id:
        msg = "No TV show matches these IDs."
        raise ResolveError(msg)

    tracks_tv = TV.objects.filter(
        user=user,
        item__source=Sources.TMDB.value,
        item__media_id=tmdb_id,
    ).exists()
    if tracks_tv or not user.anime_enabled or season_number is None:
        return Target(
            "tv", Sources.TMDB.value, tmdb_id, season_number, episode_number, "tmdb_id"
        )

    mapping = _mapping_data()
    candidates = _anime_targets(
        mapping, f"tmdb_show:{tmdb_id}:s{season_number}", episode_number
    )
    if not candidates:
        tvdb_id = ids.get("tvdb") or _tvdb_series_id(tmdb_id)
        if tvdb_id:
            candidates = _anime_targets(
                mapping, f"tvdb_show:{tvdb_id}:s{season_number}", episode_number
            )
    choice = _tracked_anime(user, candidates) or _preferred_anime(candidates)
    if choice:
        source, media_id, episode = choice
        return Target("anime", source, media_id, None, episode, "anime_mapping")
    return Target(
        "tv", Sources.TMDB.value, tmdb_id, season_number, episode_number, "tmdb_id"
    )


def _tvdb_series_id(tmdb_id):
    try:
        return services.get_media_metadata("tv", tmdb_id, Sources.TMDB.value).get(
            "tvdb_id",
        )
    except Exception:  # noqa: BLE001 - only used to improve anime matching
        return None


def tracking_summary(user, target):
    """What the user currently has recorded for the target."""
    if target.media_type == "tv":
        tv = (
            TV.objects.filter(
                user=user,
                item__source=target.source,
                item__media_id=target.media_id,
            )
            .select_related("item")
            .first()
        )
        if tv is None:
            return {"tracked": False}
        summary = {"tracked": True, "status": tv.status, "score": _num(tv.score)}
        if target.season_number is not None:
            season = (
                Season.objects.filter(
                    user=user,
                    item__source=target.source,
                    item__media_id=target.media_id,
                    item__season_number=target.season_number,
                )
                .prefetch_related("episodes__item")
                .first()
            )
            watched = sorted(
                {e.item.episode_number for e in season.episodes.all()}
                if season
                else set(),
            )
            summary["season_status"] = season.status if season else None
            summary["watched_episodes"] = watched
            if target.episode_number is not None:
                summary["episode_watched"] = target.episode_number in watched
        return summary

    model = Anime if target.media_type == "anime" else Movie
    entry = (
        model.objects.filter(
            user=user,
            item__source=target.source,
            item__media_id=target.media_id,
        )
        .order_by("-created_at")
        .first()
    )
    if entry is None:
        return {"tracked": False}
    summary = {
        "tracked": True,
        "status": entry.status,
        "score": _num(entry.score),
        "progress": entry.progress,
        "entries": model.objects.filter(
            user=user,
            item__source=target.source,
            item__media_id=target.media_id,
        ).count(),
    }
    if target.media_type == "anime" and target.episode_number is not None:
        summary["episode_watched"] = entry.progress >= target.episode_number
    if target.media_type == "movie":
        summary["watched"] = entry.status == "Completed"
    return summary


def _num(value):
    return float(value) if value is not None else None
