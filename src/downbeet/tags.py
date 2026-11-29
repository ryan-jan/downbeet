"""Custom tags Downbeet writes beside beets' own, readable without beets."""

from pathlib import Path

import mediafile

# Sources whose release ID Downbeet keeps in a tag of its own when the files get MusicBrainz IDs.
SOURCES_WITH_TAGS = ("Discogs",)


def source_release_field(source: str) -> str:
    """Registers the tag keeping `source`'s release ID, such as DISCOGS_RELEASE_ID, on MediaFile.

    Returns the attribute name to read or write it by.
    """
    tag = f"{source.upper()}_RELEASE_ID"
    name = tag.lower()
    if name not in mediafile.MediaFile.__dict__:
        mediafile.MediaFile.add_field(
            name,
            mediafile.MediaField(
                mediafile.MP3DescStorageStyle(tag),
                mediafile.MP4StorageStyle(f"----:com.apple.iTunes:{tag}"),
                mediafile.StorageStyle(tag),
                mediafile.ASFStorageStyle(tag),
            ),
        )
    return name


def _text(value: object) -> str | None:
    return (value.strip() or None) if isinstance(value, str) else None


def read_release_tags(path: Path) -> tuple[str | None, str | None]:
    """A file's release tag (MUSICBRAINZ_ALBUMID), and another source's release ID if it keeps one.

    Raises OSError or mediafile.UnreadableFileError for a file that can't be read.
    """
    tags = mediafile.MediaFile(path)
    source_id = None
    for source in SOURCES_WITH_TAGS:
        source_id = source_id or _text(getattr(tags, source_release_field(source)))
    return _text(tags.mb_albumid), source_id
