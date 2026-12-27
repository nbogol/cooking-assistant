#!/usr/bin/env python3
"""Miele's 3rd Party API: sign-in, tokens and requests.

    python miele_api.py login [--provider legacy|new]    link the Miele account (once)

The port in login_redirect_uri (config/app-config.json5) must be free: Miele's answer arrives there.
"""

import argparse
import http.client
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

from config import ROOT, settings

log = logging.getLogger(__name__)

CONFIG = settings.miele
ENV_FILE = ROOT / ".env"
TOKEN_FILE = ROOT / "server" / ".data" / "miele_tokens.json"
NO_VALUE = -32768

_token_lock = threading.Lock()


class ApiError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:500]}")
        self.status = status


class NotLinked(ConnectionError):
    """The account, its credentials or the oven are missing."""


def _credentials() -> dict[str, str]:
    values = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.lstrip().startswith("#"):
                values[key.strip()] = value.strip().strip("'\"")
    found = {}
    for field in ("client_id", "client_secret"):
        name = f"MIELE_{field.upper()}"
        found[field] = os.environ.get(name) or values.get(name, "")
        if not found[field]:
            raise NotLinked(f"{name} is missing from .env")
    return found


def hide_serial(text: str) -> str:
    return re.sub(r"\b\d{12}\b", "<serial>", text)


def _http(
    method: str, url: str, headers: dict, data: bytes | None = None, secret: bool = False
):
    """With secret, the log leaves out both bodies. Headers are never logged: they hold the token."""

    def shown(body: bytes) -> str:
        return "(body not logged)" if secret else hide_serial(body.decode(errors="replace"))

    name = f"{method} {hide_serial(url)}"
    log.info("Miele -> %s%s", name, f" {shown(data)}" if data else "")
    started = time.monotonic()
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=CONFIG.request_timeout_seconds) as response:
            status, body = response.status, response.read()
    except urllib.error.HTTPError as error:
        body = error.read()
        took = time.monotonic() - started
        log.warning("Miele <- %s: HTTP %s in %.2f s %s", name, error.code, took, shown(body))
        raise ApiError(error.code, body.decode(errors="replace")) from None
    except (OSError, http.client.HTTPException) as error:
        took = time.monotonic() - started
        log.warning("Miele <- %s: no answer after %.2f s: %s", name, took, error)
        raise
    took = time.monotonic() - started
    log.info("Miele <- %s: HTTP %s in %.2f s, %d bytes", name, status, took, len(body))
    if body and log.isEnabledFor(logging.DEBUG):
        log.debug("Miele <- %s: %s", name, shown(body))
    return json.loads(body) if body else None


def _request_tokens(provider: str, fields: dict[str, str]) -> dict:
    tokens = _http(
        "POST",
        CONFIG.login_providers[provider].token_url,
        {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        urllib.parse.urlencode({**_credentials(), **fields}).encode(),
        secret=True,
    )
    saved = {
        "provider": provider,
        "access_token": tokens["access_token"],
        "refresh_token": tokens.get("refresh_token") or fields.get("refresh_token"),
        "expires_at": time.time() + int(tokens.get("expires_in", 3600)),
    }
    # Replace the file in one move: a half-written one would lose the link to the account.
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    new_file = TOKEN_FILE.with_suffix(".new")
    new_file.touch(mode=0o600)
    new_file.write_text(json.dumps(saved))
    new_file.replace(TOKEN_FILE)
    log.info("access token saved, valid for %.0f s", saved["expires_at"] - time.time())
    return saved


def _access_token() -> str:
    # The page and a running step ask at the same time; only one of them may renew.
    with _token_lock:
        if not TOKEN_FILE.exists():
            raise NotLinked("The Miele account is not linked. Run: python miele_api.py login")
        tokens = json.loads(TOKEN_FILE.read_text())
        if time.time() > tokens["expires_at"] - CONFIG.token_refresh_margin_seconds:
            log.info("renewing the access token")
            tokens = _request_tokens(
                tokens["provider"],
                {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]},
            )
        return tokens["access_token"]


def api(method: str, path: str, body: dict | None = None):
    headers = {
        "Authorization": f"Bearer {_access_token()}",
        "Accept": "application/json; charset=utf-8",
    }
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    return _http(method, CONFIG.api_url + path, headers, data)


def find_oven() -> tuple[str, dict]:
    """The device ID (serial number) and "ident" of the first combi-steam oven in the account."""
    devices = api("GET", "/devices?language=en") or {}
    for device_id, device in devices.items():
        if device["ident"]["type"]["value_raw"] == CONFIG.device_type:
            log.info("found the oven among %d device(s)", len(devices))
            return device_id, device["ident"]
    raise NotLinked("There is no combi-steam oven in this Miele account.")


def device_path(device_id: str, suffix: str) -> str:
    return f"/devices/{urllib.parse.quote(device_id, safe='')}/{suffix}"


def login(provider: str) -> None:
    state = secrets.token_urlsafe(24)
    redirect = urllib.parse.urlparse(CONFIG.login_redirect_uri)
    config = CONFIG.login_providers[provider]
    query = {
        "client_id": _credentials()["client_id"],
        "response_type": "code",
        "redirect_uri": CONFIG.login_redirect_uri,
        "state": state,
    }
    if config.scope:
        query["scope"] = config.scope
    result: dict[str, str] = {}

    class Callback(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            params = dict(urllib.parse.parse_qsl(url.query))
            if url.path != redirect.path or not secrets.compare_digest(
                params.get("state", "").encode(), state.encode()
            ):
                self.send_error(404)
                return
            result.update(params)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Received. You can close this tab.")

        def log_message(self, *args):  # the request line contains the sign-in code
            pass

    with HTTPServer(("127.0.0.1", redirect.port or 80), Callback) as server:
        server.timeout = 1
        url = f"{config.auth_url}?{urllib.parse.urlencode(query, quote_via=urllib.parse.quote)}"
        print(f"Open this link and sign in to Miele ({provider} login):\n\n{url}\n", flush=True)
        deadline = time.monotonic() + CONFIG.login_wait_minutes * 60
        while not result and time.monotonic() < deadline:
            server.handle_request()

    if "code" not in result:
        reason = result.get("error_description") or result.get("error") or "no answer in time"
        raise NotLinked(f"Miele did not sign you in: {reason}")
    _request_tokens(
        provider,
        {
            "grant_type": "authorization_code",
            "code": result["code"],
            "redirect_uri": CONFIG.login_redirect_uri,
        },
    )
    print(f"Linked with the {provider} login.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    login_args = commands.add_parser("login")
    login_args.add_argument(
        "--provider", choices=CONFIG.login_providers, default=CONFIG.login_provider
    )
    args = parser.parse_args()
    try:
        login(args.provider)
    except (ApiError, OSError) as error:
        sys.exit(f"Failed: {error}")


if __name__ == "__main__":
    main()
