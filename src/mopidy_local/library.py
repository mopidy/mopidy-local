import logging
import operator
import sqlite3
from collections.abc import Mapping

import uritools
from mopidy import backend, models
from mopidy.models import ModelType, Ref, SearchResult
from mopidy.types import Uri

from . import Extension, schema

logger = logging.getLogger(__name__)


def directory_uri(base: Mapping[str, object] | None = None, /, **query: object) -> Uri:
    # Like `dict()`, keywords override keys of the same name in `base`.
    fields = {**(base or {}), **query}
    # `uricompose()` accepts a query as an iterable of key/value pairs, which,
    # unlike a mapping, doesn't require an invariant `str | bytes` key type.
    return Uri(uritools.uricompose("local", None, "directory", list(fields.items())))


def date_ref(date):
    return Ref.directory(uri=directory_uri(date=date), name=date)


def genre_ref(genre):
    return Ref.directory(uri=directory_uri(genre=genre), name=genre)


class LocalLibraryProvider(backend.LibraryProvider):
    ROOT_DIRECTORY_URI = Uri("local:directory")

    root_directory = models.Ref.directory(uri=ROOT_DIRECTORY_URI, name="Local media")

    def __init__(self, backend, config):
        super().__init__(backend)
        self._config = ext_config = config[Extension.ext_name]
        self._data_dir = Extension.get_data_dir(config)
        self._directories = []
        for line in ext_config["directories"]:
            name, uri = line.rsplit(None, 1)
            ref = Ref.directory(uri=Uri(uri), name=name)
            self._directories.append(ref)
        self._dbpath = self._data_dir / "library.db"
        self._connection = None

    def load(self):
        with self._connect() as connection:
            version = schema.load(connection)
            logger.debug("Using SQLite database schema v%s", version)
            return schema.count_tracks(connection)

    def lookup(self, uri):
        try:
            if uri.startswith("local:album"):
                return list(schema.lookup(self._connect(), ModelType.ALBUM, uri))
            if uri.startswith("local:artist"):
                return list(schema.lookup(self._connect(), ModelType.ARTIST, uri))
            if uri.startswith("local:track"):
                return list(schema.lookup(self._connect(), ModelType.TRACK, uri))
            msg = "Invalid lookup URI"
            raise ValueError(msg)  # noqa: TRY301
        except Exception as e:
            logger.error("Lookup error for %s: %s", uri, e)
            return []

    def browse(self, uri):
        try:
            if uri == self.ROOT_DIRECTORY_URI:
                return self._directories
            if uri.startswith("local:directory"):
                return self._browse_directory(uri)
            if uri.startswith("local:artist"):
                return self._browse_artist(uri)
            if uri.startswith("local:album"):
                return self._browse_album(uri)
            msg = "Invalid browse URI"
            raise ValueError(msg)  # noqa: TRY301
        except Exception as e:
            logger.error("Error browsing %s: %s", uri, e)
            return []

    def search(
        self,
        query=None,
        uris=None,
        exact=False,  # noqa: FBT002
        *,
        limit=100,
        offset=0,
    ):
        limit = self._config["max_search_results"]
        q = []
        for field, values in query.items() if query else []:
            q.extend((field, value) for value in values)
        filters = [f for uri in uris or [] for f in self._filters(uri) if f]
        with self._connect() as c:
            tracks = schema.search_tracks(c, q, limit, offset, exact, filters)
        uri = Uri(uritools.uricompose("local", path="search", query=q))
        return SearchResult(uri=uri, tracks=tuple(tracks))

    def get_images(self, uris):
        images = {}
        with self._connect() as c:
            for uri in uris:
                if uri.startswith("local:album"):
                    images[uri] = schema.get_album_images(c, uri)
                elif uri.startswith("local:track"):
                    images[uri] = schema.get_track_images(c, uri)
        return images

    def get_distinct(self, field, query=None):
        q = []
        for key, values in query.items() if query else []:
            q.extend((key, value) for value in values)
        # Gracefully handle both old and new field values for this API.
        compat_field = {"track": "track_name"}.get(field, field)
        return set(schema.list_distinct(self._connect(), compat_field, q))

    def close(self):
        if self._connection:
            self._connection.close()
            self._connection = None

    def _connect(self):
        if not self._connection:
            self._connection = sqlite3.connect(
                self._dbpath,
                factory=schema.Connection,
                timeout=self._config["timeout"],
                check_same_thread=False,
            )
        return self._connection

    def _browse_album(self, uri, order=("disc_no", "track_no", "name")):
        return schema.browse(self._connect(), ModelType.TRACK, order, album=uri)

    def _browse_artist(self, uri, order=("type", "name COLLATE NOCASE")):
        with self._connect() as c:
            albums = schema.browse(c, ModelType.ALBUM, order, albumartist=uri)
            refs = schema.browse(c, order=order, artist=uri)
        album_uris, tracks = {ref.uri for ref in albums}, []
        for ref in refs:
            if ref.type == ModelType.ALBUM and ref.uri not in album_uris:
                albums.append(
                    Ref.directory(
                        uri=directory_uri(
                            type=ModelType.TRACK,
                            album=ref.uri,
                            artist=uri,
                        ),
                        name=ref.name,
                    ),
                )
            elif ref.type == ModelType.TRACK:
                tracks.append(ref)
            else:
                logger.debug("Skipped SQLite browse result %s", ref.uri)
        albums.sort(key=operator.attrgetter("name"))
        return albums + tracks

    def _browse_directory(self, uri, order=("type", "name COLLATE NOCASE")):
        query = dict(uritools.urisplit(uri).getquerylist())
        type_ = query.pop("type", None)
        role = query.pop("role", None)

        # TODO: handle these in schema (generically)?
        if type_ == "date":
            format_ = query.get("format") or "%Y-%m-%d"
            return list(map(date_ref, schema.dates(self._connect(), format=format_)))
        if type_ == "genre":
            return list(map(genre_ref, schema.list_distinct(self._connect(), "genre")))

        # Fix #38: keep sort order of album tracks; this also applies
        # to composers and performers
        if type_ == ModelType.TRACK and "album" in query:
            order = ("disc_no", "track_no", "name")
        if type_ == ModelType.ARTIST and self._config["use_artist_sortname"]:
            order = ("coalesce(sortname, name) COLLATE NOCASE",)
        roles = role or ("artist", "albumartist")  # TODO: re-think 'roles'...

        refs = []
        for ref in schema.browse(self._connect(), type_, order, role=roles, **query):
            if ref.type == ModelType.TRACK or (not query and not role):
                refs.append(ref)
            elif ref.type == ModelType.ALBUM:
                refs.append(
                    Ref.directory(
                        uri=directory_uri(query, type=ModelType.TRACK, album=ref.uri),
                        name=ref.name,
                    ),
                )
            elif ref.type == ModelType.ARTIST:
                refs.append(
                    Ref.directory(
                        uri=directory_uri({**query, role or "artist": ref.uri}),
                        name=ref.name,
                    ),
                )
            else:
                logger.warning("Unexpected SQLite browse result: %r", ref)
        return refs

    def _filters(self, uri):
        if uri.startswith("local:directory"):
            return [dict(uritools.urisplit(uri).getquerylist())]
        if uri.startswith("local:artist"):
            return [{"artist": uri}, {"albumartist": uri}]
        if uri.startswith("local:album"):
            return [{"album": uri}]
        return []
