"""Tests that 13ft can't be used to read private networks. Only local servers are contacted."""
import ipaddress
import os
import socket
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import portable as web

ARTICLE = b"<html><head><title>Article</title></head><body><p>Useful article content.</p></body></html>"
LOOPBACK = [ipaddress.ip_network("127.0.0.1/32")]
real_getaddrinfo = socket.getaddrinfo


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.hits.append((self.path, self.headers["Host"]))
        target = self.server.redirects.get(self.path)
        self.send_response(302 if target else 200)
        if target:
            self.send_header("Location", target)
        body = b"" if target else ARTICLE
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class PrivateAddressTests(unittest.TestCase):
    def setUp(self):
        environ = {key: value for key, value in os.environ.items() if not key.lower().endswith("_proxy")}
        env = patch.dict(os.environ, {**environ, "LOCALE": "en", "NO_PROXY": "*"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        web.page_cache.clear()
        web.load_strings_for_locale.cache_clear()
        self.addCleanup(web.load_strings_for_locale.cache_clear)
        self.strings = web.load_strings()
        self.blocked = self.strings["blocked_address_error"]
        self.client = web.app.test_client()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.hits, self.server.redirects = [], {}
        self.port = self.server.server_port
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def allow_loopback(self):
        allowed = patch.dict(web.app.config, {"ALLOWED_PRIVATE_NETWORKS": LOOPBACK})
        allowed.start()
        self.addCleanup(allowed.stop)

    def fake_dns(self, **answers):
        """Each name maps to a list of answers, one per lookup. The last one repeats."""
        lookups = []

        def getaddrinfo(host, port, *args, **kwargs):
            name = str(host).removesuffix(".test")
            if name not in answers:
                return real_getaddrinfo(host, port, *args, **kwargs)
            lookups.append(host)
            addresses = answers[name].pop(0) if len(answers[name]) > 1 else answers[name][0]
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port)) for address in addresses]

        dns = patch.object(socket, "getaddrinfo", getaddrinfo)
        dns.start()
        self.addCleanup(dns.stop)
        return lookups

    def test_which_addresses_are_public(self):
        refused = [
            "0.0.0.0", "10.0.0.1", "100.64.0.1", "100.100.100.200", "127.0.0.1", "169.254.169.254", "172.16.0.1",
            "192.0.0.192", "192.168.1.1", "198.18.0.1", "224.0.0.1", "240.0.0.1", "255.255.255.255", "168.63.129.16",
            "::", "::1", "fe80::1", "fe80::1%1", "fc00::1", "fd00:ec2::254", "fec0::1", "ff0e::1", "2001:db8::1",
            # IPv4 addresses inside IPv6 ones: mapped, compatible, NAT64 and 6to4.
            "::ffff:127.0.0.1", "::ffff:a9fe:a9fe", "::127.0.0.1", "64:ff9b::a9fe:a9fe", "64:ff9b:1::a00:1",
            "2002:7f00:1::1",
        ]
        public = ["93.184.216.34", "1.1.1.1", "2606:4700:4700::1111", "::ffff:1.1.1.1", "64:ff9b::101:101"]
        for address in refused:
            with self.subTest(address):
                self.assertFalse(web.is_allowed_address(address))
        for address in public:
            with self.subTest(address):
                self.assertTrue(web.is_allowed_address(address))

    def test_every_route_refuses_a_private_address(self):
        link = f"http://127.0.0.1:{self.port}/secret"
        with self.assertLogs(web.app.logger, "WARNING"):
            posted = self.client.post("/article", data={"link": link})
            opened = self.client.get("/" + link)
            streamed = self.client.get("/status", query_string={"url": link}).get_data(as_text=True)
        self.assertEqual((posted.status_code, posted.get_data(as_text=True)), (400, self.blocked))
        self.assertEqual((opened.status_code, opened.get_data(as_text=True)), (400, self.blocked))
        self.assertIn("event: error_msg", streamed)
        self.assertIn("private or reserved network", streamed)
        self.assertEqual(self.server.hits, [])
        self.assertEqual(web.page_cache, {})

    def test_other_spellings_of_loopback_are_refused(self):
        self.fake_dns(internal=[["127.0.0.1"]])
        for host in ("localhost", "internal.test", "2130706433", "127.1", "0", "[::1]", "[::ffff:127.0.0.1]"):
            with self.subTest(host), self.assertRaises(web.BlockedAddressError):
                web.fetch_url(f"http://{host}:{self.port}/secret", timeout=5)
        self.assertEqual(self.server.hits, [])

    def test_redirect_to_a_private_address_is_refused(self):
        self.allow_loopback()
        for number, target in enumerate(("http://169.254.169.254/latest/meta-data/", f"http://[::1]:{self.port}/", "//10.0.0.1/")):
            with self.subTest(target):
                self.server.redirects.update({f"/{number}": f"/{number}/next", f"/{number}/next": target})
                with self.assertRaises(web.BlockedAddressError):
                    web.fetch_url(f"http://127.0.0.1:{self.port}/{number}", timeout=5)
                self.assertEqual(self.server.hits[-1][0], f"/{number}/next")

    def test_redirect_to_another_scheme_is_refused(self):
        self.allow_loopback()
        self.server.redirects["/"] = "file:///etc/passwd"
        with self.assertRaises(web.requests.exceptions.InvalidSchema):
            web.fetch_url(f"http://127.0.0.1:{self.port}/", timeout=5)

    def test_redirects_are_followed_up_to_the_limit(self):
        self.allow_loopback()
        self.server.redirects.update({f"/{n}": f"/{n + 1}" for n in range(web.MAX_REDIRECTS)})
        response = web.fetch_url(f"http://127.0.0.1:{self.port}/0", timeout=5)
        self.assertEqual(response.content, ARTICLE)
        self.assertEqual(response.url, f"http://127.0.0.1:{self.port}/{web.MAX_REDIRECTS}")

        self.server.redirects["/start"] = "/0"
        with self.assertRaises(web.requests.exceptions.TooManyRedirects):
            web.fetch_url(f"http://127.0.0.1:{self.port}/start", timeout=5)

    def test_name_is_looked_up_once_so_the_answer_cannot_change(self):
        self.allow_loopback()
        lookups = self.fake_dns(rebind=[["127.0.0.1"], ["169.254.169.254"]])
        response = web.fetch_url(f"http://rebind.test:{self.port}/", timeout=5)
        self.assertEqual(response.content, ARTICLE)
        self.assertEqual(lookups, ["rebind.test"])
        self.assertEqual(self.server.hits, [("/", f"rebind.test:{self.port}")])

    def test_answer_that_changes_between_redirects_is_refused(self):
        self.allow_loopback()
        self.fake_dns(rebind=[["127.0.0.1"], ["169.254.169.254"]])
        self.server.redirects["/"] = f"http://rebind.test:{self.port}/again"
        with self.assertRaises(web.BlockedAddressError):
            web.fetch_url(f"http://rebind.test:{self.port}/", timeout=5)
        self.assertEqual([path for path, _ in self.server.hits], ["/"])

    def test_private_addresses_are_left_out_of_a_mixed_answer(self):
        self.allow_loopback()
        self.fake_dns(mixed=[["10.0.0.1", "127.0.0.1"]])
        tried = []
        connect = web.HTTPConnection._new_conn

        def record(connection):
            tried.append(connection._dns_host)
            return connect(connection)

        with patch.object(web.HTTPConnection, "_new_conn", record):
            web.fetch_url(f"http://mixed.test:{self.port}/", timeout=5)
        self.assertEqual(tried, ["127.0.0.1"])

    def test_unknown_host_is_a_connection_error(self):
        with patch.object(socket, "getaddrinfo", side_effect=socket.gaierror("unknown")):
            response = self.client.post("/article", data={"link": "https://nowhere.test/"})
        self.assertEqual(response.get_data(as_text=True), self.strings["connection_error"])

    def test_proxy_is_not_asked_for_a_private_address(self):
        self.fake_dns(news=[["93.184.216.34"]], internal=[["10.0.0.1"]])
        proxy = {"NO_PROXY": "", "http_proxy": f"http://127.0.0.1:{self.port}"}
        with patch.dict(os.environ, proxy):
            self.assertEqual(web.fetch_url("http://news.test/", timeout=5).content, ARTICLE)
            with self.assertRaises(web.BlockedAddressError):
                web.fetch_url("http://internal.test/", timeout=5)
        self.assertEqual(self.server.hits, [("http://news.test/", "news.test")])

    def test_archive_and_freedium_requests_are_checked(self):
        for fetch in (web.fetch_via_freedium, web.fetch_via_archive_ph):
            with self.subTest(fetch.__name__), patch.object(web, "resolve_allowed", side_effect=web.BlockedAddressError) as check:
                self.assertEqual(fetch("https://example.com/article"), (None, None))
                check.assert_called()
        with patch.object(web, "resolve_allowed", side_effect=web.BlockedAddressError), self.assertLogs(web.app.logger, "WARNING"):
            with self.assertRaises(web.ArchiveUnavailableError) as error:
                web.fetch_via_archive_org("https://example.com/article")
        self.assertIsInstance(error.exception.__cause__, web.BlockedAddressError)

    def test_operator_can_allow_a_network(self):
        link = f"http://127.0.0.1:{self.port}/article"
        with patch.dict(web.app.config, {"ALLOWED_PRIVATE_NETWORKS": web.parse_networks("10.0.0.0/8, 127.0.0.1")}):
            response = self.client.post("/article", data={"link": link})
            self.assertFalse(web.is_allowed_address("169.254.169.254"))
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Useful article content", response.data)

    def test_allowed_networks_setting(self):
        self.assertEqual(web.parse_networks(""), [])
        self.assertEqual([str(n) for n in web.parse_networks("192.168.1.7/24, fd00::/8,")], ["192.168.1.0/24", "fd00::/8"])
        with self.assertRaises(ValueError):
            web.parse_networks("home")


if __name__ == "__main__":
    unittest.main()
