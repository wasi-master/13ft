"""Offline regression tests. Run: python -m unittest discover -s tests -v."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import portable as web

ARTICLE = "<html><head><title>Article</title></head><body><p>Useful article content.</p></body></html>"
URL = "https://example.com/news/article"


class AppTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"LOCALE": "en"})
        self.env.start()
        self.addCleanup(self.env.stop)
        network = patch.object(web.requests.sessions.Session, "request", side_effect=AssertionError("Unexpected network access"))
        self.network = network.start()
        self.addCleanup(network.stop)
        web.jobs.clear()
        web.page_cache.clear()
        web.load_strings_for_locale.cache_clear()
        self.addCleanup(web.jobs.clear)
        self.addCleanup(web.page_cache.clear)
        self.addCleanup(web.load_strings_for_locale.cache_clear)
        self.client = web.app.test_client()
        self.strings = web.load_strings()

    def test_home_renders_form(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Enter Website Link", response.data)
        self.assertIn(b'<form', response.data)

    def test_portuguese_home(self):
        with patch.dict(os.environ, {"LOCALE": "pt"}):
            response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'lang="pt"', response.data)

    def test_unknown_locale_falls_back_to_english(self):
        with patch.dict(os.environ, {"LOCALE": "nonexistent"}):
            self.assertEqual(web.load_strings()["lang"], "en")

    def test_locale_path_traversal_falls_back(self):
        with patch.dict(os.environ, {"LOCALE": "../../etc/passwd"}):
            self.assertEqual(web.get_locale(), "en")

    def test_article_post_returns_processed_result(self):
        with patch.object(web, "bypass_paywall", return_value=ARTICLE) as fetch:
            response = self.client.post("/article", data={"link": URL})
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Useful article content", response.data)
        fetch.assert_called_once_with(URL, self.strings)

    def test_article_requires_link(self):
        self.assertEqual(self.client.post("/article", data={}).status_code, 400)

    def test_article_errors_are_user_facing(self):
        cases = [
            (web.requests.exceptions.Timeout(), "timeout_error", 400),
            (web.requests.exceptions.ConnectionError(), "connection_error", 400),
            (web.requests.exceptions.RequestException(), "request_error", 400),
            (RuntimeError("private details"), "unexpected_error", 500),
        ]
        for error, message, status in cases:
            with self.subTest(error=type(error).__name__), patch.object(web, "bypass_paywall", side_effect=error):
                response = self.client.post("/article", data={"link": URL})
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.get_data(as_text=True), self.strings[message])

    def test_article_custom_error(self):
        with patch.object(web, "bypass_paywall", side_effect=web.UserFacingError("Unavailable")):
            response = self.client.post("/article", data={"link": URL})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_data(as_text=True), "Unavailable")

    def test_cached_article_avoids_fetch(self):
        web.page_cache[URL] = {"html": ARTICLE, "timestamp": web.time.time()}
        with patch.object(web, "bypass_paywall") as fetch:
            response = self.client.get("/" + URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_data(as_text=True), ARTICLE)
        fetch.assert_not_called()

    def test_status_requires_url(self):
        self.assertEqual(self.client.get("/status").status_code, 400)

    def test_status_stream_success_and_cleanup(self):
        def start(thread):
            thread._target(*thread._args, **thread._kwargs)
        with patch.object(web.threading.Thread, "start", start), patch.object(web, "bypass_paywall", return_value=ARTICLE):
            response = self.client.get("/status", query_string={"url": URL})
            body = response.get_data(as_text=True)
        self.assertEqual(response.mimetype, "text/event-stream")
        event = json.loads(body.split("data: ", 1)[1].strip())
        self.assertEqual(event, {"step": "done", "redirect": "/" + URL})
        self.assertEqual(web.jobs, {})
        self.assertEqual(web.page_cache[URL]["html"], ARTICLE)

    def test_status_stream_failure_and_cleanup(self):
        def start(thread):
            thread._target(*thread._args, **thread._kwargs)
        with patch.object(web.threading.Thread, "start", start), patch.object(web, "bypass_paywall", side_effect=web.requests.exceptions.Timeout()):
            response = self.client.get("/status", query_string={"url": URL})
            body = response.get_data(as_text=True)
        self.assertIn("event: error_msg", body)
        self.assertIn(self.strings["timeout_error"], body)
        self.assertEqual(web.jobs, {})
        self.assertEqual(web.page_cache, {})

    def test_status_stream_decodes_the_url_once(self):
        def start(thread):
            thread._target(*thread._args, **thread._kwargs)
        cases = {
            "https://example.com/search?q=salt%26pepper&c=%23food": "https://example.com/search?q=salt%26pepper&c=%23food",
            "https%3A%2F%2Fexample.com%2Fnews%2Farticle": URL,
        }
        for link, expected in cases.items():
            with self.subTest(link), patch.object(web.threading.Thread, "start", start), patch.object(web, "bypass_paywall", return_value=ARTICLE) as fetch:
                self.client.get("/status", query_string={"url": link}).get_data()
                self.assertEqual(fetch.call_args.args[0], expected)

    def test_status_redirect_finds_the_cached_page(self):
        def start(thread):
            thread._target(*thread._args, **thread._kwargs)
        links = [
            "https://example.com/wiki/%E0%A6%AC%E0%A6%BE",
            "https://example.com/search?q=salt%26pepper&c=%23food",
        ]
        for link in links:
            with self.subTest(link), patch.object(web.threading.Thread, "start", start), patch.object(web, "bypass_paywall", return_value=ARTICLE) as fetch:
                body = self.client.get("/status", query_string={"url": link}).get_data(as_text=True)
                redirect = json.loads(body.split("data: ", 1)[1].strip())["redirect"]
                self.assertEqual(self.client.get(redirect).get_data(as_text=True), ARTICLE)
                fetch.assert_called_once()

    def test_html_fixes_relative_links(self):
        soup = web.BeautifulSoup(web.process_html_document(ARTICLE, URL), "html.parser")
        self.assertEqual(soup.base["href"], "https://example.com/news/")
        self.assertIn("Useful article content", soup.get_text())

    def test_html_replaces_existing_base(self):
        source = '<html><head><base href="/"></head><body>Article</body></html>'
        soup = web.BeautifulSoup(web.process_html_document(source, URL), "html.parser")
        self.assertEqual(len(soup.find_all("base")), 1)
        self.assertEqual(soup.base["href"], "https://example.com/")

    def test_html_keeps_base_on_another_host(self):
        source = '<html><head><base href="https://cdn.example.com/app/"></head><body>Article</body></html>'
        soup = web.BeautifulSoup(web.process_html_document(source, URL), "html.parser")
        self.assertEqual(soup.base["href"], "https://cdn.example.com/app/")

    def test_direct_fetch_adds_scheme_and_googlebot(self):
        response = Mock(status_code=200, text=ARTICLE, url=URL, headers={"Content-Type": "text/html; charset=utf-8"})
        with patch.object(web, "fetch_url", return_value=response) as get:
            result = web.bypass_paywall("example.com/news/article", self.strings)
        get.assert_called_once_with(URL, headers=web.googlebot_headers, timeout=30)
        self.assertIn("Useful article content", result)

    def test_configured_fetcher_supplies_article_and_final_url(self):
        endpoint = "http://fetcher:8080/fetch"
        final_url = "https://example.org/other/article"
        response = Mock(status_code=200)
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.iter_content.return_value = [json.dumps({"source": {
            "url": final_url, "media_type": "text/html", "document": ARTICLE,
        }}).encode()]
        self.network.side_effect = None
        self.network.return_value = response
        with patch.dict(web.app.config, {"ARTICLE_FETCH_ENDPOINT": endpoint}):
            page = self.client.post("/article", data={"link": URL + "?q=a%26b"})
            self.assertNotIn("Content-Security-Policy", self.client.get("/").headers)
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"https://example.org/other/", page.data)
        self.assertIn(b"Useful article content", page.data)
        self.assertTrue(page.headers["Content-Security-Policy"].startswith("sandbox;"))
        self.network.assert_called_once_with(
            "POST", endpoint, json={"url": URL + "?q=a%26b"}, data=None,
            timeout=(3, 25), allow_redirects=False, stream=True,
        )

    def test_configured_fetcher_failure_does_not_use_other_fetch_methods(self):
        endpoint = "http://fetcher:8080/fetch"
        self.network.side_effect = None
        for status, payload in [(302, b""), (503, b""), (200, b"{}"), (200, b"invalid JSON")]:
            with self.subTest(status=status, payload=payload):
                self.network.reset_mock()
                response = Mock(status_code=status)
                response.__enter__ = Mock(return_value=response)
                response.__exit__ = Mock(return_value=False)
                response.iter_content.return_value = [payload]
                self.network.return_value = response
                with patch.dict(web.app.config, {"ARTICLE_FETCH_ENDPOINT": endpoint}):
                    page = self.client.post("/article", data={"link": URL})
                self.assertEqual(page.status_code, 400)
                self.assertEqual(page.get_data(as_text=True), self.strings["request_error"])
                self.network.assert_called_once()

    def test_blocked_response_uses_archive(self):
        response = Mock(status_code=403, text="Blocked", url=URL)
        with patch.object(web, "fetch_url", return_value=response), patch.object(web, "fetch_via_archive_org", return_value=(ARTICLE, URL)) as archive, patch.object(web, "fetch_via_archive_ph") as fallback:
            result = web.bypass_paywall(URL, self.strings)
        self.assertIn("Useful article content", result)
        archive.assert_called_once_with(URL, None)
        fallback.assert_not_called()

    def test_second_archive_is_used_when_first_is_empty(self):
        response = Mock(status_code=403, text="Blocked", url=URL)
        with patch.object(web, "fetch_url", return_value=response), patch.object(web, "fetch_via_archive_org", return_value=(None, None)), patch.object(web, "fetch_via_archive_ph", return_value=(ARTICLE, URL)) as fallback:
            self.assertIn("Useful article content", web.bypass_paywall(URL, self.strings))
        fallback.assert_called_once_with(URL, None)

    def test_all_archives_empty_raise_user_error(self):
        response = Mock(status_code=403, text="Blocked", url=URL)
        with patch.object(web, "fetch_url", return_value=response), patch.object(web, "fetch_via_archive_org", return_value=(None, None)), patch.object(web, "fetch_via_archive_ph", return_value=(None, None)):
            with self.assertRaises(web.UserFacingError) as error:
                web.bypass_paywall(URL, self.strings)
        self.assertEqual(str(error.exception), self.strings["challenge_error"])

    def test_payment_required_response_uses_archive(self):
        response = Mock(status_code=402, text='{"message": "Legal notice"}', url=URL)
        with patch.object(web, "fetch_url", return_value=response), patch.object(web, "fetch_via_archive_org", return_value=(ARTICLE, URL)):
            self.assertIn("Useful article content", web.bypass_paywall(URL, self.strings))

    def test_archive_ph_captcha_is_not_an_article(self):
        # The text comes after megabytes of inline styles on the real page.
        captcha = "<html><head><title>archive.ph</title></head><body>" + "<div style='color:red'>" * 5000 + "Why do I have to complete a CAPTCHA?"
        for status in (200, 429):
            page = Mock(status_code=status, text=captcha, url="https://archive.ph/20260511173530/" + URL)
            with self.subTest(status), patch.object(web, "fetch_url", return_value=page) as get:
                with self.assertRaises(web.ArchiveCaptchaError) as error:
                    web.fetch_via_archive_ph(URL)
                self.assertEqual(error.exception.link, "https://archive.ph/newest/" + URL)
                get.assert_called_once()

    def test_archive_ph_snapshot_about_captchas_is_an_article(self):
        article = "<html><head><title>Why every CAPTCHA is awful - archive.ph</title></head><body><p>A CAPTCHA story.</p></body></html>"
        snapshot = "https://archive.ph/20260511173530/" + URL
        with patch.object(web, "fetch_url", return_value=Mock(status_code=200, text=article, url=snapshot)):
            self.assertEqual(web.fetch_via_archive_ph(URL), (article, snapshot))

    def test_archive_captcha_error_links_to_the_archive(self):
        blocked = Mock(status_code=403, text="Blocked", url=URL)
        link = 'https://archive.ph/newest/https://example.com/"><script>'
        with patch.object(web, "fetch_url", return_value=blocked), patch.object(web, "fetch_via_archive_org", return_value=(None, None)), patch.object(web, "fetch_via_archive_ph", side_effect=web.ArchiveCaptchaError(link)):
            page = self.client.get("/" + URL)
            stream = self.client.get("/status", query_string={"url": URL}).get_data(as_text=True)
        self.assertEqual(page.status_code, 400)
        self.assertIn(web.escape(self.strings["archive_captcha_error"]), page.get_data(as_text=True))
        self.assertIn(f'href="{web.escape(link)}"', page.get_data(as_text=True))
        self.assertNotIn("<script>", page.get_data(as_text=True))
        event = json.loads(stream.rsplit("data: ", 1)[1].strip())
        self.assertEqual(event, {"message": self.strings["archive_captcha_error"], "link": link})
        self.assertEqual(web.page_cache, {})

    def test_unavailable_archive_org_is_reported(self):
        blocked = Mock(status_code=403, text="Blocked", url=URL)
        with patch.object(web, "fetch_url", return_value=blocked), patch.object(web, "fetch_via_archive_org", side_effect=web.ArchiveUnavailableError), patch.object(web, "fetch_via_archive_ph", return_value=(None, None)) as fallback:
            with self.assertRaises(web.UserFacingError) as error:
                web.bypass_paywall(URL, self.strings)
        fallback.assert_called_once()
        self.assertEqual(str(error.exception), self.strings["challenge_error"] + " " + self.strings["archive_org_unavailable"])
        self.assertIsNone(error.exception.link)

    def test_locales_translate_every_string(self):
        for path in (Path(web.__file__).parent / "locales").glob("*.json"):
            with self.subTest(path.stem):
                self.assertEqual(set(json.loads(path.read_text(encoding="utf-8"))), set(web._DEFAULT_STRINGS))

    def test_medium_uses_freedium_before_direct_fetch(self):
        with patch.object(web, "fetch_via_freedium", return_value=(ARTICLE, URL)), patch.object(web, "fetch_url") as get:
            self.assertIn("Useful article content", web.bypass_paywall("https://medium.com/story", self.strings))
        get.assert_not_called()

    def test_page_using_cloudflare_cdn_is_not_a_challenge(self):
        page = (
            '<html><head><script src="https://cdnjs.cloudflare.com/ajax/libs/jquery/3.7.1/jquery.min.js"></script>'
            '<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script></head>'
            "<body><p>Useful article content.</p></body></html>"
        )
        self.assertFalse(web.is_challenge_page(page))

    def test_cloudflare_challenge_and_error_pages_are_detected(self):
        pages = {
            "challenge": "<title>Just a moment...</title><noscript>Enable JavaScript and cookies to continue</noscript>",
            "translated challenge": "<title>Un momento...</title><script>window._cf_chl_opt = {cvId: '3'};</script>",
            "block": '<title>Attention Required! | Cloudflare</title><div id="cf-error-details">',
            "access denied": '<title>Access denied | example.com | Cloudflare</title><div id="cf-error-details">',
        }
        for name, page in pages.items():
            with self.subTest(name):
                self.assertTrue(web.is_challenge_page(page))

    def test_path_link_is_fetched_as_requested(self):
        cases = {
            "/https://example.com/a%2Fb?u=x%26y": "https://example.com/a%2Fb?u=x%26y",
            "/https%3A%2F%2Fexample.com%2Fa%3Fq%3D1%26r%3D2": "https://example.com/a?q=1&r=2",
            "/https:/example.com/a": "https://example.com/a",
            "/http://example.com/a": "http://example.com/a",
            "/http://wiki/a": "http://wiki/a",
            "/example.com/news/article": URL,
            "/example.com": "https://example.com",
            "/https://b%C3%BCcher.example/a": "https://b\u00fccher.example/a",
        }
        for path, expected in cases.items():
            with self.subTest(path), patch.object(web, "bypass_paywall", return_value=ARTICLE) as fetch:
                self.assertEqual(self.client.get(path).status_code, 200)
                self.assertEqual(fetch.call_args.args[0], expected)
            web.page_cache.clear()

    def test_path_link_without_a_raw_uri(self):
        # Not every WSGI server provides RAW_URI or REQUEST_URI.
        with web.app.test_request_context("/" + URL + "?page=2") as context:
            for name in ("RAW_URI", "REQUEST_URI"):
                context.request.environ.pop(name, None)
            self.assertEqual(web.requested_link(), URL + "?page=2")

    def test_stray_asset_request_is_not_fetched(self):
        with patch.object(web, "bypass_paywall") as fetch:
            self.assertEqual(self.client.get("/assets/app.js").status_code, 400)
        fetch.assert_not_called()

    def test_robots_txt_disallows_crawling(self):
        self.assertIn(b"Disallow: /", self.client.get("/robots.txt").data)

    def test_link_without_scheme(self):
        self.assertEqual(web.canonical_url(" httpbin.org/html "), "https://httpbin.org/html")
        self.assertEqual(web.canonical_url("example.com/?u=https://x.org"), "https://example.com/?u=https://x.org")

    def test_status_redirect_with_fragment_finds_the_cached_page(self):
        with patch.object(web, "bypass_paywall", return_value=ARTICLE) as fetch:
            body = self.client.get("/status", query_string={"url": URL + "#part-2"}).get_data(as_text=True)
            redirect = json.loads(body.rsplit("data: ", 1)[1].strip())["redirect"]
            self.assertEqual(redirect, "/" + URL + "#part-2")
            self.client.get("/" + URL)
        fetch.assert_called_once()

    def test_expired_page_is_fetched_again(self):
        web.page_cache[URL] = {"html": "stale", "timestamp": 0}
        with patch.object(web, "bypass_paywall", return_value=ARTICLE):
            self.assertEqual(self.client.get("/" + URL).get_data(as_text=True), ARTICLE)

    def test_cache_size_is_limited(self):
        with patch.object(web, "bypass_paywall", return_value=ARTICLE), patch.object(web, "PAGE_CACHE_MAX_ENTRIES", 2):
            for name in ("a", "b", "c"):
                web.fetch_page("https://example.com/" + name, self.strings)
        self.assertEqual(list(web.page_cache), ["https://example.com/b", "https://example.com/c"])

    def test_archive_org_snapshot_uses_the_original_url(self):
        lookup = Mock(status_code=200)
        lookup.json.return_value = {"archived_snapshots": {"closest": {
            "available": True, "url": "http://web.archive.org/web/20240101000000/" + URL,
        }}}
        snapshot_url = "https://web.archive.org/web/20240101000000id_/" + URL
        for status, expected in ((200, (ARTICLE, URL)), (404, (None, None))):
            page = Mock(status_code=status, text=ARTICLE, url=snapshot_url, headers={"Content-Type": "text/html; charset=utf-8"})
            with self.subTest(status), patch.object(web, "fetch_url", side_effect=[lookup, page]) as get:
                self.assertEqual(web.fetch_via_archive_org(URL), expected)
                self.assertEqual(get.call_args.args[0], snapshot_url)

    def test_archive_org_failure_is_not_a_missing_snapshot(self):
        failures = {
            "rate limit": Mock(status_code=429),
            "server error": Mock(status_code=503),
            "refused": web.requests.exceptions.ConnectionError("refused"),
        }
        for name, failure in failures.items():
            with self.subTest(name), patch.object(web, "fetch_url", side_effect=[failure]), self.assertLogs(web.app.logger, "WARNING"):
                with self.assertRaises(web.ArchiveUnavailableError):
                    web.fetch_via_archive_org(URL)

    def test_archive_org_without_a_snapshot(self):
        lookup = Mock(status_code=200)
        lookup.json.return_value = {"archived_snapshots": {}}
        with patch.object(web, "fetch_url", return_value=lookup):
            self.assertEqual(web.fetch_via_archive_org(URL), (None, None))

    def test_declared_charset_is_used(self):
        text = "Caf\u00e9 \u201cd\u00e9j\u00e0 vu\u201d \u20ac5"
        for content_type, markup in (("text/html; charset=windows-1252", ""), ("text/html", "<meta charset=windows-1252>")):
            response = web.requests.Response()
            response.headers["Content-Type"] = content_type
            response.encoding = web.requests.utils.get_encoding_from_headers(response.headers)
            response._content = (markup + text).encode("windows-1252")
            with self.subTest(content_type):
                self.assertEqual(web.response_text(response), markup + text)

    def test_worker_survives_a_client_that_left(self):
        with patch.object(web, "bypass_paywall", return_value=ARTICLE):
            web.fetch_worker("removed-job", URL, self.strings)
        self.assertEqual(web.jobs, {})

    def test_status_stream_sends_keepalives(self):
        def slow(*args):
            web.time.sleep(0.5)
            return ARTICLE
        with patch.object(web, "bypass_paywall", side_effect=slow), patch.object(web, "STREAM_KEEPALIVE", 0.1):
            body = self.client.get("/status", query_string={"url": URL}).get_data(as_text=True)
        self.assertIn(": keepalive", body)
        self.assertIn('"done"', body)

    def test_cache_removes_only_expired_entries(self):
        web.page_cache.update({"old": {"timestamp": 0}, "fresh": {"timestamp": 999}})
        with patch.object(web.time, "time", return_value=1000):
            web.clean_page_cache()
        self.assertNotIn("old", web.page_cache)
        self.assertIn("fresh", web.page_cache)


if __name__ == "__main__":
    unittest.main()
