from pathlib import Path

import pytest

from downbeet.lidarr import PathMapper


@pytest.fixture
def mapper() -> PathMapper:
    return PathMapper({"/data/media/music": "/music", "/data/media/music/flac": "/flac"})


@pytest.mark.parametrize(
    ("lidarr", "local"),
    [
        ("/data/media/music/Portishead/01.flac", "/music/Portishead/01.flac"),
        ("/data/media/music", "/music"),
        ("/data/media/music/flac/Dummy/01.flac", "/flac/Dummy/01.flac"),
        # A sibling that only shares a string prefix isn't inside the mapping.
        ("/data/media/music2/x.flac", "/data/media/music2/x.flac"),
        ("/elsewhere/x.flac", "/elsewhere/x.flac"),
    ],
)
def test_to_local(mapper: PathMapper, lidarr: str, local: str) -> None:
    assert mapper.to_local(lidarr) == Path(local)


@pytest.mark.parametrize(
    ("local", "lidarr"),
    [
        ("/music/Portishead/01.flac", "/data/media/music/Portishead/01.flac"),
        ("/flac/Dummy/01.flac", "/data/media/music/flac/Dummy/01.flac"),
        ("/other/x.flac", "/other/x.flac"),
    ],
)
def test_to_lidarr(mapper: PathMapper, local: str, lidarr: str) -> None:
    assert mapper.to_lidarr(Path(local)) == lidarr


def test_no_mappings_is_the_identity() -> None:
    assert PathMapper({}).to_local("/music/a.flac") == Path("/music/a.flac")


def test_knows_which_paths_lidarr_can_see() -> None:
    mapper = PathMapper({"/data/music": "/music"})

    assert mapper.visible_to_lidarr("/music/Portishead/Dummy")
    assert not mapper.visible_to_lidarr("/incoming/Dummy")
    assert PathMapper({}).visible_to_lidarr("/anywhere")
