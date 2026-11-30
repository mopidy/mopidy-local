from __future__ import annotations

import logging
import pathlib
from unittest.mock import Mock

import pytest
from mopidy.media import EmbeddedImage, MediaInfo, MediaReader, MediaReaderError
from mopidy.models import Track
from mopidy.types import DurationMs, Uri

from mopidy_local import commands, translator
from mopidy_local.storage import LocalStorageProvider

MEDIA_DIR = pathlib.Path("/media")
FILE_PATH = MEDIA_DIR / "artist" / "song.mp3"
FILE_URI = Uri(FILE_PATH.as_uri())
LOCAL_URI = translator.path_to_local_track_uri(FILE_PATH, MEDIA_DIR)
MTIME = 1234


@pytest.fixture
def media_reader() -> Mock:
    return Mock(spec=MediaReader)


@pytest.fixture
def library() -> Mock:
    library = Mock(spec=LocalStorageProvider)
    library.flush.return_value = True
    return library


def scan_metadata(media_reader: Mock, library: Mock) -> None:
    commands._scan_metadata(
        media_reader=media_reader,
        media_dir=MEDIA_DIR,
        file_mtimes={FILE_PATH: MTIME},
        files={FILE_PATH},
        library=library,
        flush_threshold=100,
        tracks_limit=None,
    )


def media_info(
    *,
    playable: bool = True,
    length: int | None = 3000,
    images: tuple[EmbeddedImage, ...] = (),
) -> MediaInfo:
    return MediaInfo(
        track=Track(
            uri=FILE_URI,
            name="Song",
            length=DurationMs(length) if length is not None else None,
        ),
        playable=playable,
        seekable=True,
        images=images,
    )


def test_scan_metadata_adds_the_track_with_its_embedded_images(
    media_reader: Mock, library: Mock
) -> None:
    images = (EmbeddedImage(data=b"image"),)
    media_reader.read_media_info.return_value = media_info(images=images)

    scan_metadata(media_reader, library)

    media_reader.read_media_info.assert_called_once_with(FILE_URI)
    library.add.assert_called_once_with(
        Track(
            uri=LOCAL_URI,
            name="Song",
            length=DurationMs(3000),
            last_modified=MTIME,
        ),
        images,
    )


@pytest.mark.parametrize(
    ("info", "message"),
    [
        pytest.param(
            media_info(playable=False),
            "No audio found in file",
            id="not-playable",
        ),
        pytest.param(
            media_info(length=None),
            "No duration information found in file",
            id="no-duration",
        ),
        pytest.param(
            media_info(length=commands.MIN_DURATION_MS - 1),
            f"Track shorter than {commands.MIN_DURATION_MS}ms",
            id="too-short",
        ),
    ],
)
def test_scan_metadata_skips_files_without_usable_audio(
    media_reader: Mock,
    library: Mock,
    caplog: pytest.LogCaptureFixture,
    info: MediaInfo,
    message: str,
) -> None:
    media_reader.read_media_info.return_value = info

    scan_metadata(media_reader, library)

    library.add.assert_not_called()
    assert f"Failed scanning {FILE_URI}: {message}" in caplog.text


def test_scan_metadata_logs_a_warning_on_reader_errors(
    media_reader: Mock, library: Mock, caplog: pytest.LogCaptureFixture
) -> None:
    media_reader.read_media_info.side_effect = MediaReaderError("Bad file")

    scan_metadata(media_reader, library)

    library.add.assert_not_called()
    [record] = [r for r in caplog.records if r.name == commands.__name__]
    assert record.levelno == logging.WARNING
    assert record.getMessage() == f"Failed scanning {FILE_URI}: Bad file"
    assert record.exc_info is None


def test_scan_metadata_logs_a_traceback_on_unexpected_errors(
    media_reader: Mock, library: Mock, caplog: pytest.LogCaptureFixture
) -> None:
    media_reader.read_media_info.side_effect = ValueError("Bug")

    scan_metadata(media_reader, library)

    library.add.assert_not_called()
    [record] = [r for r in caplog.records if r.name == commands.__name__]
    assert record.levelno == logging.ERROR
    assert record.getMessage() == f"Unexpected error while scanning {FILE_URI}"
    assert record.exc_info is not None


def test_scan_metadata_continues_after_errors(
    media_reader: Mock, library: Mock
) -> None:
    other_path = MEDIA_DIR / "other.mp3"
    media_reader.read_media_info.side_effect = [
        MediaReaderError("Bad file"),
        media_info(),
    ]

    commands._scan_metadata(
        media_reader=media_reader,
        media_dir=MEDIA_DIR,
        file_mtimes={FILE_PATH: MTIME, other_path: MTIME},
        files={FILE_PATH, other_path},
        library=library,
        flush_threshold=100,
        tracks_limit=None,
    )

    assert library.add.call_count == 1
