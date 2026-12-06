import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from report_user_state import ReportUserState


NOVEMBER = 1793491200000
DECEMBER = 1796083200000
JANUARY = 1798761600000


class ListeningStatsTests(unittest.TestCase):
    def test_archived_alias_evidence_applies_even_when_the_proof_is_outside_the_week(self):
        week = DECEMBER + 7 * 86_400_000
        with tempfile.TemporaryDirectory() as directory:
            state = ReportUserState(Path(directory))
            for path, title, artist, when in (
                ("moved.flac", "Отпускаю", "MakSim", DECEMBER),
                ("moved.flac", "Отпускаю", "МакSим", week),
                ("other.flac", "Сон", "MakSim", week + 1),
            ):
                state.update({"action": "listen", "entry": {
                    "path": path, "title": title, "artist": artist, "playedAt": when,
                }})
            summary = state.listening_weeks([week, week + 7 * 86_400_000])["weeks"][0]
            self.assertEqual([artist["plays"] for artist in summary["artists"]], [2])

    def test_failed_player_write_does_not_count_rejected_import(self):
        with tempfile.TemporaryDirectory() as directory:
            state = ReportUserState(Path(directory))
            entry = {"path": "song.flac", "title": "Песня", "artist": "Группа", "playedAt": DECEMBER}
            with patch("report_user_state._write", side_effect=OSError("Disk unavailable")):
                with self.assertRaises(OSError):
                    state.update({"action": "import", "backup": {"version": 1, "playlists": [], "history": [entry]}})
            self.assertEqual(state.read()["history"], [])
            self.assertEqual(state.listening_summary(DECEMBER, JANUARY)["plays"], 0)

    def test_weekly_summaries_cross_months_without_double_counting_activity(self):
        monday = DECEMBER - 86_400_000
        next_monday = monday + 7 * 86_400_000
        previous_monday = monday - 7 * 86_400_000
        with tempfile.TemporaryDirectory() as directory:
            state = ReportUserState(Path(directory))
            for when in (previous_monday - 1, monday - 1, monday, DECEMBER, next_monday):
                state.update({"action": "listen", "entry": {
                    "path": "song.flac", "title": "Песня", "artist": "Группа", "playedAt": when,
                }})
            state.update({"action": "listening-time", "id": "boundary",
                          "startedAt": monday - 10_000, "endedAt": monday + 25_000})

            result = state.listening_weeks([previous_monday, monday, next_monday])
            self.assertEqual([(week["start"], week["plays"], week["listenedMs"]) for week in result["weeks"]],
                             [(previous_monday, 1, 10_000), (monday, 2, 25_000)])
            self.assertEqual(result["weeks"][-1]["tracks"][0]["plays"], 2)
            self.assertTrue(result["hasOlder"])
            with self.assertRaises(RuntimeError):
                state.listening_weeks([monday, monday])

    @unittest.skipUnless(shutil.which("node"), "Node.js is needed for the calendar week test")
    def test_calendar_weeks_begin_on_monday_and_belong_to_the_month_of_their_sunday(self):
        from report_listening_weeks import LISTENING_WEEKS_JS

        result = subprocess.run(
            [shutil.which("node"), "-"], input=LISTENING_WEEKS_JS + r"""
const assert = require('node:assert/strict');
const sunday = new Date(2026, 11, 6, 23, 45);
const monday = listeningWeekStart(sunday);
assert.equal(monday.getTime(), new Date(2026, 10, 30).getTime());
assert.equal(listeningWeekOffset(monday, 1).getTime(), new Date(2026, 11, 7).getTime());
assert.equal(listeningWeekStart(new Date(2026, 11, 7, 0, 1)).getTime(), new Date(2026, 11, 7).getTime());

const dec = new Date(2026, 11, 1);
const nextMonday = new Date(2026, 11, 7);
assert.deepEqual(listeningArchiveBoundaries(dec, monday), [], 'The active week is not in the archive');
assert.deepEqual(listeningArchiveBoundaries(dec, nextMonday), [monday.getTime(), nextMonday.getTime()]);
const nov = new Date(2026, 10, 1);
assert.deepEqual(listeningArchiveBoundaries(nov, nextMonday), [
  new Date(2026, 9, 26), new Date(2026, 10, 2), new Date(2026, 10, 9),
  new Date(2026, 10, 16), new Date(2026, 10, 23), monday,
].map(date => date.getTime()));
assert.deepEqual(listeningArchiveBoundaries(new Date(2027, 0, 1), new Date(2027, 0, 4)), [
  new Date(2026, 11, 28).getTime(), new Date(2027, 0, 4).getTime(),
]);
""", capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("node"), "Node.js is needed for the browser clock test")
    def test_playback_clock_excludes_pauses_buffering_and_seek_gaps(self):
        from report_listening_page import LISTENING_CLOCK_JS

        result = subprocess.run(
            [shutil.which("node"), "-"], input=LISTENING_CLOCK_JS + r"""
const assert = require('node:assert/strict');
const audio = new EventTarget();
const intervals = [];
let now = 1000;
audio.readyState = 4;
new ReportListeningClock(audio, interval => intervals.push(interval), () => now);
function event(name, time) {
  now = time;
  audio.dispatchEvent(new Event(name));
}
event('playing', 1000);
event('waiting', 4000);
event('timeupdate', 7000);
event('playing', 10000);
event('seeking', 12000);
event('seeked', 20000);
event('pause', 22000);
assert.deepEqual(intervals.map(({startedAt, endedAt}) => [startedAt, endedAt]),
  [[1000, 4000], [10000, 12000], [20000, 22000]]);
assert.equal(new Set(intervals.map(row => row.id)).size, 3);
""", capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_month_keeps_legacy_and_imported_plays_beyond_recent_history(self):
        def listen(path, title, artist, when):
            return {"path": path, "title": title, "artist": artist, "playedAt": when}

        with tempfile.TemporaryDirectory() as directory:
            state = ReportUserState(Path(directory))
            original = listen("D:/Music/old.flac", "Север", "Группа", NOVEMBER)
            state.library_file.write_text(json.dumps({
                "version": 1, "playlistsRevision": 0, "playlists": [], "history": [original],
            }), encoding="utf-8")
            imported = [
                {**original, "path": "d:/music/OLD.flac"},
                listen("D:/Music/new.flac", "Север", "Группа", NOVEMBER + 10),
                listen("D:/Music/other.flac", "Север", "Другая группа", NOVEMBER + 20),
                listen("D:/Music/october.flac", "Октябрь", "Группа", NOVEMBER - 1),
                *(listen("D:/Music/december.flac", "Декабрь", "Группа", DECEMBER + i) for i in range(205)),
            ]
            backup = {"version": 1, "playlists": [], "history": imported}
            state.update({"action": "import", "backup": backup})
            state.update({"action": "import", "backup": backup})
            self.assertEqual(len(state.read()["history"]), 200)

            november = state.listening_summary(NOVEMBER, DECEMBER)
            self.assertEqual(november["plays"], 3)
            self.assertIsNone(november["listenedMs"])
            self.assertEqual([(row["title"], row["artist"], row["plays"]) for row in november["tracks"]],
                             [("Север", "Группа", 2), ("Север", "Другая группа", 1)])
            self.assertEqual([(row["name"], row["plays"]) for row in november["artists"]],
                             [("Группа", 2), ("Другая группа", 1)])
            self.assertEqual(ReportUserState(Path(directory)).listening_summary(DECEMBER, JANUARY)["plays"], 205)

    def test_shared_file_confirms_transliterated_credit_without_merging_unrelated_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            state = ReportUserState(Path(directory))
            entries = [
                ("D:/Music/release.flac", "Отпускаю", "MakSim"),
                ("d:/MUSIC/RELEASE.flac", "Отпускаю", "МакSим"),
                ("D:/Music/another.flac", "Сон", "MakSim"),
                ("D:/Music/other-artist.flac", "Отпускаю", "Максим"),
            ]
            state.update({"action": "import", "backup": {"version": 1, "playlists": [], "history": [
                {"path": path, "title": title, "artist": artist, "playedAt": DECEMBER + index}
                for index, (path, title, artist) in enumerate(entries)
            ]}})
            summary = state.listening_summary(DECEMBER, JANUARY)
            self.assertEqual(summary["plays"], 4)
            self.assertEqual([(row["name"], row["plays"]) for row in summary["artists"]],
                             [("MakSim", 3), ("Максим", 1)])
            self.assertEqual([(row["artist"], row["plays"]) for row in summary["tracks"]
                              if row["title"] == "Отпускаю"],
                             [("МакSим", 2), ("Максим", 1)])

    def test_measured_time_is_split_at_month_boundary_and_retries_are_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            state = ReportUserState(Path(directory))
            interval = {"action": "listening-time", "id": "playback-1",
                        "startedAt": DECEMBER - 20_000, "endedAt": DECEMBER + 10_000}
            state.update(interval)
            state.update(interval)
            state.update({"action": "listen", "entry": {
                "path": "track.flac", "title": "Трек", "artist": "Артист", "playedAt": DECEMBER,
            }})
            with self.assertRaises(RuntimeError):
                state.update({**interval, "id": "backwards", "endedAt": NOVEMBER})
            self.assertEqual(state.listening_summary(NOVEMBER, DECEMBER)["listenedMs"], 20_000)
            december = state.listening_summary(DECEMBER, JANUARY)
            self.assertEqual(december["listenedMs"], 10_000)
            self.assertEqual(december["plays"], 1)

    def test_current_report_tags_join_transliterated_artists_on_different_files(self):
        import report_server

        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "library.html"
            state = ReportUserState(report.parent)
            entries = [
                ("king.flac", "Марионетки", "Korol i Shut"),
                ("king-other.flac", "Ром", "Король и Шут"),
                ("epidemia.flac", "Океан пустоты", "Epidemia"),
                ("epidemia-other.flac", "Сказание снегов", "Эпидемия"),
                ("already-moved.flac", "El Jinete de Hielo", "Epidemia"),
                ("replaced.flac", "Старая песня", "Мор"),
                ("different.flac", "Другая песня", "Mor"),
            ]
            state.update({"action": "import", "backup": {"version": 1, "playlists": [], "history": [
                {"path": path, "title": title, "artist": artist, "playedAt": DECEMBER + index}
                for index, (path, title, artist) in enumerate(entries)
            ]}})
            tracks = [
                {"path": path, "tags": [{"kind": "title", "value": title}, {"kind": "artist", "value": artist}]}
                for path, title, artist in [
                    ("king.flac", "Марионетки", "Король и Шут"),
                    ("epidemia.flac", "Океан пустоты", "Эпидемия"),
                    ("replaced.flac", "Новая песня", "Mor"),
                ]
            ]
            report.write_text(
                '<script id="payload" type="application/json">'
                + json.dumps({"library": {"tracks": tracks}}) + '</script>', encoding="utf-8",
            )
            with patch.object(report_server, "REPORT_HTML", report):
                summary = report_server.report_listening_summary(DECEMBER, JANUARY)
            self.assertEqual(summary["plays"], 7)
            self.assertEqual({row["name"]: row["plays"] for row in summary["artists"]},
                             {"Эпидемия": 3, "Король и Шут": 2, "Мор": 1, "Mor": 1})
