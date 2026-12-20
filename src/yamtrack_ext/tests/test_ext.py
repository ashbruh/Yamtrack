from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APITestCase

from app.models import TV, Anime, Episode, Item, MediaTypes, Movie, Season, Sources

SHOW_TMDB = "1399"
SHOW_IMDB = "tt0944947"
MOVIE_TMDB = "27205"
MOVIE_IMDB = "tt1375666"
ANIME_TMDB = "209867"  # an anime show mapped to MAL 52991 for season 1
ANIME_MAL = "52991"
ANIME_ANILIST = "154587"

MAPPINGS = {
    f"tmdb_show:{ANIME_TMDB}:s1": {
        f"mal:{ANIME_MAL}": {"1-28": "1-28"},
        f"anilist:{ANIME_ANILIST}": {"1-28": "1-28"},
    },
    f"mal:{ANIME_MAL}": {f"anilist:{ANIME_ANILIST}": {"1-28": "1-28"}},
    f"anilist:{ANIME_ANILIST}": {f"mal:{ANIME_MAL}": {"1-28": "1-28"}},
}


def fake_find(external_id, _source):
    if external_id == SHOW_IMDB:
        return {"tv_results": [{"id": int(SHOW_TMDB)}]}
    if external_id == MOVIE_IMDB:
        return {"movie_results": [{"id": int(MOVIE_TMDB)}]}
    if external_id == "tt-episode":
        return {
            "tv_episode_results": [
                {"show_id": int(SHOW_TMDB), "season_number": 2, "episode_number": 3},
            ],
        }
    return {}


def fake_metadata(media_type, media_id, source, season_numbers=None, *_args):
    episodes = [{"episode_number": n, "air_date": "2020-01-01"} for n in range(1, 11)]
    season = {
        "title": "Show",
        "image": "https://example.com/s.jpg",
        "episodes": episodes,
        "max_progress": 10,
    }
    if media_type == "tv_with_seasons":
        data = {"title": "Show", "image": "https://example.com/t.jpg"}
        for number in season_numbers or [1]:
            data[f"season/{number}"] = season
        return data
    if media_type == MediaTypes.SEASON.value:
        return season
    max_progress = {"anime": 28, "movie": 1}.get(media_type, 10)
    return {
        "title": f"{media_type} {media_id}",
        "image": "https://example.com/x.jpg",
        "max_progress": max_progress,
        "related": {"seasons": []},
        "details": {"seasons": 1},
        "tvdb_id": None,
    }


class ExtTestCase(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(
            username="ext-user",
            password="ext-pass-12345",
        )
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {self.user.token}"}
        for target, kwargs in (
            ("app.providers.tmdb.find", {"side_effect": fake_find}),
            ("app.providers.services.get_media_metadata", {"side_effect": fake_metadata}),
            ("integrations.webhooks.anime_mappings.fetch_mapping_data", {"return_value": MAPPINGS}),
            ("app.models.Item.fetch_releases", {"return_value": None}),
        ):
            patcher = patch(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def scrobble(self, body, **extra):
        return self.client.post(
            "/api/ext/v1/scrobble",
            body,
            format="json",
            **self.auth,
            **extra,
        )


class InfoAndAuthTests(ExtTestCase):
    def test_info_is_public(self):
        response = self.client.get("/api/ext/v1/info")
        self.assertEqual(response.status_code, 200)
        self.assertIn("scrobble", response.json()["features"])

    def test_token_exchange(self):
        response = self.client.post(
            "/api/ext/v1/auth/token",
            {"username": "ext-user", "password": "ext-pass-12345"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["token"], self.user.token)

    def test_token_works_on_official_api(self):
        response = self.client.get("/api/v1/media/", **self.auth)
        self.assertEqual(response.status_code, 200)

    def test_bad_password_and_rate_limit(self):
        body = {"username": "ext-user", "password": "nope"}
        for _ in range(10):
            response = self.client.post("/api/ext/v1/auth/token", body, format="json")
            self.assertEqual(response.status_code, 401)
        response = self.client.post("/api/ext/v1/auth/token", body, format="json")
        self.assertEqual(response.status_code, 429)

    def test_extras_require_auth(self):
        response = self.client.get("/api/ext/v1/resolve?type=movie&tmdb=1")
        self.assertEqual(response.status_code, 401)
        response = self.client.post("/api/ext/v1/scrobble", {}, format="json")
        self.assertEqual(response.status_code, 401)

    def test_unknown_ext_path_is_json_404(self):
        response = self.client.get("/api/ext/v1/nope", **self.auth)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response["Content-Type"], "application/json")


class ResolveTests(ExtTestCase):
    def get(self, query):
        return self.client.get(f"/api/ext/v1/resolve?{query}", **self.auth)

    def test_show_by_series_imdb(self):
        data = self.get(f"type=episode&imdb={SHOW_IMDB}&season=1&episode=2").json()
        self.assertEqual(data["target"]["media_type"], "tv")
        self.assertEqual(data["target"]["media_id"], SHOW_TMDB)
        self.assertEqual(data["target"]["season_number"], 1)
        self.assertFalse(data["tracking"]["tracked"])

    def test_episode_level_imdb(self):
        data = self.get("type=episode&imdb=tt-episode").json()
        target = data["target"]
        self.assertEqual(
            (target["media_id"], target["season_number"], target["episode_number"]),
            (SHOW_TMDB, 2, 3),
        )

    def test_movie_by_imdb(self):
        data = self.get(f"type=movie&imdb={MOVIE_IMDB}").json()
        self.assertEqual(data["target"]["media_type"], "movie")
        self.assertEqual(data["target"]["media_id"], MOVIE_TMDB)

    def test_anime_show_maps_to_mal(self):
        data = self.get(f"type=episode&tmdb={ANIME_TMDB}&season=1&episode=5").json()
        self.assertEqual(data["target"]["media_type"], "anime")
        self.assertEqual(data["target"]["source"], Sources.MAL.value)
        self.assertEqual(data["target"]["media_id"], ANIME_MAL)
        self.assertEqual(data["target"]["episode_number"], 5)

    def test_tracked_tv_beats_anime_mapping(self):
        item = Item.objects.create(
            media_id=ANIME_TMDB,
            source=Sources.TMDB.value,
            media_type=MediaTypes.TV.value,
            title="Anime as TV",
            image="https://example.com/x.jpg",
        )
        TV.objects.create(item=item, user=self.user, status="In progress")
        data = self.get(f"type=episode&tmdb={ANIME_TMDB}&season=1&episode=5").json()
        self.assertEqual(data["target"]["media_type"], "tv")

    def test_anilist_entry_preferred_when_user_tracks_it(self):
        item = Item.objects.create(
            media_id=ANIME_ANILIST,
            source=Sources.ANILIST.value,
            media_type=MediaTypes.ANIME.value,
            title="Anime",
            image="https://example.com/x.jpg",
        )
        Anime.objects.create(item=item, user=self.user, status="In progress", progress=3)
        data = self.get(f"type=episode&mal={ANIME_MAL}&episode=4").json()
        self.assertEqual(data["target"]["source"], Sources.ANILIST.value)
        self.assertFalse(data["tracking"]["episode_watched"])

    def test_anime_disabled_keeps_tv(self):
        self.user.anime_enabled = False
        self.user.save()
        data = self.get(f"type=episode&tmdb={ANIME_TMDB}&season=1&episode=5").json()
        self.assertEqual(data["target"]["media_type"], "tv")

    def test_no_ids(self):
        self.assertEqual(self.get("type=movie").status_code, 404)

    def test_bad_type(self):
        self.assertEqual(self.get("type=book&tmdb=1").status_code, 404)

    def test_unknown_imdb(self):
        self.assertEqual(self.get("type=movie&imdb=tt0000000").status_code, 404)


class ScrobbleTests(ExtTestCase):
    def episode(self, season=1, episode=1, **extra):
        return {
            "type": "episode",
            "ids": {"imdb": SHOW_IMDB},
            "season": season,
            "episode": episode,
            **extra,
        }

    def test_episode_recorded_and_season_created(self):
        response = self.scrobble(self.episode(1, 3))
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["result"], "recorded")
        self.assertEqual(response.json()["tracking"]["watched_episodes"], [3])
        season = Season.objects.get(user=self.user, item__season_number=1)
        self.assertEqual(season.status, "In progress")
        self.assertTrue(TV.objects.filter(user=self.user, item__media_id=SHOW_TMDB).exists())

    def test_episode_duplicate_within_window(self):
        self.scrobble(self.episode(1, 1))
        response = self.scrobble(self.episode(1, 1))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"], "duplicate")
        self.assertEqual(Episode.objects.filter(related_season__user=self.user).count(), 1)

    def test_episode_rewatch_outside_window(self):
        earlier = (timezone.now() - timedelta(days=2)).isoformat()
        self.scrobble(self.episode(1, 1, watched_at=earlier))
        response = self.scrobble(self.episode(1, 1))
        self.assertEqual(response.json()["result"], "recorded")
        self.assertEqual(Episode.objects.filter(related_season__user=self.user).count(), 2)

    def test_episode_unwatch(self):
        self.scrobble(self.episode(1, 2))
        response = self.scrobble(self.episode(1, 2, action="unwatched"))
        self.assertEqual(response.json()["result"], "removed")
        self.assertEqual(Episode.objects.filter(related_season__user=self.user).count(), 0)
        response = self.scrobble(self.episode(1, 2, action="unwatched"))
        self.assertEqual(response.json()["result"], "nothing_to_remove")

    def test_idempotency_key(self):
        earlier = (timezone.now() - timedelta(days=2)).isoformat()
        body = self.episode(1, 4, watched_at=earlier, idempotency_key="abc")
        self.scrobble(body)
        response = self.scrobble({**body, "watched_at": timezone.now().isoformat()})
        self.assertEqual(response.json()["result"], "duplicate")
        self.assertEqual(Episode.objects.filter(related_season__user=self.user).count(), 1)

    def test_episode_requires_numbers(self):
        response = self.scrobble({"type": "episode", "ids": {"tmdb": SHOW_TMDB}})
        self.assertEqual(response.status_code, 400)

    def test_movie_watch_and_rewatch(self):
        body = {"type": "movie", "ids": {"imdb": MOVIE_IMDB}}
        self.assertEqual(self.scrobble(body).json()["result"], "recorded")
        self.assertEqual(self.scrobble(body).json()["result"], "duplicate")
        movie = Movie.objects.get(user=self.user)
        movie.end_date = timezone.now() - timedelta(days=30)
        movie.save()
        response = self.scrobble(body)
        self.assertEqual(response.json()["result"], "recorded")
        self.assertEqual(Movie.objects.filter(user=self.user).count(), 2)
        self.assertEqual(response.json()["tracking"]["entries"], 2)

    def test_planned_movie_gets_completed(self):
        item = Item.objects.create(
            media_id=MOVIE_TMDB,
            source=Sources.TMDB.value,
            media_type=MediaTypes.MOVIE.value,
            title="Inception",
            image="https://example.com/x.jpg",
        )
        Movie.objects.create(item=item, user=self.user, status="Planning")
        self.scrobble({"type": "movie", "ids": {"tmdb": MOVIE_TMDB}})
        movie = Movie.objects.get(user=self.user)
        self.assertEqual(movie.status, "Completed")
        self.assertIsNotNone(movie.end_date)

    def test_movie_unwatch(self):
        body = {"type": "movie", "ids": {"tmdb": MOVIE_TMDB}}
        self.scrobble(body)
        response = self.scrobble({**body, "action": "unwatched"})
        self.assertEqual(response.json()["result"], "removed")
        self.assertEqual(Movie.objects.get(user=self.user).status, "In progress")

    def test_anime_progress(self):
        body = {"type": "episode", "ids": {"tmdb": ANIME_TMDB}, "season": 1}
        self.scrobble({**body, "episode": 1})
        response = self.scrobble({**body, "episode": 2})
        self.assertEqual(response.json()["result"], "recorded")
        anime = Anime.objects.get(user=self.user)
        self.assertEqual((anime.item.media_id, anime.progress), (ANIME_MAL, 2))
        self.assertEqual(self.scrobble({**body, "episode": 2}).json()["result"], "duplicate")

    def test_anime_last_episode_completes(self):
        self.scrobble({"type": "episode", "ids": {"mal": ANIME_MAL}, "episode": 28})
        anime = Anime.objects.get(user=self.user)
        self.assertEqual(anime.status, "Completed")

    def test_anime_planning_resumes(self):
        item = Item.objects.create(
            media_id=ANIME_MAL,
            source=Sources.MAL.value,
            media_type=MediaTypes.ANIME.value,
            title="Anime",
            image="https://example.com/x.jpg",
        )
        Anime.objects.create(item=item, user=self.user, status="Planning", progress=0)
        self.scrobble({"type": "episode", "ids": {"mal": ANIME_MAL}, "episode": 1})
        anime = Anime.objects.get(user=self.user)
        self.assertEqual((anime.status, anime.progress), ("In progress", 1))

    def test_anime_unwatch(self):
        self.scrobble({"type": "episode", "ids": {"mal": ANIME_MAL}, "episode": 3})
        response = self.scrobble(
            {"type": "episode", "ids": {"mal": ANIME_MAL}, "episode": 3, "action": "unwatched"},
        )
        self.assertEqual(response.json()["result"], "removed")
        self.assertEqual(Anime.objects.get(user=self.user).progress, 2)

    def test_bad_inputs(self):
        self.assertEqual(self.scrobble({**self.episode(), "action": "x"}).status_code, 400)
        self.assertEqual(
            self.scrobble({**self.episode(), "watched_at": "yesterday"}).status_code, 400
        )
        self.assertEqual(self.scrobble({**self.episode(), "season": "one"}).status_code, 400)

    def test_user_isolation(self):
        other = get_user_model().objects.create_user(username="other")
        self.scrobble(self.episode(1, 1))
        self.assertFalse(Season.objects.filter(user=other).exists())


class UpNextTests(ExtTestCase):
    def test_up_next_groups_in_progress_and_planning(self):
        self.client.post(
            "/api/ext/v1/scrobble",
            {"type": "episode", "ids": {"mal": ANIME_MAL}, "episode": 3},
            format="json",
            **self.auth,
        )
        item = Item.objects.create(
            media_id=MOVIE_TMDB,
            source=Sources.TMDB.value,
            media_type=MediaTypes.MOVIE.value,
            title="Inception",
            image="https://example.com/x.jpg",
        )
        Movie.objects.create(item=item, user=self.user, status="Planning")
        data = self.client.get("/api/ext/v1/up_next", **self.auth).json()
        statuses = [s["status"] for s in data["sections"]]
        self.assertEqual(statuses, ["In progress", "Planning"])
        in_progress = data["sections"][0]["results"]
        self.assertEqual(in_progress[0]["media_type"], "anime")
        self.assertEqual(in_progress[0]["progress"], 3)
        self.assertIn("max_progress", in_progress[0])
        self.assertIn("next_event", in_progress[0])
        self.assertEqual(data["sections"][1]["results"][0]["item"]["media_id"], MOVIE_TMDB)

    def test_up_next_filters_types(self):
        self.client.post(
            "/api/ext/v1/scrobble",
            {"type": "episode", "ids": {"mal": ANIME_MAL}, "episode": 3},
            format="json",
            **self.auth,
        )
        data = self.client.get("/api/ext/v1/up_next?media_types=tv", **self.auth).json()
        self.assertEqual(data["sections"][0]["results"], [])


class SeasonEpisodesTests(ExtTestCase):
    def test_season_lists_episodes_with_watches(self):
        self.scrobble({"type": "episode", "ids": {"tmdb": SHOW_TMDB}, "season": 1, "episode": 2})

        def process(season_metadata, tracked):
            return [
                {
                    "episode_number": n,
                    "title": f"Episode {n}",
                    "overview": "",
                    "image": None,
                    "air_date": "2020-01-01",
                    "runtime_minutes": 50,
                    "history": tracked.get(n, []),
                }
                for n in range(1, 4)
            ]

        with patch("app.providers.tmdb.process_episodes", side_effect=process):
            response = self.client.get(f"/api/ext/v1/seasons/tmdb/{SHOW_TMDB}/1", **self.auth)
        self.assertEqual(response.status_code, 200)
        episodes = response.json()["episodes"]
        self.assertEqual([e["watched"] for e in episodes], [False, True, False])
        self.assertEqual(len(episodes[1]["watches"]), 1)

    def test_season_bad_source(self):
        response = self.client.get("/api/ext/v1/seasons/nope/1/1", **self.auth)
        self.assertEqual(response.status_code, 400)
