import shutil
from pathlib import Path, PurePosixPath

import pytest

from downbeet.folders import InvalidFolder, album_files, album_folder_of, check_folder
from downbeet.library import album_folder
from downbeet.lidarr import TrackFile

AUDIO = Path(__file__).parent / "fixtures" / "audio" / "silence.flac"


def audio(*paths: Path) -> None:
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(AUDIO, path)


@pytest.fixture
def album(tmp_path: Path) -> Path:
    return tmp_path / "Portishead" / "Roseland NYC Live"


def names(album: Path) -> list[str]:
    return [str(p.relative_to(album)) for p in album_files(album)]


def test_a_flat_album(album: Path) -> None:
    audio(album / "02.flac", album / "01.flac")
    (album / "cover.jpg").write_bytes(b"jpeg")

    assert names(album) == ["01.flac", "02.flac"]


def test_disc_folders_are_part_of_the_album(album: Path) -> None:
    audio(album / "CD2" / "01.flac", album / "CD1" / "01.flac", album / "CD1" / "02.flac")
    # beets' own grouping gives up on discs when the album folder has files of its own.
    (album / "cover.jpg").write_bytes(b"jpeg")
    (album / ".hidden").mkdir()
    audio(album / ".hidden" / "01.flac")

    assert names(album) == ["CD1/01.flac", "CD1/02.flac", "CD2/01.flac"]
    assert check_folder(str(album), [album.parent]) == str(album.resolve())


@pytest.mark.parametrize(
    "nested",
    ["Bonus/01.flac", "Greatest Hits CD1/01.flac", "CD1/Extras/01.flac"],
    ids=["other-folder", "disc-marker-not-first", "too-deep"],
)
def test_audio_anywhere_else_is_refused(album: Path, nested: str) -> None:
    audio(album / "CD1" / "01.flac", album / nested)

    with pytest.raises(InvalidFolder, match="isn't a disc folder"):
        album_files(album)


def test_an_album_with_no_audio_is_refused(album: Path) -> None:
    (album / "CD1").mkdir(parents=True)

    with pytest.raises(InvalidFolder, match="no audio files"):
        check_folder(str(album), [album.parent])


@pytest.mark.parametrize(
    ("folder", "expected"),
    [
        ("/music/Portishead/Dummy/CD1", "/music/Portishead/Dummy"),
        ("/music/Portishead/Dummy/Disc 2 - Live", "/music/Portishead/Dummy"),
        ("/music/Portishead/Dummy", "/music/Portishead/Dummy"),
        ("/music/Portishead/Greatest Hits CD1", "/music/Portishead/Greatest Hits CD1"),
    ],
)
def test_album_folder_of(folder: str, expected: str) -> None:
    assert album_folder_of(PurePosixPath(folder)) == PurePosixPath(expected)


def test_the_library_finds_the_album_folder_above_disc_folders() -> None:
    def files(*paths: str) -> list[TrackFile]:
        return [TrackFile(id=n, path=p) for n, p in enumerate(paths)]

    both = files("/music/A/Dummy/CD1/01.flac", "/music/A/Dummy/CD2/01.flac")
    one = files("/music/A/Dummy/CD1/01.flac", "/music/A/Dummy/CD1/02.flac")

    assert album_folder(both) == "/music/A/Dummy"
    assert album_folder(one) == "/music/A/Dummy"
