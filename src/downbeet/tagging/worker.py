"""beets, used as a tagger only. Everything here runs in the worker process.

beets keeps its config and plugin instances in module-level globals, so a worker process holds one
beets configuration, loaded once by `init`. `preview` asks the autotagger for candidates without
an import session. `apply` runs beets' own import pipeline for one folder, with the chosen release
as its only search ID, so plugins behave as in `beet import`, against a throwaway library that's
deleted afterwards. ADR 0001 in docs/decisions explains why.

`match_musicbrainz` looks for the MusicBrainz release that's the same pressing as a Discogs one.
When the user confirms one, `apply` writes its IDs over the ones beets wrote, so Lidarr can match
the files itself (ADR 0002).
"""

import io
import logging
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from downbeet.folders import InvalidFolder, album_files, is_disc_folder
from downbeet.release_builder import AlbumRecordings, SourceAlbum, SourceTrack, build_release
from downbeet.store.extra_releases import ReleaseSnapshot
from downbeet.tagging.models import (
    ApplyResult,
    Candidate,
    FileTags,
    MatchHow,
    MatchResult,
    MusicBrainzRelease,
    PluginStatus,
    PreviewResult,
    TrackChange,
)
from downbeet.tags import source_release_field

# Settings Downbeet forces, whatever the user's beets config says. beets is a tagger here: Lidarr
# owns paths, and there's no library to resume against or deduplicate in.
FORCED_IMPORT = {
    "write": True,
    "copy": False,
    "move": False,
    "link": False,
    "hardlink": False,
    "reflink": False,
    "delete": False,
    "resume": False,
    "incremental": False,
    "quiet": True,
    "search_ids": [],
    # One album per folder, disc subfolders included. album_files has already refused anything
    # else, and beets' own grouping misses discs when the album folder holds a cover.jpg.
    "flat": True,
}

# How far a file's length may be from the MusicBrainz track it takes the IDs of. Wider than the
# compare view's, because pressings differ by a few seconds of silence.
MAX_LENGTH_GAP = 15.0

# More than this many releases for one barcode or catalogue number is a search gone wrong.
MAX_MATCHES = 25

# Includes for a release found by its Discogs link, so it can be shown like a search result.
RELEASE_SUMMARY_INCLUDES = ["artist-credits", "labels", "media", "release-groups"]

# The supervisor passes every worker function a progress callback.
Progress = Callable[[str], None]

# Set by init, from beets' own rules for which plugins are enabled.
_configured_plugins: list[str] = []


class TaggingError(Exception):
    """A problem a user can act on, such as missing configuration."""


class _LogWriter(io.TextIOBase):
    """Sends what beets and its plugins print to the log, line by line."""

    def __init__(self, logger: logging.Logger, level: int):
        self._logger = logger
        self._level = level
        self._buffer = ""

    def write(self, text: str) -> int:
        self._buffer += text
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            if line.strip():
                self._logger.log(self._level, line)
        return len(text)


def _quieten_logs() -> None:
    # urllib3 logs whole request URLs at debug level, Discogs token included. Downbeet's log
    # formatter redacts credentials too, but this keeps them out of the records entirely.
    logging.getLogger("urllib3").setLevel(logging.INFO)


def _refuse_prompt(*args: Any, **kwargs: Any) -> Any:
    raise TaggingError(
        "beets asked an interactive question, which Downbeet can't answer. Check the beets config, "
        "for example discogs.user_token."
    )


def init(beetsdir: str) -> None:
    """Load the user's beets config from `beetsdir`, apply Downbeet's overrides and load plugins."""
    # beets reads BEETSDIR the first time its lazy config is touched.
    os.environ["BEETSDIR"] = beetsdir
    _quieten_logs()
    sys.stdout = _LogWriter(logging.getLogger("beets.output"), logging.INFO)

    import beets.ui
    from beets import config, plugins

    # A plugin that prompts would block the worker forever. Make it fail instead.
    beets.ui.input_ = _refuse_prompt
    beets.ui.input_options = _refuse_prompt
    beets.ui.input_yn = _refuse_prompt

    config.read(user=True, defaults=True)
    configured = config["plugins"].as_str_seq()
    if "discogs" in configured and not config["discogs"]["user_token"].get():
        raise TaggingError(
            "The discogs plugin needs discogs.user_token in the beets config. Without it, beets "
            "starts an interactive login. Create a token in Discogs under Settings > Developers."
        )
    config["threaded"].set(False)
    for key, value in FORCED_IMPORT.items():
        config["import"][key].set(value)
    # beets' own rules for which plugins are on, kept so missing ones can be reported later.
    _configured_plugins[:] = sorted(plugins.get_plugin_names())
    plugins.load_plugins()


def plugin_status(*, progress: Progress = lambda _: None) -> PluginStatus:
    from beets import plugins

    loaded = {p.name for p in plugins.find_plugins()}
    return PluginStatus(configured=list(_configured_plugins), loaded=sorted(loaded))


def _audio_paths(folder: str) -> list[Path]:
    try:
        paths = album_files(Path(folder))
    except InvalidFolder as exc:
        raise TaggingError(str(exc)) from exc
    if not paths:
        raise TaggingError(f"no audio files in {folder}")
    return paths


def _name(item: Any) -> str:
    """The file's name, with its disc folder in front when it has one, such as CD1/01.flac."""
    path = Path(os.fsdecode(item.path))
    if is_disc_folder(path.parent.name):
        return f"{path.parent.name}/{path.name}"
    return path.name


def _file_tags(item: Any) -> FileTags:
    return FileTags(
        file=_name(item),
        title=item.title or None,
        artist=item.artist or None,
        album=item.album or None,
        track=item.track or None,
        disc=item.disc or None,
        length=round(item.length, 1) if item.length else None,
        mb_albumid=item.mb_albumid or None,
    )


def _artwork_url(info: Any) -> str | None:
    url = info.get("cover_art_url")
    if url:
        return str(url)
    if info.data_source == "MusicBrainz" and info.album_id:
        return f"https://coverartarchive.org/release/{info.album_id}/front-250"
    return None


def _candidate(match: Any) -> Candidate:
    info = match.info
    return Candidate(
        source=str(info.data_source),
        # Discogs IDs come back as ints and MusicBrainz IDs as strings.
        album_id=str(info.album_id),
        artist=info.artist or "",
        album=info.album or "",
        year=info.year or None,
        label=info.label or None,
        catalognum=info.catalognum or None,
        country=info.country or None,
        media=info.media or None,
        mediums=info.mediums or None,
        albumdisambig=info.albumdisambig or None,
        artwork_url=_artwork_url(info),
        distance=round(float(match.distance), 4),
        penalties={k: round(v, 3) for k, v in match.distance.items() if v},
        tracks=[
            TrackChange(
                file=_name(item),
                current_title=item.title or None,
                current_track=item.track or None,
                new_title=track.title or "",
                new_track=track.medium_index or track.index or None,
                new_disc=track.medium or None,
                file_length=round(item.length, 1) if item.length else None,
                track_length=round(track.length, 1) if track.length else None,
            )
            for item, track in sorted(match.mapping.items(), key=lambda pair: _name(pair[0]))
        ],
        unmatched_files=sorted(_name(i) for i in match.extra_items),
        missing_tracks=[t.title or "" for t in match.extra_tracks],
    )


def preview(
    folder: str,
    artist: str | None = None,
    album: str | None = None,
    search_ids: list[str] | None = None,
    *,
    progress: Progress = lambda _: None,
) -> PreviewResult:
    """Candidates for the files in `folder` from every enabled source."""
    from beets.autotag import tag_album
    from beets.autotag.source import Source
    from beets.library import Item

    progress("reading files")
    items = [Item.from_path(str(p)) for p in _audio_paths(folder)]
    progress("searching metadata sources")
    proposal = tag_album(
        Source.from_items(items),
        # beets treats "" as a real search term, and only uses artist and album together.
        search_artist=artist or None,
        search_name=album or None,
        search_ids=[i for i in (search_ids or []) if i],
    )
    return PreviewResult(
        folder=folder,
        files=[_file_tags(i) for i in items],
        recommendation=proposal.recommendation.name,
        candidates=[_candidate(m) for m in proposal.candidates],
    )


def _musicbrainz() -> Any:
    from beetsplug._utils.musicbrainz import MusicBrainzAPI

    # Shares the musicbrainz plugin's session, rate limit and host settings.
    return MusicBrainzAPI()


def _discogs_release(release_id: str) -> dict[str, Any]:
    from beets import plugins
    from discogs_client import Release
    from discogs_client.exceptions import DiscogsAPIError

    plugin: Any = next((p for p in plugins.find_plugins() if p.name == "discogs"), None)
    if plugin is None:
        raise TaggingError("the discogs plugin isn't loaded")
    try:
        release = Release(plugin.discogs_client, {"id": int(release_id)})
        release.refresh()
    except (ValueError, DiscogsAPIError) as exc:
        raise TaggingError(f"couldn't read Discogs release {release_id}: {exc}") from exc
    return dict(release.data)


def _summary(release: dict[str, Any], how: MatchHow) -> MusicBrainzRelease:
    credit = release.get("artist_credit") or []
    labels = release.get("label_info") or []
    media = release.get("media") or []
    formats = [m.get("format") or "?" for m in media]
    track_count = release.get("track_count")
    if track_count is None and media:
        track_count = sum(m.get("track_count") or 0 for m in media)
    return MusicBrainzRelease(
        id=release["id"],
        title=release.get("title") or "",
        artist="".join(f"{c.get('name', '')}{c.get('joinphrase', '')}" for c in credit),
        date=release.get("date") or None,
        country=release.get("country") or None,
        label=next(((i.get("label") or {}).get("name") for i in labels if i.get("label")), None),
        catalognum=next((i["catalog_number"] for i in labels if i.get("catalog_number")), None),
        barcode=release.get("barcode") or None,
        media=", ".join(formats) or None,
        track_count=track_count,
        release_group_id=(release.get("release_group") or {}).get("id"),
        how=how,
    )


def _linked(mb: Any, discogs_id: str) -> list[MusicBrainzRelease]:
    from beetsplug._utils.requests import HTTPNotFoundError

    url = f"https://www.discogs.com/release/{discogs_id}"
    try:
        found = mb.get_json(f"{mb.api_root}/url", params={"resource": url, "inc": "release-rels"})
    except HTTPNotFoundError:
        return []
    ids = list(dict.fromkeys(r["release"]["id"] for r in found.get("release_relations", [])))
    return [
        _summary(mb.get_release(i, includes=RELEASE_SUMMARY_INCLUDES), MatchHow.LINK)
        for i in ids[:MAX_MATCHES]
    ]


def _phrase(field: str, value: str) -> str:
    # Inside a quoted phrase, only quotes and backslashes need escaping.
    escaped = re.sub(r'(["\\])', r"\\\1", value.strip())
    return f'{field}:"{escaped}"'


def _searched(mb: Any, query: str, how: MatchHow) -> list[MusicBrainzRelease]:
    # MusicBrainz ORs search terms unless told otherwise, which is why queries spell out AND.
    found = mb.get_json(f"{mb.api_root}/release", params={"query": query, "limit": MAX_MATCHES})
    return [_summary(r, how) for r in found.get("releases", [])]


def _barcode_variants(barcode: str) -> list[str]:
    """Discogs often drops the leading zero of an EAN-13 that MusicBrainz keeps, or adds one."""
    digits = re.sub(r"\D", "", barcode)
    if not digits:
        return []
    variants = [digits]
    if len(digits) == 12:
        variants.append(f"0{digits}")
    elif len(digits) == 13 and digits.startswith("0"):
        variants.append(digits[1:])
    return variants


def _discogs_name(name: str) -> str:
    # Discogs numbers artists and labels that share a name, as in "Portishead (2)".
    return re.sub(r"\s+\(\d+\)$", "", name)


def match_musicbrainz(
    source: str, album_id: str, *, progress: Progress = lambda _: None
) -> MatchResult:
    """MusicBrainz releases that may be the same pressing as another source's release.

    Tries the release's Discogs link in MusicBrainz first, then its barcode, then its catalogue
    number with its title and artist, and stops at the first that finds anything. Nothing is ever
    chosen here. The user confirms a release, or that there's no equivalent, before `apply`.
    """
    if source != "Discogs":
        raise TaggingError(f"Downbeet can't look for MusicBrainz releases matching {source} ones")
    mb = _musicbrainz()
    progress("looking for MusicBrainz releases linked to the Discogs release")
    matches = _linked(mb, album_id)
    if not matches:
        progress("reading the Discogs release")
        release = _discogs_release(album_id)
        barcodes = [
            i["value"]
            for i in release.get("identifiers") or []
            if i.get("type") == "Barcode" and i.get("value")
        ]
        for barcode in dict.fromkeys(barcodes):
            variants = _barcode_variants(barcode)
            if not variants:
                continue
            progress(f"searching MusicBrainz by barcode {variants[0]}")
            query = " OR ".join(_phrase("barcode", v) for v in variants)
            matches += _searched(mb, query, MatchHow.BARCODE)
        if not matches:
            title = release.get("title") or ""
            artists = [
                _discogs_name(a["name"]) for a in release.get("artists") or [] if a.get("name")
            ]
            catalogue = [
                label["catno"]
                for label in release.get("labels") or []
                if label.get("catno") and label["catno"].lower() != "none"
            ]
            for catno in dict.fromkeys(catalogue):
                progress(f"searching MusicBrainz by catalogue number {catno}")
                terms = [_phrase("catno", catno), _phrase("release", title)]
                terms += [_phrase("artist", a) for a in artists[:1]]
                matches += _searched(mb, " AND ".join(terms), MatchHow.CATALOGUE_NUMBER)
    unique = list({m.id: m for m in matches}.values())[:MAX_MATCHES]
    return MatchResult(source=source, album_id=album_id, matches=unique)


def _source_album(source: str, info: Any) -> SourceAlbum:
    return SourceAlbum(
        source=source,
        album_id=str(info.album_id),
        title=info.album,
        disambiguation=info.albumdisambig or None,
        label=info.label or None,
        country=info.country or None,
        media=info.media or None,
        year=info.year or None,
        month=info.month or None,
        day=info.day or None,
        tracks=[
            SourceTrack(
                title=t.title,
                number=t.track_alt or None,
                medium=t.medium or 1,
                position=t.medium_index or t.index or number,
                length=t.length or None,
                track_id=str(t.track_id) if t.track_id else None,
            )
            for number, t in enumerate(info.tracks, start=1)
        ],
    )


def extra_release(
    source: str,
    album_id: str,
    recordings: AlbumRecordings,
    *,
    progress: Progress = lambda _: None,
) -> ReleaseSnapshot:
    """The extra release Lidarr would be shown for another source's release (ADR 0004).

    `recordings` are the Lidarr album's MusicBrainz recordings, which the caller reads from the
    upstream metadata server. Only the source release itself is read here.
    """
    if source == "MusicBrainz":
        raise TaggingError(
            "a MusicBrainz release is already in Lidarr, so it needs no extra release"
        )
    from beets.metadata_plugins import album_for_id

    progress(f"reading the {source} release")
    info = album_for_id(album_id, source)
    if info is None:
        raise TaggingError(f"{source} has no release {album_id}")
    return build_release(_source_album(source, info), recordings)


def _pair_tracks(match: Any, release: Any) -> dict[bytes, Any]:
    """Each file's MusicBrainz track, by position on the album. Refuses anything doubtful."""
    if match.extra_items or match.extra_tracks:
        raise TaggingError("the chosen release doesn't cover every file, so no IDs were written")
    ours = sorted(match.mapping.items(), key=lambda pair: pair[1].index or 0)
    theirs = sorted(release.tracks, key=lambda track: track.index or 0)
    if len(ours) != len(theirs):
        raise TaggingError(
            f"the folder has {len(ours)} tracks but the MusicBrainz release has {len(theirs)}, "
            "so it isn't the same pressing"
        )
    paired: dict[bytes, Any] = {}
    for (item, _), track in zip(ours, theirs, strict=True):
        if track.length and item.length and abs(track.length - item.length) > MAX_LENGTH_GAP:
            raise TaggingError(
                f"{_name(item)} is {item.length:.0f}s long but MusicBrainz track {track.index} "
                f"({track.title}) is {track.length:.0f}s, so it isn't the same pressing"
            )
        paired[item.path] = track
    return paired


def _write_musicbrainz_ids(
    items: list[Any], release: Any, paired: dict[bytes, Any], source: str, album_id: str
) -> str:
    import mediafile

    field = source_release_field(source)
    for item in items:
        track = paired[item.path]
        item.mb_albumid = release.album_id
        item.mb_releasegroupid = release.releasegroup_id
        # The plural fields share storage with the singular ones in the files, so both change.
        item.mb_albumartistid = release.artist_id
        item.mb_albumartistids = release.artists_ids or [release.artist_id]
        item.mb_artistid = track.artist_id or release.artist_id
        item.mb_artistids = track.artists_ids or [item.mb_artistid]
        item.mb_trackid = track.track_id
        item.mb_releasetrackid = track.release_track_id
        item.write()
        tags = mediafile.MediaFile(item.path)
        setattr(tags, field, album_id)
        tags.save()
    return field.upper()


def apply(
    folder: str,
    source: str,
    album_id: str,
    musicbrainz_release_id: str | None = None,
    extra_recordings: AlbumRecordings | None = None,
    *,
    progress: Progress = lambda _: None,
) -> ApplyResult:
    """Apply the chosen release to the files in `folder` through beets' import pipeline.

    With `musicbrainz_release_id`, the files then take that release's MusicBrainz IDs in place of
    the other source's. The pairing is checked before beets writes anything. With
    `extra_recordings`, the result also carries the release to add to Lidarr as its own (ADR
    0004), built from the same source data as the tags.
    """
    if extra_recordings is not None and (source == "MusicBrainz" or musicbrainz_release_id):
        raise TaggingError("only a release with no MusicBrainz equivalent can be its own release")
    from beets import config
    from beets.importer import Action, DuplicateAction, ImportSession
    from beets.library import Library
    from beets.metadata_plugins import album_for_id

    musicbrainz = None
    paired: dict[bytes, Any] = {}
    chosen: list[Any] = []
    if musicbrainz_release_id:
        if source == "MusicBrainz":
            raise TaggingError("a MusicBrainz release already has MusicBrainz IDs")
        progress("reading the MusicBrainz release")
        musicbrainz = album_for_id(musicbrainz_release_id, "MusicBrainz")
        if musicbrainz is None:
            raise TaggingError(f"MusicBrainz has no release {musicbrainz_release_id}")

    class ChosenSession(ImportSession):
        """Answers beets' prompts with the choice made in the browser."""

        def should_resume(self, path: Any) -> bool:
            return False

        def choose_match(self, task: Any) -> Any:
            for match in task.candidates:
                if match.info.data_source == source and str(match.info.album_id) == album_id:
                    if musicbrainz is not None:
                        paired.update(_pair_tracks(match, musicbrainz))
                    chosen.append(match.info)
                    progress("applying metadata and running plugins")
                    return match
            found = [f"{m.info.data_source} {m.info.album_id}" for m in task.candidates]
            raise TaggingError(
                f"{source} release {album_id} wasn't found again (found: {found or 'nothing'})"
            )

        def choose_item(self, task: Any) -> Any:
            return Action.SKIP

        def get_duplicate_action(self, task: Any, found: Any) -> Any:
            # The library is empty and thrown away, so there are never real duplicates.
            return DuplicateAction.KEEP

    paths = _audio_paths(folder)
    before = {p.name for p in Path(folder).iterdir()}
    scratch = tempfile.mkdtemp(prefix="downbeet-beets-")
    config["import"]["search_ids"].set([album_id])
    progress("looking the release up again")
    try:
        lib = Library(str(Path(scratch) / "library.db"), directory=str(Path(folder).parent))
        ChosenSession(lib, None, [os.fsencode(folder)]).run()
        album = lib.albums().get()
        items = list(album.items()) if album is not None else []
        if album is None or len(items) != len(paths):
            raise TaggingError("beets didn't import every file in the folder")
        source_tag = None
        if musicbrainz is not None:
            progress("writing the MusicBrainz IDs")
            source_tag = _write_musicbrainz_ids(items, musicbrainz, paired, source, album_id)
        native = source == "MusicBrainz"
        result = ApplyResult(
            folder=folder,
            source=source,
            album_id=album_id,
            album=album.album,
            albumartist=album.albumartist,
            mb_albumid=musicbrainz.album_id if musicbrainz else album.mb_albumid,
            genres=list(album.get("genres") or []),
            artpath=os.fsdecode(album.artpath) if album.artpath else None,
            source_album_id=str(album.mb_albumid),
            source_release_tag=source_tag,
        )
        if musicbrainz is not None:
            result.musicbrainz_release_id = musicbrainz.album_id
            result.musicbrainz_release_group_id = musicbrainz.releasegroup_id
            result.musicbrainz_artist_id = musicbrainz.artist_id
        elif native:
            result.musicbrainz_release_id = album.mb_albumid
            result.musicbrainz_release_group_id = album.mb_releasegroupid or None
            result.musicbrainz_artist_id = album.mb_albumartistid or None
        if extra_recordings is not None and chosen:
            progress("building the release to add to Lidarr")
            result.extra_release = build_release(_source_album(source, chosen[0]), extra_recordings)
    finally:
        config["import"]["search_ids"].set([])
        shutil.rmtree(scratch, ignore_errors=True)
    result.new_files = sorted({p.name for p in Path(folder).iterdir()} - before)
    return result
