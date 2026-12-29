# 13 Feet Ladder

<img src="https://raw.githubusercontent.com/wasi-master/13ft/refs/heads/main/logo.png" align="right"
     alt="13 Feet Ladder Logo by @mcmikemn" width="150">

![build](https://github.com/wasi-master/13ft/actions/workflows/build.yaml/badge.svg)
[![Docker Pulls](https://img.shields.io/docker/pulls/wasimaster/13ft)](https://hub.docker.com/r/wasimaster/13ft)
[![runs](https://img.shields.io/badge/dynamic/json?url=https://github.com/ipitio/backage/raw/refs/heads/index/wasi-master/13ft/13ft.json&query=$.downloads&logo=github&logoColor=959da5&label=ghcr%20pulls&labelColor=333a41)](https://github.com/wasi-master/13ft/pkgs/container/13ft)

A site similar to [12ft.io](https://12ft.io) but is self hosted and works with websites that 12ft.io doesn't work with.

## What is this?

This is a simple self hosted server that has a simple but powerful interface to block ads, paywalls, and other nonsense. Specially for sites like medium, new york times which have paid articles that you normally cannot read. Now I do want you to support the creators you benefit from but if you just wanna see one single article and move on with your day then this might be helpful

## How does it work?

It pretends to be GoogleBot (Google's web crawler) and gets the same content that google will get. Google gets the whole page so that the content of the article can be indexed properly and this takes advantage of that.

The server now displays a loading/status page while it fetches the target article and will automatically try multiple bypass methods (multi-source fallbacks) if the primary approach fails. This improves compatibility with sites that employ stronger paywalls or blocking behaviour. Feature courtesy of [@JRS1986](https://github.com/JRS1986)


## How do I use it?

### Using Docker

Requirements:

- docker
- Docker Compose (available as `docker compose`)

First, clone the repo to your machine then run the following commands:

```sh
git clone https://github.com/wasi-master/13ft.git
cd 13ft
docker compose up
```

The image is also available from [DockerHub](https://hub.docker.com/r/wasimaster/13ft "docker pull wasimaster/13ft") or [ghcr.io](https://github.com/wasi-master/13ft/pkgs/container/13ft "docker pull ghcr.io/wasi-master/13ft:0.2.3") so the command `docker pull wasimaster/13ft` also works.

### Standard Python script

First, make sure you have [python](https://python.org) installed on your machine. Next, clone the git repo. Then go to a terminal (`Command Prompt` on Windows, `Terminal` on Mac) and run the following command:

From the git cloned directory on your computer:

```sh
cd app/
python -m pip install -r requirements.txt
```

If that doesn't work retry but replace `python` with `py`, then try `python3`, then try `py3`

Then run `portable.py`, click [this link](https://realpython.com/run-python-scripts/) for a tutorial on how to run python scripts.

```sh
python portable.py
```

Or you can also run via gunicorn as follows:

```sh
python -m gunicorn 'portable:app'
```

Then open the link shown in the terminal in the browser and you'll be able to use this script

### Installation using venv and running under specific bind address / port

```sh
python3 -m venv venv
source venv/bin/activate
python -m pip install -r requirements.txt
FLASK_APP=app/portable.py flask run --host=127.0.0.1 --port=9982
```

## Using as a Bookmarklet in Chrome:

You can create a bookmarklet that performs the URL transformation by writing a small JavaScript snippet. Below is the JavaScript code for your bookmarklet:

```javascript
javascript: (function () {window.location.href="http://localhost:5000/" + encodeURIComponent(window.location.href);})();
```

You can replace http://localhost:5000/ with your own 13ft instance if desired.

Steps:

1. Open Bookmarks Manager:

2. Click on the three dots (menu) in the top-right corner of Chrome.
   Go to Bookmarks > Bookmark manager, or simply press Ctrl+Shift+O on Windows/Linux or Cmd+Option+B on Mac.
   Create a New Bookmark:

3. In the Bookmark Manager, click the three-dot menu in the top-right corner of the window and select Add new bookmark.
   Enter Bookmark Details: - Name: Enter a name for your bookmarklet, such as "13ft-ize". This name will show as a bookmark title in the bookmarks bar - URL: Paste the JavaScript code provided above into the URL field.
4. Click Save.

Using the Bookmarklet:

Navigate to the page whose URL you want to use 13ft on.

Click on the bookmarklet you saved in your bookmarks bar. The browser will redirect you to the 13ft version of the URL using your service.

To show Bookmarks in Chrome, click the icon with three horizontal bars in the top right corner to open options. 2. In options, hover over "Bookmarks" to display a second menu where you can click the "Show bookmarks bar" text to toggle the bar on or off.

Instructions courtesy of [@barakplasma](https://github.com/barakplasma)

## Customizing listening host and port, Systemd / Reverse-proxy example

### Systemd Service

```
/lib/systemd/system/13ft.service
```

```
[Unit]
Description=13ft Flask Service
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
Restart=on-failure
RestartSec=10
User=www-data
Group=www-data
Environment=APP_PATH=/var/www/paywall-break
Environment=FLASK_APP=app/portable.py

ExecStart=/bin/bash -c "cd ${APP_PATH};${APP_PATH}/venv/bin/flask run --host=127.0.0.1 --port=22113"

# Make sure stderr/stdout is captured in the systemd journal.
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
```

### Reverse Proxy

```
<VirtualHost *:22114>
    ErrorLog ${APACHE_LOG_DIR}/13ft-error.log
    CustomLog ${APACHE_LOG_DIR}/13ft-access.log combined

    ProxyRequests Off

    SSLEngine on
    SSLCertificateFile      /etc/ssl/certs/ssl-cert-snakeoil.pem
    SSLCertificateKeyFile /etc/ssl/private/ssl-cert-snakeoil.key
    Header always set Strict-Transport-Security "max-age=63072000"
    SSLProtocol             all -SSLv3 -TLSv1 -TLSv1.1

    SSLHonorCipherOrder     off
    SSLSessionTickets       off

    Protocols h2 http/1.1

    <Proxy *>
        Order deny,allow
        Allow from all
    </Proxy>


    ProxyPass / http://127.0.0.1:22113/
    ProxyPassReverse / http://127.0.0.1:22113/


</VirtualHost>
```

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `PORT` | `5000` | Port the server listens on |
| `THREADS` | `16` | Requests gunicorn handles at the same time |
| `LOCALE` | `en` | Language of the interface, see [Localisation](#localisation) |
| `THIRTEENFT_FETCH_ENDPOINT` | not set | [External article fetcher](#use-an-external-article-fetcher) |
| `THIRTEENFT_ALLOWED_PRIVATE_NETWORKS` | not set | [Private networks](#private-networks) that 13ft may open pages from |

Gunicorn has to run with a single worker process, because fetched pages are cached in memory. Raise
`THREADS` instead if you need more capacity.

## Use an external article fetcher

Set `THIRTEENFT_FETCH_ENDPOINT` to an HTTP(S) endpoint you operate, such as `http://fetcher:8080/fetch`.
In Docker Compose, pass it as an environment variable on the 13ft service. When configured, all article
requests go to that service and failures end the request before any fallback.

13ft sends a JSON POST body like `{"url":"https://example.com/news/article"}`. Return the final page URL
after redirects, its media type, and the decoded content in a JSON response.

```json
{
  "source": {
    "url": "https://example.com/news/article",
    "media_type": "text/html",
    "document": "<article>Example content</article>"
  }
}
```

Supported media types are `text/html`, `application/xhtml+xml`, and `text/plain`. The response size
limit is 8 MiB. The fetcher controls destination and redirect policy. Restrict its network access and
check resolved addresses before connecting. 13ft renders these articles in a browser sandbox that
blocks scripts, forms, and remote resources.

## Private networks

13ft only opens pages on public addresses. Links and redirects that lead to a loopback, private,
link-local or otherwise reserved address are refused, so that a visitor can't use your server to read
your router, your other services or a cloud provider's metadata.

If you want to open pages from your own network, list the networks or single addresses in
`THIRTEENFT_ALLOWED_PRIVATE_NETWORKS`, separated by commas:

```sh
THIRTEENFT_ALLOWED_PRIVATE_NETWORKS="192.168.1.0/24, 10.0.0.5" python portable.py
```

Anyone who can reach your 13ft server can then read pages from those addresses. Some VPN and proxy apps
give every website an address in `198.18.0.0/15`; add that network if 13ft refuses all links.

If you set `HTTP_PROXY` or `HTTPS_PROXY`, 13ft checks the address first, but the proxy looks the name up
again when it connects. Configure the proxy to refuse private addresses as well.

## Localisation

The UI strings can be localised by setting the `LOCALE` environment variable before starting the app. Locale files live in `app/locales/<locale>.json`.

Built-in locales:

- `en` (default)
- `de`
- `es`
- `eu`
- `fr`
- `it`
- `ja`
- `ko`
- `pt`
- `ru`
- `zh`

Examples:

```sh
# from app
LOCALE=de python portable.py

# or with gunicorn
LOCALE=fr python -m gunicorn 'portable:app'
```

To add a new locale, copy `app/locales/en.json` to a new file such as `app/locales/nl.json` and translate the values.

## Screenshots

### Step 1

![step 1 screenshot](screenshots/step-1.png)
Go to the website at the url shown in the console

### Step 2

![step 2 screenshot](screenshots/step-2.png)
Click on the input box

### Step 3

![step 3 screenshot](screenshots/step-3.png)
Paste your desired url

### Step 4

![step 4 screenshot](screenshots/step-4.gif)
Voilà you now have bypassed the paywall and ads

### Alternative method

You can also append the url at the end of the link and it will also work. (e.g if your server is running at `http://127.0.0.1:5000` then you can go to `http://127.0.0.1:5000/https://example.com` and it will read out the contents of `https://example.com`)

This feature was implemented by [@atcasanova](https://github.com/atcasanova)

### Logo attribution

Logo courtesy of [@mcmikemn](https://github.com/mcmikemn)

## Automated tests

From the repository root, install the application dependencies and run:

```sh
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

The suite uses Python's standard-library `unittest` and Flask's test client.
External HTTP calls are mocked or go to a server the tests start on the same machine; the tests do not contact
article sites or archive services. Coverage includes routes, private address checks, error responses,
localization, HTML processing, cache expiry, archive fallbacks, and server-sent progress events. This does not validate live third-party availability.

The GitHub Actions build workflow (`.github/workflows/build.yaml`) runs the suite with pytest on every push
and pull request, before the Docker image is built. A test failure stops the workflow before anything is pushed.
