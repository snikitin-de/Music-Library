"""Persistent listen counts and measured playback time for the report."""

from contextlib import closing, contextmanager
from pathlib import Path, PureWindowsPath
import sqlite3

from find_duplicates import transliterate_russian


LISTENING_DB = "listening-stats.db"
DAY_MS = 86_400_000
MAX_TIMESTAMP_MS = 8_640_000_000_000_000
MAX_WEEKS_PER_REQUEST = 5


def path_key(path: str) -> str:
    return str(PureWindowsPath(path)).lower()


def _confirmed_artist_aliases(credits, current_tracks):
    first_credit = {}
    aliases = {}
    current_names = {}

    def canonical(credit):
        while credit in aliases:
            credit = aliases[credit]
        return credit

    for file_key, title, artist in credits:
        title, artist = title.strip(), artist.strip()
        if not title or not artist:
            continue
        credit = artist.casefold()
        title_key = title.casefold()
        transliterated = transliterate_russian(credit)
        recording = (file_key, title_key, transliterated)
        first = first_credit.setdefault(recording, credit)
        # The current report can confirm a spelling even for a file played only once.
        current_title, current_artist = current_tracks.get(file_key, ("", ""))
        if current_title.casefold() == title_key and transliterate_russian(current_artist) == transliterated:
            first = current_artist.casefold()
            current_names.setdefault(first, current_artist)
        previous = canonical(first)
        current = canonical(credit)
        if previous != current:
            aliases[current] = previous
    names = {}
    for credit, name in current_names.items():
        names.setdefault(canonical(credit), name)
    return {credit: canonical(credit) for credit in aliases}, names


class ReportListeningStore:
    def __init__(self, directory: Path):
        self.path = directory / LISTENING_DB

    @contextmanager
    def _connection(self, legacy_history=None):
        with closing(sqlite3.connect(self.path)) as db, db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS listens (
                        played_at INTEGER, path_key TEXT, path TEXT, title TEXT, artist TEXT,
                        PRIMARY KEY (played_at, path_key)
                    ) WITHOUT ROWID;
                    CREATE TABLE IF NOT EXISTS playback_time (
                        id TEXT PRIMARY KEY, started_at INTEGER, ended_at INTEGER
                    ) WITHOUT ROWID;
                    CREATE INDEX IF NOT EXISTS playback_time_start ON playback_time (started_at);
                """)
                if legacy_history is not None:
                    self._insert_listens(db, legacy_history)
            if version < 2:
                db.execute("CREATE INDEX IF NOT EXISTS listens_credits ON listens (path_key, title, artist)")
                if version or legacy_history is not None:
                    db.execute("PRAGMA user_version = 2")
            yield db

    @staticmethod
    def _insert_listens(db, entries):
        db.executemany(
            "INSERT OR IGNORE INTO listens VALUES (?, ?, ?, ?, ?)",
            ((entry["playedAt"], path_key(entry["path"]), entry["path"],
              entry.get("title", ""), entry.get("artist", "")) for entry in entries),
        )

    @contextmanager
    def record_listens(self, legacy_history, entries):
        with self._connection(legacy_history) as db:
            self._insert_listens(db, entries)
            yield

    @contextmanager
    def rename_path(self, source: str, destination: str):
        if not self.path.exists():
            yield
            return
        old_key, new_key = path_key(source), path_key(destination)
        with self._connection() as db:
            if old_key == new_key:
                db.execute("UPDATE listens SET path = ? WHERE path_key = ?", (destination, old_key))
            else:
                db.execute(
                    "INSERT OR IGNORE INTO listens (played_at, path_key, path, title, artist) "
                    "SELECT played_at, ?, ?, title, artist FROM listens WHERE path_key = ?",
                    (new_key, destination, old_key),
                )
                db.execute("DELETE FROM listens WHERE path_key = ?", (old_key,))
            yield

    def record_time(self, event_id: str, started_at: int, ended_at: int):
        if not 0 < ended_at - started_at <= DAY_MS:
            raise RuntimeError("Неверный интервал воспроизведения.")
        with self._connection() as db:
            db.execute("INSERT OR IGNORE INTO playback_time VALUES (?, ?, ?)", (event_id, started_at, ended_at))

    def summarize(self, legacy_history, start: int, end: int, current_tracks=None):
        if not 0 <= start < end <= MAX_TIMESTAMP_MS or end - start > 32 * DAY_MS:
            raise RuntimeError("Неверный период статистики.")
        with self._connection(legacy_history) as db:
            aliases, names = self._archive_artist_credits(db, current_tracks)
            return self._period_summary(db, start, end, aliases, names)

    def summarize_weeks(self, legacy_history, boundaries: list[int], current_tracks=None):
        if (not 2 <= len(boundaries) <= MAX_WEEKS_PER_REQUEST + 1
                or not 0 <= boundaries[0] < boundaries[-1] <= MAX_TIMESTAMP_MS):
            raise RuntimeError("Неверные даты недельной статистики.")
        ranges = list(zip(boundaries, boundaries[1:]))
        if any(not (0 < end - start <= 8 * DAY_MS and (start == 0 or end - start >= 6 * DAY_MS))
               for start, end in ranges):
            raise RuntimeError("Неверные даты недельной статистики.")
        with self._connection(legacy_history) as db:
            aliases, names = self._archive_artist_credits(db, current_tracks)
            weeks = [
                {"start": start, "end": end, **self._period_summary(db, start, end, aliases, names)}
                for start, end in ranges
            ]
            has_older = db.execute(
                "SELECT EXISTS (SELECT 1 FROM listens WHERE played_at < ?) "
                "OR EXISTS (SELECT 1 FROM playback_time WHERE started_at < ?)",
                (boundaries[0], boundaries[0]),
            ).fetchone()[0]
        return {"weeks": weeks, "hasOlder": bool(has_older)}

    @staticmethod
    def _archive_artist_credits(db, current_tracks):
        credits = db.execute(
            "SELECT DISTINCT path_key, title, artist FROM listens WHERE title <> '' AND artist <> ''"
        )
        return _confirmed_artist_aliases(credits, current_tracks or {})

    @staticmethod
    def _period_summary(db, start, end, aliases, current_names):
        entries = db.execute(
            "SELECT path_key, path, title, artist FROM listens WHERE played_at >= ? AND played_at < ? "
            "ORDER BY played_at DESC, path_key", (start, end)
        ).fetchall()
        listened_ms = db.execute(
            "SELECT SUM(MIN(ended_at, ?) - MAX(started_at, ?)) FROM playback_time "
            "WHERE started_at > ? AND started_at < ? AND ended_at > ?",
            (end, start, start - DAY_MS, end, start),
        ).fetchone()[0]

        listens = [(file_key, path, title.strip(), artist.strip()) for file_key, path, title, artist in entries]
        artists = {}
        tracks = {}
        for file_key, path, title, artist in listens:
            credit = artist.casefold()
            artist_key = aliases.get(credit, credit)
            artist = current_names.get(artist_key, artist)
            if artist:
                row = artists.setdefault(artist_key, {"name": artist, "path": path, "plays": 0})
                row["plays"] += 1
            track_key = (title.casefold(), artist_key) if title and artist else file_key
            row = tracks.setdefault(track_key, {
                "title": title or PureWindowsPath(path).stem,
                "artist": artist, "path": path, "plays": 0,
            })
            row["plays"] += 1
        return {
            "plays": len(listens),
            "listenedMs": listened_ms,
            "artists": sorted(artists.values(), key=lambda row: (-row["plays"], row["name"].casefold()))[:5],
            "tracks": sorted(tracks.values(), key=lambda row: (-row["plays"], row["title"].casefold(), row["artist"].casefold()))[:5],
        }
