"""Add recorded source IDs to Lidarr's metadata responses.

Lidarr matches a file whose release tag holds an ID found in a release's OldIds. The upstream mixes
key casing (albums use `Releases`, releases use `Id` and `OldIds`, the change feeds use lowercase),
and Lidarr reads keys case-insensitively, so keys are matched the same way here. A response is only
re-serialised when something is added. Otherwise the upstream's bytes pass through untouched.
"""

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import structlog

log = structlog.get_logger(__name__)


def _key(obj: dict[str, Any], name: str) -> str | None:
    for key in obj:
        if key.lower() == name:
            return key
    return None


def _dump(data: Any) -> bytes:
    # Compact and unescaped, like the upstream.
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


@dataclass
class AlbumDocument:
    """An `album/{id}` response, parsed once so its release IDs can be read before injecting."""

    data: dict[str, Any]
    added: dict[str, list[str]] = field(default_factory=dict)

    @classmethod
    def parse(cls, body: bytes) -> "AlbumDocument | None":
        try:
            data = json.loads(body)
        except ValueError:
            return None
        return cls(data) if isinstance(data, dict) else None

    @property
    def releases(self) -> list[dict[str, Any]]:
        key = _key(self.data, "releases")
        releases = self.data.get(key) if key else None
        return [r for r in releases if isinstance(r, dict)] if isinstance(releases, list) else []

    def release_ids(self) -> list[str]:
        ids = (r.get(_key(r, "id") or "") for r in self.releases)
        return [i for i in ids if isinstance(i, str)]

    def add_old_ids(self, ids_by_release: Mapping[str, Iterable[str]]) -> None:
        """Append each release's mapped IDs to its OldIds, keeping what's there and its order.

        An ID that this album already uses elsewhere, as another release's own ID or old ID, is
        skipped. Adding it would give Lidarr two releases for one old ID, which aborts imports.
        """
        taken: dict[str, str] = {}
        for release in self.releases:
            rid = release.get(_key(release, "id") or "")
            if not isinstance(rid, str):
                continue
            taken[rid.lower()] = rid
            for old in self._old_ids(release):
                taken.setdefault(old.lower(), rid)

        for release in self.releases:
            rid = release.get(_key(release, "id") or "")
            if not isinstance(rid, str):
                continue
            wanted = list(ids_by_release.get(rid, []))
            if not wanted:
                continue
            old_key = _key(release, "oldids") or "OldIds"
            current = self._old_ids(release)
            present = {o.lower() for o in current}
            for source_id in wanted:
                lowered = source_id.lower()
                if lowered in present:
                    continue
                if lowered in taken and taken[lowered] != rid:
                    log.warning(
                        "not adding an ID this album already uses",
                        source_id=source_id,
                        release_id=rid,
                        used_by=taken[lowered],
                    )
                    continue
                current.append(source_id)
                present.add(lowered)
                taken[lowered] = rid
                self.added.setdefault(rid, []).append(source_id)
            release[old_key] = current

    @staticmethod
    def _old_ids(release: dict[str, Any]) -> list[str]:
        value = release.get(_key(release, "oldids") or "")
        return [o for o in value if isinstance(o, str)] if isinstance(value, list) else []

    def to_bytes(self) -> bytes:
        return _dump(self.data)


def add_recent_items(body: bytes, extra: Iterable[str]) -> bytes | None:
    """Merge IDs into a `recent/artist` or `recent/album` response.

    Returns the new body, or None when there's nothing to add or the response isn't the expected
    shape, in which case the upstream's bytes should be used as they are.
    """
    extra = list(extra)
    if not extra:
        return None
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    items_key = _key(data, "items")
    items = data.get(items_key) if items_key else None
    if not isinstance(items, list):
        return None

    seen = {i.lower() for i in items if isinstance(i, str)}
    new = [i for i in dict.fromkeys(extra) if i.lower() not in seen]
    if not new:
        return None
    items.extend(new)
    count_key = _key(data, "count")
    if count_key is not None:
        data[count_key] = len(items)
    return _dump(data)
