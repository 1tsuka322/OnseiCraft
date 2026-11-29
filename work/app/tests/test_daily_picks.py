"""Daily Picks regression tests, with synthetic works and HTTP responses."""
import json
import random
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from studio import daily_picks as dp

SOURCE = {"web_base": "https://your-site.example",
          "api_bases": ["https://api1.example.com", "https://api.example.com"]}


def config(values=None):
    return dp.configuration({**SOURCE, **(values or {})})


def work(number, *, ident=None, source=None, raw="耳舐め", chinese="耳舐", score=460):
    return {"id": number if ident is None else ident, "source_id": source or f"RJ{number:08d}",
            "title": f"测试作品 {number}", "tags": [{"name": raw, "i18n": {"zh-cn": {"name": chinese}}}],
            "vas": [{"name": "测试声优"}], "rate_average_2dp": score,
            "mainCoverUrl": "https://covers.invalid/test.jpg"}


class FakeCatalogue:
    def __init__(self):
        self.searches = []
        self.pages = []
        self.preferences = []
        self.general = []

    def search(self, term, exclusions, ages):
        self.searches.append((term, exclusions))
        return list(self.preferences)

    def high_scores(self, page, order, exclusions, ages):
        self.pages.append((page, order))
        return list(self.general)


class RecommendationTests(unittest.TestCase):
    def test_dedupe_balanced_picks_and_blacklisted_preference(self):
        cfg = dp.configuration({"blacklist": [" 禁用标签 ", "ａｂｃ"]})
        inside = [work(n, raw="ABC", chinese="禁用标签") for n in range(1, 6)]
        inside.extend([work(6), work(7)])
        inside[5]["progress"] = "replay"
        client = FakeCatalogue()
        client.preferences = [work(18, ident="0006"), work(19, source="RJ00000007"), work(20),
                              work(21, raw=" AbC "), work(22, chinese="禁用标签"),
                              work(31), work(32), work(33)]
        client.general = [work(40, score=399), work(41, raw="ABC"), work(42), work(43)]
        recent = dp.identities(work(20)) | dp.identities(work(1))
        library, outside, warnings = dp.recommend(client, cfg, {"works": inside}, recent,
                                                   rng=random.Random(9))
        self.assertEqual(len(library), 5)
        self.assertTrue(any(dp.blocked(w, {"禁用标签", "abc"}) for w in library))
        self.assertNotIn("RJ00000001", {w["source_id"] for w in library})
        self.assertEqual({w["id"] for w in outside}, {31, 32, 33, 42, 43})
        self.assertEqual(sum(w["reason"] == "全站高分盲盒" for w in outside), 2)
        self.assertFalse(warnings)
        self.assertFalse(any(dp.clean_name(term[1]) == "abc" for term, _ in client.searches))
        self.assertTrue(any(term == ("tag", "耳舐め") for term, _ in client.searches))

    def test_filter_preserves_allowed_and_caps_refill(self):
        cfg = dp.configuration({"blacklist": ["拉黑"], "filter_library": True})
        inside, removed, retained = work(1, chinese="拉黑"), work(2, chinese="拉黑"), work(3)
        client = FakeCatalogue()
        client.general = [work(4, chinese="拉黑"), work(5), work(6, score=200)]
        old = {"inside": [inside], "outside": [removed, retained]}
        new_inside, new_outside, _ = dp.recommend(client, cfg, {"works": [inside]},
                                                  dp.identities(retained), old, random.Random(3))
        self.assertEqual(new_inside, [])
        self.assertEqual([w["id"] for w in new_outside], [3, 5])
        self.assertEqual(len(client.pages), dp.DISCOVERY_ATTEMPTS)

    def test_merged_aliases_are_transitive_and_review_priority_survives(self):
        first = dict(work(1, source="RJ123456"), collection="review", progress="marked")
        second = dict(work(2, source="RJ01234567"), collection="playlist")
        bridge = work(3, ident="0002", source="RJ123456")
        merged, = dp.merge_library([first, second, bridge])
        self.assertEqual(merged["source_id"], "RJ123456")
        self.assertEqual(merged["progress"], "marked")
        self.assertTrue({"id:1", "id:2", "source_id:rj01234567"} <= dp.identities(merged))

    def test_query_url_bounded_and_local_blacklist_complete(self):
        names = ["黑名单" + str(i) for i in range(200)]
        path = dp.search_path(("tag", "耳舐め/テスト"), names)
        self.assertLessEqual(len(path), 1200)
        self.assertTrue(unquote(path).startswith("/api/search/$tag:耳舐め/テスト$ $-tag:黑名单0$"))
        self.assertNotIn(names[-1], unquote(path))
        self.assertTrue(dp.blocked(work(1, chinese=" 黑名单199 "), set(names)))

    def test_age_precedence_and_ambiguous_nsfw_fallback(self):
        self.assertEqual(dp.age_options({"age_category_string": " R15 ",
                                         "age_category": 3, "nsfw": True}), {"r15"})
        for code, expected in (("1", "general"), (2, "r15"), (3, "adult")):
            self.assertEqual(dp.age_options({"age_category": code}), {expected})
        self.assertEqual(dp.age_options({"age_category_string": "R18"}), {"adult"})
        self.assertEqual(dp.age_options({"nsfw": True}), {"adult"})
        non_adult = {"nsfw": False}
        self.assertTrue(dp.Screening(dp.configuration({"allowed_ages": ["general"]})).rejects(non_adult))
        self.assertFalse(dp.Screening(dp.configuration({"allowed_ages": ["general", "r15"]})).rejects(non_adult))
        self.assertTrue(dp.Screening(dp.configuration({"allowed_ages": ["general", "r15"]})).rejects({}))
        self.assertEqual(dp.configuration({"allowed_ages": []})["allowed_ages"], list(dp.AGE_LABELS))

    def test_all_filters_validate_retained_works_and_scope(self):
        cfg = dp.configuration({"blacklist": ["禁用"], "title_blacklist": [" ＤＥＭＯ "],
                                "allowed_ages": ["general"]})
        library_work = dict(work(1), age_category_string="adult")
        library = {"works": [library_work]}
        permitted = dict(work(2), age_category=1)
        age_hit = dict(work(3), age_category=2)
        title_hit = dict(work(4), age_category=1, title="前缀 demo 后缀")
        tag_hit = dict(work(5, chinese=" 禁用 "), age_category=1)
        old = {"inside": [library_work], "outside": [permitted, age_hit, title_hit, tag_hit]}
        client = FakeCatalogue()
        client.general = [age_hit, title_hit, tag_hit, dict(work(6), age_category=1)]
        for filter_library in (False, True):
            inside, outside, _ = dp.recommend(client, dict(cfg, filter_library=filter_library),
                                               library, dp.identities(permitted), old, random.Random(9))
            self.assertEqual([item["id"] for item in inside], [] if filter_library else [1])
            self.assertEqual([item["id"] for item in outside], [2, 6])

    def test_filtering_upgrades_cached_cards_and_keeps_history(self):
        with tempfile.TemporaryDirectory() as folder:
            cfg = config({"title_blacklist": ["演示"], "allowed_ages": ["general"]})
            cache = dp.DailyCache(folder, cfg)
            preserved = dict(work(7), age_category_string="general", reason="全站高分盲盒")
            removed = dict(work(8), age_category_string="general", title="演示作品")
            cache.save({"inside": [], "outside": [preserved, removed], "policy": [[], False]})
            client = FakeCatalogue()
            client.general = [dict(work(i), age_category_string="general") for i in range(9, 15)]
            updated = dp.load_picks(cache, client, cfg, "filter")
            self.assertEqual(len(updated["outside"]), 5)
            self.assertEqual(updated["outside"][0], preserved)
            self.assertNotIn(8, {item["id"] for item in updated["outside"]})
            self.assertEqual(cache.current(), updated)
            self.assertTrue(dp.identities(removed) <= cache.recent())


class Transport:
    def __init__(self, handle):
        self.handle = handle
        self.calls = []

    def get_bytes(self, url, headers, data):
        self.calls.append((url, headers.copy(), data))
        return json.dumps(self.handle(url, headers, data)).encode()


class ServiceTests(unittest.TestCase):
    def test_privacy_preview_is_local_and_defaults_to_r18(self):
        self.assertEqual(dp.configuration()["cover_blur"], "adult")
        self.assertIs(dp.configuration()["protect_card_text"], True)
        self.assertEqual(dp.configuration({"cover_blur": []})["cover_blur"], "adult")
        for mode in dp.COVER_BLUR_MODES:
            self.assertEqual(dp.configuration({"cover_blur": mode})["cover_blur"], mode)
            self.assertEqual(dp.policy(dp.configuration({"cover_blur": mode})), dp.policy(dp.configuration()))
        cover_only = dp.configuration({"protect_card_text": False})
        self.assertIs(cover_only["protect_card_text"], False)
        self.assertEqual(dp.policy(cover_only), dp.policy(dp.configuration()))

    def test_age_and_tag_filters_reach_both_endpoints(self):
        client = dp.KikoeruClient(config(), Transport(lambda *_: {"works": []}))
        client.search(("va", "声優"), ["禁用"], ("general",))
        client.high_scores(2, "rate_average_2dp", ["禁用"], ("general", "r15"))
        requests = [unquote(urlsplit(url).path) for url, _, _ in client.transport.calls]
        self.assertEqual(requests, ["/api/search/$va:声優$ $age:general$ $-tag:禁用$",
                                    "/api/search/$-age:adult$ $-tag:禁用$"])

    def test_tag_catalogue_and_anonymous_fallback(self):
        tag = work(1)["tags"][0]

        def handle(url, headers, data):
            if url.endswith("/api/tags"):
                if "Authorization" in headers:
                    return {"tags": [tag]}
                raise dp.HttpError(401)
            self.assertNotIn("Authorization", headers)
            return {"works": [work(1)]}

        for token, source in (("a.b.c", "tags"), ("", "works")):
            client = dp.KikoeruClient(config({"token": token}), Transport(handle))
            self.assertEqual(client.tag_catalogue(), {"source": source, "names": [["耳舐め", "耳舐"]]})

    def test_empty_and_legacy_sources_do_not_request(self):
        default = dp.configuration()
        self.assertEqual((default["web_base"], default["api_bases"]), ("", []))
        for cfg in (default, config({"source_confirmed": False, "token": "a.b.c"})):
            self.assertFalse(dp.has_source(cfg))
            transport = Transport(lambda *_: self.fail("Network request without a configured source"))
            with self.assertRaises(dp.PicksError):
                dp.KikoeruClient(cfg, transport).high_scores(1, "rate_average_2dp")
            self.assertFalse(transport.calls)

    def test_web_only_fallback_and_api_only_origin(self):
        cfg = dp.configuration({"web_base": "https://www.your-site.example/"})
        self.assertEqual(cfg["api_bases"], [])
        self.assertEqual(dp.api_candidates(cfg), ["https://www.your-site.example", "https://api.your-site.example"])

        def handle(url, headers, data):
            if urlsplit(url).hostname == "www.your-site.example":
                return {"message": "This host serves the website"}
            return {"works": [work(1)]}

        client = dp.KikoeruClient(cfg, Transport(handle))
        self.assertEqual(len(client.high_scores(1, "rate_average_2dp")), 1)
        self.assertEqual([urlsplit(url).hostname for url, _, _ in client.transport.calls],
                         ["www.your-site.example", "api.your-site.example"])
        api_only = dp.configuration({"api_bases": ["https://api.example.com"]})
        self.assertTrue(dp.has_source(api_only))
        transport = Transport(lambda *_: {"works": []})
        dp.KikoeruClient(api_only, transport).high_scores(1, "rate_average_2dp")
        self.assertNotIn("Origin", transport.calls[0][1])
        ip = dp.configuration({"web_base": "https://127.0.0.1:8443"})
        self.assertEqual(dp.api_candidates(ip), ["https://127.0.0.1:8443"])

    def test_share_strings_are_validated_and_only_contain_addresses(self):
        source = dp.decode_source(json.dumps(dict(SOURCE, username="example-user", password="example-secret",
                                                  token="a.b.c", proxy="http://proxy.example:8080")))
        self.assertEqual(source, SOURCE)
        exported = dp.encode_source(source["web_base"], source["api_bases"])
        self.assertEqual(dp.decode_source(exported), SOURCE)
        for web in ("https://user@example.com", "https://example.com?token=abc", "https://example.com/a",
                    "https:///example.com", "http://example.com"):
            with self.assertRaises(dp.PicksError):
                dp.decode_source(json.dumps({"web_base": web, "api_bases": []}))
        for value in ("{}", "not base64!", '{"web_base": "", "api_bases": "bad"}'):
            with self.assertRaises(dp.PicksError):
                dp.decode_source(value)

    def test_browser_token_wrappers_and_manual_proxy(self):
        self.assertEqual(dp.parse_token('"__q_strn|first.second.third"'), "first.second.third")
        self.assertEqual(dp.parse_token("Bearer first.second.third"), "first.second.third")
        self.assertEqual(dp.parse_proxy("socks5://127.0.0.1:1080").scheme, "socks5")
        with self.assertRaises(dp.PicksError):
            dp.parse_token("first.second.third\r\nX-Fake: extra")

    def test_authenticated_pagination_and_mirror_failover(self):
        cfg = config({"token": "first.second.third"})
        page_fixtures = {
            ("/api/review", "1", ""): ("works", [dict(work(1), progress="listening")], 2),
            ("/api/review", "2", ""): ("works", [work(2)], 2),
            ("/api/playlist/get-playlists", "1", ""): ("playlists", [{"id": "created"}], 2),
            ("/api/playlist/get-playlists", "2", ""): ("playlists", [{"id": "saved"}], 2),
            ("/api/playlist/get-playlist-works", "1", "created"): ("works", [work(1)], 2),
            ("/api/playlist/get-playlist-works", "2", "created"): ("works", [work(3)], 2),
            ("/api/playlist/get-playlist-works", "1", "saved"): ("works", [work(4)], 1),
        }

        def handle(url, headers, data):
            parsed = urlsplit(url)
            if parsed.hostname == "api1.example.com":
                raise dp.HttpError(502)
            self.assertEqual(headers["Authorization"], "Bearer first.second.third")
            params = parse_qs(parsed.query)
            if parsed.path == "/api/playlist/get-playlists":
                self.assertEqual(params["filterBy"], ["all"])
            key = parsed.path, params["page"][0], params.get("id", [""])[0]
            name, rows, total = page_fixtures[key]
            pagination = {"currentPage": key[1], "pageSize": 1}
            pagination["totalPages" if name == "playlists" else "totalCount"] = total
            return {name: rows, "pagination": pagination}

        transport = Transport(handle)
        client = dp.KikoeruClient(cfg, transport)
        lib = dp.sync_library(client)
        self.assertEqual(len(transport.calls), 8)
        self.assertEqual((lib["review_count"], lib["playlist_count"]), (2, 2))
        self.assertEqual({row["id"] for row in lib["works"]}, {1, 2, 3, 4})
        self.assertEqual(next(row["progress"] for row in lib["works"] if row["id"] == 1), "listening")

    def test_login_uses_required_payload_and_separate_public_headers(self):
        cfg = config({"token": "old.stored.token"})

        def handle(url, headers, data):
            self.assertNotIn("Authorization", headers)
            if url.endswith("/api/auth/me"):
                self.assertEqual(json.loads(data), {"name": "example-user", "password": "example-password"})
                return {"user": {"token": "new.fresh.token"}}
            return {"works": [work(2)]}

        client = dp.KikoeruClient(cfg, Transport(handle))
        self.assertEqual(client.login("example-user", "example-password"), "new.fresh.token")
        self.assertEqual(len(client.high_scores(1, "rate_average_2dp")), 1)

    def test_cache_and_three_day_prevention(self):
        with tempfile.TemporaryDirectory() as root:
            cfg = config()
            cache = dp.DailyCache(root, cfg)
            cache.day = "2026-11-29"
            client = FakeCatalogue()
            client.general = [work(n) for n in range(1, 35)]
            cache.save({"inside": [], "outside": [work(1)]})
            cache.day = "2026-12-02"
            self.assertFalse(cache.recent())
            first = dp.load_picks(cache, client, cfg, "open")
            self.assertEqual(len(first["outside"]), 5)
            self.assertEqual(first, dp.load_picks(cache, None, cfg, "open"))
            second = dp.load_picks(cache, client, cfg, "refresh")
            self.assertFalse({w["source_id"] for w in first["outside"]} &
                             {w["source_id"] for w in second["outside"]})
            self.assertNotEqual(dp.DailyCache(root, config({"token": "a.b.c"})).folder,
                                cache.folder)

    def test_incomplete_library_cannot_claim_unowned_works(self):
        with tempfile.TemporaryDirectory() as root:
            cfg = config({"token": "a.b.c"})
            cache = dp.DailyCache(Path(root), cfg)

            def fail(url, headers, data):
                raise dp.HttpError(401)

            transport = Transport(fail)
            result = dp.load_picks(cache, dp.KikoeruClient(cfg, transport), cfg, "open")
            self.assertEqual(len(transport.calls), 1)
            self.assertEqual(result["outside"], [])
            self.assertTrue(result["warnings"])
            self.assertFalse(cache.library_path.exists())


if __name__ == "__main__":
    unittest.main()
