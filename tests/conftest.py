from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from mopidy.testing import DummyServer

from mopidy_local.actor import LocalBackend
from mopidy_local.library import LocalLibraryProvider
from tests import path_to_data_dir

if TYPE_CHECKING:
    from collections.abc import Generator

    from mopidy.backend import BackendProxy
    from mopidy.core import (
        CoreProxy,
        PlaybackControllerProxy,
        TracklistControllerProxy,
    )
    from mopidy.models import TlTrack, Track
    from mopidy.types import Uri

    from tests import AddToTracklist


@pytest.fixture
def config() -> dict[str, Any]:
    return {
        "local": {
            "media_dir": path_to_data_dir(""),
            "directories": [],
            "timeout": 10,
            "use_artist_sortname": False,
            "album_art_files": [],
        },
    }


@pytest.fixture
def server(config: dict[str, Any]) -> Generator[DummyServer[BackendProxy]]:
    with DummyServer(config=config, backend=LocalBackend) as server:
        yield server


@pytest.fixture
def backend(server: DummyServer[BackendProxy]) -> BackendProxy:
    return server.backend


@pytest.fixture
def core(server: DummyServer[BackendProxy]) -> CoreProxy:
    return server.core


@pytest.fixture
def playback(core: CoreProxy) -> PlaybackControllerProxy:
    return core.playback


@pytest.fixture
def tracklist(core: CoreProxy) -> TracklistControllerProxy:
    return core.tracklist


@pytest.fixture
def add_to_tracklist(
    monkeypatch: pytest.MonkeyPatch, tracklist: TracklistControllerProxy
) -> AddToTracklist:
    """Put tracks in a fake library, and add them to the tracklist by URI."""
    library: dict[Uri, Track] = {}
    monkeypatch.setattr(
        LocalLibraryProvider,
        "lookup",
        lambda _self, uri: [library[uri]] if uri in library else [],
    )

    def add(*tracks: Track, at_position: int | None = None) -> list[TlTrack]:
        library.update({track.uri: track for track in tracks})
        return tracklist.add(
            uris=[track.uri for track in tracks],
            at_position=at_position,
        ).get()

    return add
