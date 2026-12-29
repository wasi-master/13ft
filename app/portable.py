import ipaddress
import json
import os
import flask
import re
import requests
import socket
import uuid
import threading
import time
from functools import lru_cache
from html import escape
from urllib.parse import urljoin, urlparse, quote, unquote
from flask import request, Response
from werkzeug.urls import uri_to_iri
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from requests.utils import select_proxy
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import ConnectTimeoutError, NewConnectionError


def parse_networks(value):
    """Networks from a comma-separated list, such as "192.168.1.0/24, 10.0.0.5"."""
    return [ipaddress.ip_network(part.strip(), strict=False) for part in value.split(",") if part.strip()]


app = flask.Flask(__name__)
app.config["ARTICLE_FETCH_ENDPOINT"] = os.environ.get("THIRTEENFT_FETCH_ENDPOINT", "").strip()
# Private networks the operator wants to read pages from. None by default.
app.config["ALLOWED_PRIVATE_NETWORKS"] = parse_networks(os.environ.get("THIRTEENFT_ALLOWED_PRIVATE_NETWORKS", ""))
MAX_REDIRECTS = 10
MAX_FETCH_RESPONSE_BYTES = 8 * 1024 * 1024

_DEFAULT_STRINGS = {
    "heading": "Enter Website Link",
    "label": "Link of the website you want to remove paywall for:",
    "submit": "Submit",
    "toggle_dark_mode": "Toggle Dark Mode",
    "status_heading": "Fetching Article",
    "error_title": "Something went wrong",
    "retry_button": "Try Another URL",
    "elapsed_template": "{seconds}s elapsed",
    "connection_lost_error": "Connection to server lost. The page may be taking too long to load.",
    "step_connect": "Connecting to website...",
    "step_fetch": "Downloading page content...",
    "step_detect": "Checking for anti-bot challenges...",
    "step_fallback_freedium": "Trying Freedium (Medium bypass)...",
    "step_fallback_org": "Trying archive.org snapshot...",
    "step_fallback_ph": "Trying archive.today / archive.ph snapshot...",
    "step_process": "Processing article...",
    "step_cleanup": "Cleaning up & preparing view...",
    "step_done": "Done!",
    "invalid_url": "Invalid URL",
    "blocked_address_error": "This address is on a private or reserved network, so it can't be opened from here.",
    "medium_challenge_error": (
        "Medium served an anti-bot challenge and Freedium / archive.org / "
        "archive.today all came back empty. The article may be too new to "
        "have been archived yet."
    ),
    "challenge_error": (
        "The site served an anti-bot challenge (Cloudflare or similar) "
        "and no usable snapshot was found on archive.org or archive.today. "
        "This site is actively blocking automated requests."
    ),
    "timeout_error": "The website took too long to respond (30s timeout). Try again later.",
    "connection_error": "Could not connect to the website. Check the URL and try again.",
    "request_error": "Failed to fetch the page.",
    "unexpected_error": "Unexpected error while fetching the page.",
}


def get_locale():
    locale = os.environ.get("LOCALE", "en")
    if not re.match(r"^[a-zA-Z0-9_-]+$", locale):
        locale = "en"
    return locale


@lru_cache(maxsize=None)
def load_strings_for_locale(locale):
    strings = dict(_DEFAULT_STRINGS)
    locale_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "locales")
    locale_file = os.path.join(locale_dir, f"{locale}.json")

    if locale != "en":
        try:
            with open(locale_file, "r", encoding="utf-8") as file:
                strings.update(json.load(file))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            strings = dict(_DEFAULT_STRINGS)
            locale = "en"

    strings["lang"] = locale
    return strings


def load_strings():
    return dict(load_strings_for_locale(get_locale()))


googlebot_headers = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 6.0.1; Nexus 5X Build/MMB29P) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.6533.119 Mobile Safari/537.36 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
}

jobs = {}
jobs_lock = threading.Lock()

page_cache = {}
page_cache_lock = threading.Lock()
PAGE_CACHE_TTL = 300


class UserFacingError(Exception):
    def __init__(self, user_message):
        super().__init__(user_message)
        self.user_message = user_message

html = """
<!DOCTYPE html>
<html lang="{{ lang }}">

<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta http-equiv="X-UA-Compatible" content="IE=edge">
    <title>13ft Ladder</title>
    <link rel="icon" href="/favicon.ico" type="image/png">
    <link href="https://fonts.googleapis.com/css2?family=Open+Sans:wght@400;600&display=swap" rel="stylesheet" async>
    <style>
        * { box-sizing: border-box; }
        body {
            font-family: 'Open Sans', sans-serif;
            background-color: #FFF;
            margin: 0;
            padding: 0;
            display: flex;
            justify-content: center;
            align-items: center;
            height: 90vh;
            transition: background-color 0.3s, color 0.3s;
        }

        h1 {
            font-size: 1.5rem;
            margin-bottom: 20px;
            text-align: center;
            color: #333;
        }

        label {
            display: block;
            margin-bottom: 10px;
            font-weight: bold;
        }

        input[type=text] {
            padding: 10px;
            margin-bottom: 10px;
            border: 1px solid #ccc;
            border-radius: 5px;
            width: 100%;
            font-size: 1rem;
        }

        input[type="submit"] {
            padding: 16px;
            background-color: #a327f0;
            color: #fff;
            border: none;
            border-radius: 5px;
            width: 100%;
            text-transform: uppercase;
            font-size: 1rem;
            font-weight: 600;
            cursor: pointer;
            transition: background-color 0.3s ease;
        }

        input[type="submit"]:hover {
            background-color: #821fc0;
        }

        .dark-mode-toggle {
            position: absolute;
            top: 10px;
            right: 10px;
        }

        .dark-mode-toggle input {
            position: absolute;
            width: 1px;
            height: 1px;
            padding: 0;
            margin: -1px;
            overflow: hidden;
            clip: rect(0, 0, 0, 0);
            white-space: nowrap;
            border: 0;
        }

        .dark-mode-toggle label {
            cursor: pointer;
            width: 54px;
            height: 28px;
            background: #cbd5e1;
            display: block;
            border-radius: 100px;
            position: relative;
            transition: background-color 0.3s, border-color 0.3s;
            border: 1px solid #b8c2cc;
        }

        .dark-mode-toggle label:hover {
            background: #b8c2cc;
            border-color: #a1b0be;
        }

        .dark-mode-toggle input:focus-visible + label {
            outline: 2px solid #a327f0;
            outline-offset: 3px;
        }

        body.dark-mode .dark-mode-toggle input:focus-visible + label {
            outline-color: #7359f8;
        }

        .dark-mode-toggle .thumb {
            position: absolute;
            top: 2px;
            left: 2px;
            width: 22px;
            height: 22px;
            background: #fff;
            border-radius: 50%;
            transition: transform 0.3s cubic-bezier(0.4, 0, 0.2, 1), background-color 0.3s, box-shadow 0.3s;
            display: flex;
            align-items: center;
            justify-content: center;
            box-shadow: 0 1px 3px rgba(0, 0, 0, 0.15);
        }

        .dark-mode-toggle input:checked+label {
            background: #312e81;
            border-color: #4338ca;
        }

        .dark-mode-toggle input:checked+label:hover {
            background: #2e2a78;
            border-color: #3b379d;
        }

        .dark-mode-toggle input:checked+label .thumb {
            transform: translateX(26px);
            background: #1e1b4b;
            box-shadow: 0 1px 3px rgba(0, 0, 0, 0.4), 0 0 8px rgba(99, 102, 241, 0.4);
        }

        .dark-mode-toggle .icon {
            position: absolute;
            width: 14px;
            height: 14px;
            transition: transform 0.3s cubic-bezier(0.4, 0, 0.2, 1), opacity 0.3s ease;
        }

        .dark-mode-toggle .icon.sun {
            color: #ea580c;
            opacity: 1;
            transform: scale(1) rotate(0deg);
        }

        .dark-mode-toggle .icon.moon {
            color: #4f46e5;
            opacity: 0;
            transform: scale(0) rotate(-90deg);
        }

        .dark-mode-toggle input:checked+label .icon.sun {
            opacity: 0;
            transform: scale(0) rotate(90deg);
        }

        .dark-mode-toggle input:checked+label .icon.moon {
            color: #c7d2fe;
            opacity: 1;
            transform: scale(1) rotate(0deg);
        }

        @media only screen and (max-width: 600px) {
            form, .status-container { padding: 10px; }
            h1 { font-size: 1.2rem; }
        }

        body.dark-mode { background-color: #191a21; color: #FFF; }
        body.dark-mode h1 { color: #FFF; }
        body.dark-mode input[type=text] { background-color: #555; border: 1px solid #777; color: #FFF; }
        body.dark-mode input[type="submit"] { background-color: #7359f8; }
        body.dark-mode input[type="submit"]:hover { background-color: #5c47c6; }
        body.dark-mode .status-container { background: #23243a; }
        body.dark-mode .step { color: #aaa; }
        body.dark-mode .step.active { color: #fff; }
        body.dark-mode .step.done { color: #7359f8; }
        body.dark-mode .error-box { background: #3a1c1c; border-color: #ff6b6b; color: #ffaaaa; }

        /* Status page styles */
        .status-container {
            max-width: 480px;
            width: 100%;
            padding: 30px;
            text-align: center;
        }

        .status-container h1 { margin-bottom: 30px; }

        .url-display {
            font-size: 0.85rem;
            color: #888;
            margin-bottom: 24px;
            word-break: break-all;
        }

        .progress-bar-track {
            width: 100%;
            height: 6px;
            background: #e0e0e0;
            border-radius: 3px;
            overflow: hidden;
            margin-bottom: 28px;
        }

        body.dark-mode .progress-bar-track { background: #444; }

        .progress-bar-fill {
            height: 100%;
            width: 0%;
            background: linear-gradient(90deg, #a327f0, #7359f8);
            border-radius: 3px;
            transition: width 0.5s ease;
        }

        .steps { text-align: left; margin-bottom: 24px; }

        .step {
            display: flex;
            align-items: center;
            gap: 12px;
            padding: 8px 0;
            color: #bbb;
            font-size: 0.95rem;
            transition: color 0.3s;
        }

        .step.active { color: #333; font-weight: 600; }
        .step.done { color: #a327f0; }

        .step-icon {
            width: 24px;
            height: 24px;
            flex-shrink: 0;
            display: flex;
            align-items: center;
            justify-content: center;
        }

        .spinner {
            width: 18px;
            height: 18px;
            border: 2px solid #e0e0e0;
            border-top-color: #a327f0;
            border-radius: 50%;
            animation: spin 0.8s linear infinite;
        }

        body.dark-mode .spinner { border-color: #444; border-top-color: #7359f8; }

        @keyframes spin { to { transform: rotate(360deg); } }

        .checkmark { color: #a327f0; font-weight: bold; font-size: 1.1rem; }

        .elapsed {
            font-size: 0.85rem;
            color: #999;
            margin-top: 4px;
        }

        .error-box {
            background: #fff0f0;
            border: 1px solid #ffcccc;
            border-radius: 8px;
            padding: 16px;
            margin-top: 16px;
            color: #cc3333;
            font-size: 0.9rem;
            text-align: left;
        }

        .error-box strong { display: block; margin-bottom: 6px; }

        .retry-btn {
            display: inline-block;
            margin-top: 16px;
            padding: 10px 24px;
            background: #a327f0;
            color: #fff;
            border: none;
            border-radius: 5px;
            font-size: 0.95rem;
            font-weight: 600;
            cursor: pointer;
            text-decoration: none;
        }

        .retry-btn:hover { background: #821fc0; }
    </style>
</head>

<body>
    <div class="dark-mode-toggle">
        <input type="checkbox" id="dark-mode-toggle">
        <label for="dark-mode-toggle" title="{{ toggle_dark_mode }}">
            <span class="thumb">
                <svg class="icon sun" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
                    <circle cx="12" cy="12" r="5"></circle>
                    <line x1="12" y1="1" x2="12" y2="3"></line>
                    <line x1="12" y1="21" x2="12" y2="23"></line>
                    <line x1="4.22" y1="4.22" x2="5.64" y2="5.64"></line>
                    <line x1="18.36" y1="18.36" x2="19.78" y2="19.78"></line>
                    <line x1="1" y1="12" x2="3" y2="12"></line>
                    <line x1="21" y1="12" x2="23" y2="12"></line>
                    <line x1="4.22" y1="19.78" x2="5.64" y2="18.36"></line>
                    <line x1="18.36" y1="5.64" x2="19.78" y2="4.22"></line>
                </svg>
                <svg class="icon moon" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"></path>
                </svg>
            </span>
        </label>
    </div>

    <div id="form-view">
        <form id="url-form">
            <h1>{{ heading }}</h1>
            <label for="link">{{ label }}</label>
            <input type="text" id="link" name="link" required autofocus>
            <input type="submit" value="{{ submit }}">
        </form>
    </div>

    <div id="status-view" style="display:none;">
        <div class="status-container">
            <h1>{{ status_heading }}</h1>
            <div class="url-display" id="status-url"></div>
            <div class="progress-bar-track">
                <div class="progress-bar-fill" id="progress-fill"></div>
            </div>
            <div class="steps" id="steps-list"></div>
            <div class="elapsed" id="elapsed-time"></div>
            <div id="error-area"></div>
        </div>
    </div>

    <script>
        const toggleSwitch = document.getElementById('dark-mode-toggle');
        const currentTheme = localStorage.getItem('theme') || (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");

        if (currentTheme === "dark") {
            document.body.classList.add("dark-mode");
            toggleSwitch.checked = true;
        }

        toggleSwitch.addEventListener('change', function () {
            if (this.checked) {
                document.body.classList.add("dark-mode");
                localStorage.setItem('theme', 'dark');
            } else {
                document.body.classList.remove("dark-mode");
                localStorage.setItem('theme', 'light');
            }
        });

        const UI_STRINGS = {{ ui_strings | tojson }};
        const STEPS = {{ steps | tojson }};

        function renderSteps(activeIdx) {
            const container = document.getElementById('steps-list');
            container.innerHTML = '';
            STEPS.forEach((step, i) => {
                const div = document.createElement('div');
                div.className = 'step' + (i < activeIdx ? ' done' : i === activeIdx ? ' active' : '');
                const icon = document.createElement('div');
                icon.className = 'step-icon';
                if (i < activeIdx) {
                    icon.innerHTML = '<span class="checkmark">&#10003;</span>';
                } else if (i === activeIdx) {
                    icon.innerHTML = '<div class="spinner"></div>';
                } else {
                    icon.innerHTML = '<span style="color:#ddd;">&#9675;</span>';
                }
                const text = document.createElement('span');
                text.textContent = step.label;
                div.appendChild(icon);
                div.appendChild(text);
                container.appendChild(div);
            });
        }

        function showStatus(url) {
            document.getElementById('form-view').style.display = 'none';
            document.getElementById('status-view').style.display = 'flex';
            document.getElementById('status-url').textContent = url;
            document.getElementById('error-area').innerHTML = '';
            renderSteps(0);
            document.getElementById('progress-fill').style.width = '0%';
        }

        function showError(message) {
            const area = document.getElementById('error-area');
            area.innerHTML = '';
            const box = document.createElement('div');
            box.className = 'error-box';
            const strong = document.createElement('strong');
            strong.textContent = UI_STRINGS.error_title;
            box.appendChild(strong);
            box.appendChild(document.createTextNode(message));
            area.appendChild(box);
            const retry = document.createElement('a');
            retry.href = '/';
            retry.className = 'retry-btn';
            retry.textContent = UI_STRINGS.retry_button;
            area.appendChild(retry);
        }

        document.getElementById('url-form').addEventListener('submit', function(e) {
            e.preventDefault();
            const link = document.getElementById('link').value.trim();
            if (!link) return;
            showStatus(link);

            const startTime = Date.now();
            const elapsedEl = document.getElementById('elapsed-time');
            const progressEl = document.getElementById('progress-fill');

            const timer = setInterval(() => {
                const sec = ((Date.now() - startTime) / 1000).toFixed(0);
                elapsedEl.textContent = UI_STRINGS.elapsed_template.replace('{seconds}', sec);
            }, 500);

            const evtSource = new EventSource('/status?url=' + encodeURIComponent(link));

            evtSource.addEventListener('step', function(e) {
                const data = JSON.parse(e.data);
                const idx = STEPS.findIndex(s => s.id === data.step);
                if (idx >= 0) {
                    renderSteps(idx);
                    const pct = Math.min(((idx + 1) / STEPS.length) * 100, 95);
                    progressEl.style.width = pct + '%';
                }
                if (data.redirect) {
                    evtSource.close();
                    clearInterval(timer);
                    renderSteps(STEPS.length);
                    progressEl.style.width = '100%';
                    setTimeout(() => {
                        window.location.href = data.redirect;
                    }, 400);
                }
            });

            evtSource.addEventListener('error_msg', function(e) {
                evtSource.close();
                clearInterval(timer);
                const data = JSON.parse(e.data);
                showError(data.message);
            });

            evtSource.onerror = function() {
                evtSource.close();
                clearInterval(timer);
                showError(UI_STRINGS.connection_lost_error);
            };
        });

        window.addEventListener('pageshow', function(event) {
            if (event.persisted) {
                document.getElementById('form-view').style.display = '';
                document.getElementById('status-view').style.display = 'none';
                document.getElementById('link').value = '';
            }
        });
    </script>
</body>

</html>
"""


def build_steps(strings):
    return [
        {"id": "connect", "label": strings["step_connect"]},
        {"id": "fetch", "label": strings["step_fetch"]},
        {"id": "detect", "label": strings["step_detect"]},
        {"id": "fallback_freedium", "label": strings["step_fallback_freedium"]},
        {"id": "fallback_org", "label": strings["step_fallback_org"]},
        {"id": "fallback_ph", "label": strings["step_fallback_ph"]},
        {"id": "process", "label": strings["step_process"]},
        {"id": "cleanup", "label": strings["step_cleanup"]},
        {"id": "done", "label": strings["step_done"]},
    ]


def render_main_page():
    strings = load_strings()
    ui_strings = {
        "error_title": strings["error_title"],
        "retry_button": strings["retry_button"],
        "elapsed_template": strings["elapsed_template"],
        "connection_lost_error": strings["connection_lost_error"],
    }
    return flask.render_template_string(
        html,
        steps=build_steps(strings),
        ui_strings=ui_strings,
        **strings,
    )


def process_html_document(html_content, original_url):
    """
    Parses HTML, injects the <base> tag to fix relative links, and applies
    site-specific modifications (like stripping paywall JS) where needed.
    """
    soup = BeautifulSoup(html_content, "html.parser")
    parsed_url = urlparse(original_url)
    base_url = f"{parsed_url.scheme}://{parsed_url.netloc}/"

    # Handle paths that are not root, e.g., "https://x.com/some/path/w.html"
    if parsed_url.path and not parsed_url.path.endswith("/"):
        base_url = urljoin(base_url, parsed_url.path.rsplit("/", 1)[0] + "/")

    base_tag = soup.find("base")
    if base_tag:
        # Always overwrite — sites may have <base href="/"> which would resolve
        # root-relative asset paths to the 13ft server instead of the original domain.
        base_tag["href"] = base_url
    else:
        new_base_tag = soup.new_tag("base", href=base_url)
        if soup.head:
            soup.head.insert(0, new_base_tag)
        else:
            head_tag = soup.new_tag("head")
            head_tag.insert(0, new_base_tag)
            soup.insert(0, head_tag)

    domain = parsed_url.netloc.lower()

    # --- GENERAL FIXES ---

    # Strip anti-hotlinking, anti-embedding, and frame-busting scripts.
    for script in soup.find_all("script", src=False):
        content = script.get_text()
        
        # Target the specific hostname check
        if "location.hostname" in content and ("location.href" in content or "location.replace" in content):
            script.decompose()
            
        # Optional: Catch common frame-busting scripts if you are viewing this via an iframe
        elif "top.location" in content or "window.top" in content:
            script.decompose()

    # --- SITE SPECIFIC FIXES ---

    # The Seattle Times
    if "seattletimes.com" in domain:
        # Seattle Times uses specific JS bundles to trigger the paywall modal and ads.
        # Removing these scripts prevents the paywall from locking the screen.
        for script in soup.find_all("script", src=True):
            if "st-user-messaging" in script["src"] or "st-advertising" in script["src"]:
                script.decompose()

        # Ensure the body isn't locked from scrolling by JS-injected inline styles
        if soup.body:
            current_style = soup.body.get("style", "")
            soup.body["style"] = f"{current_style}; overflow: auto !important; position: static !important;"

    # --- FAVICON OVERRIDE ---
    # Remove any existing favicon links from the source page and inject the
    # 13ft favicon so the browser tab always shows the 13ft logo.
    for link_tag in soup.find_all("link", rel=lambda r: r and any(
            v.lower() in ("icon", "shortcut icon", "apple-touch-icon",
                          "apple-touch-icon-precomposed", "mask-icon")
            for v in (r if isinstance(r, list) else [r])
    )):
        link_tag.decompose()

    favicon_tag = soup.new_tag("link", rel="icon", href="/favicon.ico", type="image/png")
    if soup.head:
        soup.head.append(favicon_tag)

    return str(soup)



CHALLENGE_SIGNATURES = [
    "just a moment",
    "checking your browser",
    # Cloudflare block and error pages. The bare word "cloudflare" is also in
    # ordinary pages that load scripts from cdnjs.cloudflare.com.
    "cf-error-details",
    "cf-challenge",
    # Set by the Cloudflare challenge script, whatever the page language.
    "_cf_chl_opt",
    "ddos protection",
    "attention required",
    "enable javascript and cookies to continue",
    "please verify you are a human",
    # Imperva / Incapsula block pages (e.g. bizjournals.com). These are also
    # captured by archive.org, so an archived snapshot can silently be a block
    # page rather than the article — detect it and fall through to an error.
    "_incapsula_resource",
    "incapsula incident",
    "request unsuccessful",
    # DataDome block pages (e.g. nytimes.com, ft.com, wsj.com).
    "datadome",
    "enable js and disable any ad blocker",
]


def is_challenge_page(html_text):
    if not html_text:
        return False
    lower = html_text[:8000].lower()
    hits = sum(1 for sig in CHALLENGE_SIGNATURES if sig in lower)
    if hits >= 1 and len(html_text) < 20000:
        return True
    return hits >= 2


class BlockedAddressError(Exception):
    """The host has no address that 13ft is allowed to connect to."""


# Only this block of IPv6 is handed out for the public internet.
IPV6_GLOBAL_UNICAST = ipaddress.ip_network("2000::/3")
# Translates to the IPv4 address in its last 32 bits on networks with NAT64.
NAT64_PREFIX = ipaddress.ip_network("64:ff9b::/96")
# A public address, but Azure answers it with a virtual machine's own metadata.
AZURE_WIRE_SERVER = ipaddress.ip_address("168.63.129.16")


def is_allowed_address(value):
    """True for a public address, or one in a network the operator has allowed."""
    address = ipaddress.ip_address(value)
    if address.version == 6:
        embedded = address.ipv4_mapped or address.sixtofour
        if address in NAT64_PREFIX:
            embedded = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
        address = embedded or address
    if any(address in network for network in app.config["ALLOWED_PRIVATE_NETWORKS"]):
        return True
    if address.version == 6 and address not in IPV6_GLOBAL_UNICAST:
        return False
    return address.is_global and not address.is_multicast and address != AZURE_WIRE_SERVER


def resolve_allowed(host, port):
    """Resolve a host once and return only the addresses that may be connected to."""
    try:
        found = socket.getaddrinfo(host.strip("[]"), port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as error:
        raise requests.exceptions.ConnectionError(f"Could not resolve {host}") from error
    addresses = list(dict.fromkeys(entry[4][0] for entry in found))
    allowed = [address for address in addresses if is_allowed_address(address)]
    if not allowed:
        raise BlockedAddressError(f"{host} is at {', '.join(addresses)}")
    return allowed


class CheckedConnection:
    """
    Checks the address at the moment of connecting, and connects to that same
    address. Checking the URL beforehand would leave a second DNS lookup, which
    could give a different answer (DNS rebinding).
    """

    def _new_conn(self):
        host = self._dns_host
        try:
            for address in resolve_allowed(host, self.port):
                # Only the socket uses this. The Host header and the TLS
                # certificate check need the name, which is put back below.
                self._dns_host = address
                try:
                    return super()._new_conn()
                except (ConnectTimeoutError, NewConnectionError) as error:
                    last_error = error
            raise last_error
        finally:
            self._dns_host = host


class CheckedHTTPConnection(CheckedConnection, HTTPConnection):
    pass


class CheckedHTTPSConnection(CheckedConnection, HTTPSConnection):
    pass


class CheckedHTTPPool(HTTPConnectionPool):
    ConnectionCls = CheckedHTTPConnection


class CheckedHTTPSPool(HTTPSConnectionPool):
    ConnectionCls = CheckedHTTPSConnection


class CheckedAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": CheckedHTTPPool, "https": CheckedHTTPSPool}

    def send(self, request, *args, proxies=None, **kwargs):
        # A proxy (HTTP_PROXY, HTTPS_PROXY) does its own lookup and connects for
        # us, so checking the name first is all that can be done here.
        if select_proxy(request.url, proxies):
            resolve_allowed(urlparse(request.url).hostname, None)
        return super().send(request, *args, proxies=proxies, **kwargs)


def fetch_url(url, **kwargs):
    """GET a URL and follow its redirects, refusing any hop on a private network."""
    with requests.Session() as session:
        session.mount("http://", CheckedAdapter())
        session.mount("https://", CheckedAdapter())
        response = session.get(url, allow_redirects=False, **kwargs)
        kwargs.pop("params", None)  # Already part of the first URL.
        redirects = 0
        while response.next:
            redirects += 1
            if redirects > MAX_REDIRECTS:
                raise requests.exceptions.TooManyRedirects(f"More than {MAX_REDIRECTS} redirects")
            response = session.get(response.next.url, allow_redirects=False, **kwargs)
        return response


def set_step(job_id, step):
    if job_id and job_id in jobs:
        jobs[job_id]['step'] = step


REAL_BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

ARCHIVE_PH_MIRRORS = ["archive.ph", "archive.today", "archive.is", "archive.li"]

FREEDIUM_MIRRORS = ["freedium-mirror.cfd", "freedium.cfd"]

# The original Freedium layout wrapped the post in <div id="main-content">, but
# the current mirror renders it inside a <main> element instead. Its error pages
# (e.g. "Article not found") still ship an empty <article> skeleton, so <article>
# on its own is not proof that the post was rendered.
FREEDIUM_CONTENT_MARKERS = ("main-content", "<main")

# SvelteKit streams the failure into the page body instead of using a non-200
# status, so the machine-readable error code is what marks a miss.
FREEDIUM_ERROR_MARKERS = ("ARTICLE_NOT_FOUND",)


def freedium_has_article(html_text):
    """True when a Freedium response actually contains the rendered post."""
    if not html_text or len(html_text) < 2000:
        return False
    if any(marker in html_text for marker in FREEDIUM_ERROR_MARKERS):
        return False
    return any(marker in html_text for marker in FREEDIUM_CONTENT_MARKERS)


def is_medium_url(url):
    try:
        host = (urlparse(url).hostname or "").lower()
        return host == "medium.com" or host.endswith(".medium.com")
    except Exception:
        return False


def fetch_via_freedium(url, job_id=None):
    """Freedium is a Medium-specific paywall bypass service."""
    set_step(job_id, 'fallback_freedium')
    clean_url = url.split('?')[0]
    for mirror in FREEDIUM_MIRRORS:
        try:
            freedium_url = f"https://{mirror}/{clean_url}"
            resp = fetch_url(
                freedium_url,
                headers=REAL_BROWSER_HEADERS,
                timeout=30,
            )
            if resp.status_code != 200:
                continue
            resp.encoding = resp.apparent_encoding
            text = resp.text
            if is_challenge_page(text):
                continue
            if not freedium_has_article(text):
                continue
            return text, resp.url
        except Exception:
            continue
    return None, None


def fetch_via_archive_org(url, job_id=None):
    set_step(job_id, 'fallback_org')
    wayback_api = "https://archive.org/wayback/available"
    try:
        meta = fetch_url(wayback_api, params={"url": url}, timeout=15).json()
        snapshot = meta.get("archived_snapshots", {}).get("closest", {})
        if not snapshot.get("available"):
            return None, None
        archived_url = snapshot["url"]
        if archived_url.startswith("http://"):
            archived_url = "https://" + archived_url[len("http://"):]
        if "/web/" in archived_url and "id_/" not in archived_url:
            archived_url = archived_url.replace(
                archived_url.split("/web/")[1].split("/")[0],
                archived_url.split("/web/")[1].split("/")[0] + "id_",
                1,
            )
        resp = fetch_url(archived_url, headers=googlebot_headers, timeout=30)
        resp.encoding = resp.apparent_encoding
        return resp.text, resp.url
    except Exception:
        return None, None


def fetch_via_archive_ph(url, job_id=None):
    """Try archive.today / archive.ph / archive.is — all mirrors of the same service."""
    set_step(job_id, 'fallback_ph')
    for mirror in ARCHIVE_PH_MIRRORS:
        try:
            newest_url = f"https://{mirror}/newest/{quote(url, safe=':/')}"
            resp = fetch_url(
                newest_url,
                headers=REAL_BROWSER_HEADERS,
                timeout=20,
            )
            if resp.status_code != 200:
                continue

            final = resp.url
            if not re.search(r"https?://archive\.(ph|today|is|li)/[A-Za-z0-9]{4,}", final):
                continue
            if re.search(r"archive\.(ph|today|is|li)/newest/", final):
                continue

            text = resp.text
            if is_challenge_page(text):
                continue

            lower_head = text[:5000].lower()
            if "no results" in lower_head or "0 captures" in lower_head:
                continue

            return text, final
        except Exception:
            continue
    return None, None


def is_web_url(value):
    if not isinstance(value, str) or re.search(r"[\x00-\x20\\\x7f]", value):
        return False
    try:
        parsed = urlparse(value)
        return bool(parsed.scheme in {"http", "https"} and parsed.hostname and parsed.username is None)
    except ValueError:
        return False


def fetch_from_service(endpoint, url, strings, job_id):
    if "://" not in url:
        url = "https://" + url
    if not is_web_url(url):
        raise UserFacingError(strings["invalid_url"])
    if not is_web_url(endpoint):
        raise UserFacingError(strings["request_error"])

    set_step(job_id, "fetch")
    with requests.Session() as client:
        client.trust_env = False
        with client.post(endpoint, json={"url": url}, timeout=(3, 25), allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                raise UserFacingError(strings["request_error"])
            body = bytearray()
            for chunk in response.iter_content(chunk_size=16384):
                if len(body) + len(chunk) > MAX_FETCH_RESPONSE_BYTES:
                    raise UserFacingError(strings["request_error"])
                body.extend(chunk)

    try:
        source = json.loads(body)["source"]
        final_url, media_type, document = source["url"], source["media_type"], source["document"]
    except (KeyError, TypeError, ValueError) as exc:
        raise UserFacingError(strings["request_error"]) from exc
    if not is_web_url(final_url) or not isinstance(document, str):
        raise UserFacingError(strings["request_error"])

    set_step(job_id, "process")
    if media_type == "text/plain":
        return f"<!doctype html><meta charset=utf-8><pre>{escape(document)}</pre>"
    if media_type not in ("text/html", "application/xhtml+xml"):
        raise UserFacingError(strings["request_error"])
    return process_html_document(document, final_url)


@app.after_request
def isolate_external_articles(response):
    if app.config["ARTICLE_FETCH_ENDPOINT"] and request.endpoint in {"get_article", "show_article"}:
        response.headers["Content-Security-Policy"] = (
            "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
            "base-uri http: https:; form-action 'none'; frame-ancestors 'none'"
        )
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
    return response


def bypass_paywall(url, strings, job_id=None):
    set_step(job_id, 'connect')

    if endpoint := app.config["ARTICLE_FETCH_ENDPOINT"]:
        return fetch_from_service(endpoint, url, strings, job_id)

    if not url.startswith("http"):
        url = "https://" + url

    medium = is_medium_url(url)
    html_text = ""
    final_url = url

    if medium:
        freedium_html, freedium_final = fetch_via_freedium(url, job_id)
        if freedium_html:
            set_step(job_id, 'process')
            result = process_html_document(freedium_html, freedium_final)
            set_step(job_id, 'cleanup')
            return result
    else:
        set_step(job_id, 'fetch')
        try:
            response = fetch_url(url, headers=googlebot_headers, timeout=30)
        except BlockedAddressError as error:
            app.logger.warning("Refused to fetch a page: %s", error)
            raise UserFacingError(strings["blocked_address_error"]) from error
        response.encoding = response.apparent_encoding
        html_text = response.text
        final_url = response.url

        # Treat error status codes as a challenge so the archive fallbacks trigger.
        # Sites like News24 return 403 with their homepage HTML (which contains a
        # JS redirect back to the homepage), causing the browser to redirect away.
        if response.status_code in (401, 403, 407, 429) or response.status_code >= 500:
            html_text = ""

    set_step(job_id, 'detect')
    if not html_text or is_challenge_page(html_text):
        recovered = False

        archived_html, archived_url = fetch_via_archive_org(url, job_id)
        if archived_html and not is_challenge_page(archived_html):
            html_text = archived_html
            final_url = archived_url
            recovered = True

        if not recovered:
            archived_html, archived_url = fetch_via_archive_ph(url, job_id)
            if archived_html and not is_challenge_page(archived_html):
                html_text = archived_html
                final_url = archived_url
                recovered = True

        if not recovered:
            if medium:
                msg = strings["medium_challenge_error"]
            else:
                msg = strings["challenge_error"]
            raise UserFacingError(msg)

    set_step(job_id, 'process')
    result = process_html_document(html_text, final_url)

    set_step(job_id, 'cleanup')
    return result


def normalize_cache_url(url):
    if "://" in url:
        return "https://" + url.split("://", 1)[1]
    return "https://" + url


def clean_page_cache():
    now = time.time()
    expired = [k for k, v in page_cache.items() if now - v['timestamp'] > PAGE_CACHE_TTL]
    for k in expired:
        del page_cache[k]


def fetch_worker(job_id, url, strings):
    try:
        result = bypass_paywall(url, strings, job_id)
        # get_article looks the page up by request.url, which is in this form.
        cache_key = uri_to_iri("/" + normalize_cache_url(url))[1:]
        # Never cache challenge/error pages — only store clean article HTML.
        if not is_challenge_page(result):
            with page_cache_lock:
                clean_page_cache()
                page_cache[cache_key] = {'html': result, 'timestamp': time.time()}
        with jobs_lock:
            jobs[job_id]['result'] = cache_key
            jobs[job_id]['step'] = 'done'
    except requests.exceptions.Timeout:
        with jobs_lock:
            jobs[job_id]['error'] = strings["timeout_error"]
            jobs[job_id]['step'] = 'error'
    except requests.exceptions.ConnectionError:
        with jobs_lock:
            jobs[job_id]['error'] = strings["connection_error"]
            jobs[job_id]['step'] = 'error'
    except requests.exceptions.RequestException as e:
        with jobs_lock:
            jobs[job_id]['error'] = strings["request_error"]
            jobs[job_id]['step'] = 'error'
    except UserFacingError as error:
        with jobs_lock:
            jobs[job_id]['error'] = error.user_message
            jobs[job_id]['step'] = 'error'
    except Exception as e:
        with jobs_lock:
            jobs[job_id]['error'] = strings["unexpected_error"]
            jobs[job_id]['step'] = 'error'


@app.route("/favicon.ico")
def favicon():
    logo_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logo.png")
    if os.path.exists(logo_path):
        with open(logo_path, "rb") as f:
            data = f.read()
        return Response(data, mimetype="image/png",
                        headers={"Cache-Control": "public, max-age=86400"})
    return "", 404


@app.route("/")
def main_page():
    return render_main_page()


@app.route("/status")
def status_stream():
    url = request.args.get("url", "")
    # request.args is already decoded. Only a link that was pasted fully
    # encoded (https%3A%2F%2F...) still needs decoding.
    if url.lower().startswith(("http%3a", "https%3a")):
        url = unquote(url)

    if not url:
        return "Missing URL", 400

    strings = load_strings()
    job_id = str(uuid.uuid4())
    with jobs_lock:
        jobs[job_id] = {'step': 'queued', 'result': None, 'error': None}

    thread = threading.Thread(target=fetch_worker, args=(job_id, url, strings))
    thread.daemon = True
    thread.start()

    def generate():
        last_step = None
        try:
            while True:
                with jobs_lock:
                    job = dict(jobs[job_id]) if job_id in jobs else None
                if not job:
                    break

                current = job['step']
                if current != last_step:
                    last_step = current
                    if current == 'done':
                        yield f"event: step\ndata: {json.dumps({'step': 'done', 'redirect': '/' + job['result']})}\n\n"
                        break
                    elif current == 'error':
                        yield f"event: error_msg\ndata: {json.dumps({'message': job['error']})}\n\n"
                        break
                    else:
                        yield f"event: step\ndata: {json.dumps({'step': current})}\n\n"

                time.sleep(0.2)
        finally:
            with jobs_lock:
                jobs.pop(job_id, None)

    return Response(generate(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@app.route("/article", methods=["POST"])
def show_article():
    link = flask.request.form["link"]
    strings = load_strings()
    try:
        return bypass_paywall(link, strings)
    except requests.exceptions.Timeout:
        return strings["timeout_error"], 400
    except requests.exceptions.ConnectionError:
        return strings["connection_error"], 400
    except requests.exceptions.RequestException:
        return strings["request_error"], 400
    except UserFacingError as error:
        return error.user_message, 400
    except Exception:
        return strings["unexpected_error"], 500


@app.route("/", defaults={"path": ""})
@app.route("/<path:path>", methods=["GET"])
def get_article(path):
    strings = load_strings()
    full_url = request.url
    parts = full_url.split("/", 4)
    if len(parts) >= 5:
        actual_url = "https://" + parts[4].lstrip("/")

        with page_cache_lock:
            cached = page_cache.get(actual_url)
        if cached:
            return cached['html']

        try:
            return bypass_paywall(actual_url, strings)
        except requests.exceptions.Timeout:
            return strings["timeout_error"], 400
        except requests.exceptions.ConnectionError:
            return strings["connection_error"], 400
        except requests.exceptions.RequestException:
            return strings["request_error"], 400
        except UserFacingError as error:
            return error.user_message, 400
        except Exception:
            return strings["unexpected_error"], 500
    else:
        return strings["invalid_url"], 400


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=os.getenv("PORT") or 5000, debug=False)
