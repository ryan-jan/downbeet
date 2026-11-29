"""Throwaway metadata proxy for the OldIds spike (issue #3).

Forwards every GET to Lidarr's metadata server and, for `album/{id}` responses, adds the IDs listed
in inject.json to the matching releases' OldIds. Redirects are rewritten to point back at this
proxy so that Lidarr follows them through it. Standard library only.
"""

import json
import os
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

UPSTREAM = os.environ.get("UPSTREAM", "https://api.lidarr.audio/api/v0.4").rstrip("/")
INJECT_FILE = Path(os.environ.get("INJECT_FILE", "/spike/inject.json"))
FOLLOW_REDIRECTS = os.environ.get("FOLLOW_REDIRECTS", "rewrite")  # rewrite | passthrough


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _load_rules() -> dict[str, list[str]]:
    """Release ID -> IDs to add to its OldIds."""
    try:
        return json.loads(INJECT_FILE.read_text()).get("releases", {})
    except FileNotFoundError:
        return {}


def _get(obj: dict, key: str):  # type: ignore[no-untyped-def]
    """The upstream mixes casing (`Releases`, `oldids`, `OldIds`), so match keys loosely."""
    for k in obj:
        if k.lower() == key:
            return k
    return None


def _load_extra() -> dict[str, list[dict]]:
    """Album ID -> whole releases to add to it (#17)."""
    try:
        return json.loads(INJECT_FILE.read_text()).get("extra", {})
    except FileNotFoundError:
        return {}


def _inject(body: bytes) -> tuple[bytes, list[str]]:
    rules = _load_rules()
    extra = _load_extra()
    if not rules and not extra:
        return body, []
    album = json.loads(body)
    changed = []
    releases_key = _get(album, "releases") or "Releases"
    for release in extra.get(album.get("id"), []):
        album.setdefault(releases_key, []).append(release)
        changed.append(f"+release {release['Id']}")
        statuses = _get(album, "releasestatuses") or "releasestatuses"
        if release["Status"] not in album.get(statuses, []):
            album.setdefault(statuses, []).append(release["Status"])
    releases_key = _get(album, "releases")
    for release in album.get(releases_key, []) if releases_key else []:
        rid = release.get(_get(release, "id"))
        if rid in rules:
            old_key = _get(release, "oldids") or "OldIds"
            old = release.setdefault(old_key, []) or []
            for extra in rules[rid]:
                if extra not in old:
                    old.append(extra)
            release[old_key] = old
            changed.append(f"{rid}+{rules[rid]}")
    return (json.dumps(album).encode() if changed else body), changed


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        url = UPSTREAM + self.path
        req = urllib.request.Request(
            url, headers={"User-Agent": self.headers.get("User-Agent", "")}
        )
        try:
            resp = _opener.open(req, timeout=60)
            status, headers, body = resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            status, headers, body = e.code, e.headers, e.read()

        note = ""
        if 300 <= status < 400 and headers.get("Location"):
            location = headers["Location"]
            if FOLLOW_REDIRECTS == "rewrite" and location.startswith(UPSTREAM):
                location = location[len(UPSTREAM) :]
            note = f" -> {location}"
            self._send(status, b"", "text/plain", {"Location": location})
        else:
            changed: list[str] = []
            if status == 200 and self.path.startswith("/album/"):
                body, changed = _inject(body)
            if changed:
                note = f" injected {changed}"
            self._send(status, body, headers.get("Content-Type", "application/json"))

        print(f"{status} GET {self.path}{note}", file=sys.stderr, flush=True)

    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


if __name__ == "__main__":
    print(f"proxying to {UPSTREAM}, rules from {INJECT_FILE}", file=sys.stderr, flush=True)
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()  # noqa: S104
