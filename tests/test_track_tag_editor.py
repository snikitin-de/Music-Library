import base64
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from mediafile import Image, ImageType, MediaFile
from mutagen.id3 import TXXX
from mutagen.wave import WAVE

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import report_server as server


class TrackTagEditorTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        library = root / "music"
        library.mkdir()
        self.track = library / "song.wav"
        with wave.open(str(self.track), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", ""))
            audio.writeframes(b"\0\0" * 800)
        media = MediaFile(self.track)
        media.title = "Старое название"
        media.save()
        audio = WAVE(self.track)
        audio.tags.add(TXXX(encoding=3, desc="custom", text=["keep"]))
        audio.save()
        self.report = root / "library.html"
        payload = server.build_payload([], {"path": str(library), "tracks": [server.track_payload_from_file(self.track)]})
        self.report.write_text(server.render_html(payload), encoding="utf-8")
        patches = patch.multiple(server, REPORT_HTML=self.report, REPORT_CSV=root / "duplicates.csv",
                                 REVIEW_CSV=root / "review.csv", TAG_ACTIONS_CSV=root / "tags.csv",
                                 FILE_ACTIONS_CSV=root / "files.csv")
        patches.start()
        self.addCleanup(patches.stop)

    def edit(self, **changes):
        state = server.read_track_editor(str(self.track))
        return {"file": str(self.track), "revision": state["revision"], **changes}

    def test_confirmed_edit_embeds_cover_and_writes_lyrics_alongside(self):
        png = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j4b8"
               "AAAAASUVORK5CYII=")
        media = MediaFile(self.track)
        front = base64.b64decode(png)
        back = front + b"back cover fixture"
        media.images = [Image(back, desc="Cover", type=ImageType.back)]
        media.save()
        before = self.track.read_bytes()
        body = self.edit(tags={"title": "Новое название", "albumartist": "Исполнитель"},
                         cover=png, lyrics={"extension": ".lrc", "text": "[00:00.00]Строка"})
        preview = server.edit_track_tags(body)
        self.assertIn("Встроенная обложка", preview["items"])
        self.assertEqual(self.track.read_bytes(), before)
        self.assertFalse(self.track.with_suffix(".lrc").exists())
        result = server.edit_track_tags({**body, "mode": "real", "confirm": "EDIT_TRACK_TAGS"})
        self.assertEqual(MediaFile(self.track).title, "Новое название")
        self.assertEqual(MediaFile(self.track).albumartist, "Исполнитель")
        covers = {image.type: image.data for image in MediaFile(self.track).images}
        self.assertEqual(covers, {ImageType.front: front, ImageType.back: back})
        self.assertEqual(server.embedded_cover_bytes(self.track)[1], front)
        self.assertEqual(WAVE(self.track).tags["TXXX:custom"].text, ["keep"])
        self.assertEqual(self.track.with_suffix(".lrc").read_text(encoding="utf-8"), "[00:00.00]Строка")
        self.assertEqual(Path(result["backup"]).joinpath(self.track.name).read_bytes(), before)
        self.assertIn("Новое название", self.report.read_text(encoding="utf-8"))

    def test_stale_file_cannot_be_overwritten(self):
        body = self.edit(tags={"title": "Правка"})
        media = MediaFile(self.track)
        media.title = "Параллельное изменение"
        media.save()
        with self.assertRaises(RuntimeError):
            server.edit_track_tags({**body, "mode": "real", "confirm": "EDIT_TRACK_TAGS"})
        self.assertEqual(MediaFile(self.track).title, "Параллельное изменение")

    def test_single_confirmed_request_updates_expanded_tags_without_preview(self):
        body = self.edit(tags={"title": "Правка", "artist": "Новый исполнитель", "album": "Новый альбом",
                               "bpm": "123", "comments": "Проверочный комментарий"})
        result = server.edit_track_tags({**body, "mode": "real", "confirm": "EDIT_TRACK_TAGS"})
        track = result["refresh"]["tracks"][0]
        tags = {tag["kind"]: tag["value"] for tag in track["tags"]}
        self.assertEqual(tags["bpm"], "123")
        self.assertEqual(tags["comments"], "Проверочный комментарий")
        self.assertIn("Темп (уд/мин): 123", self.report.read_text(encoding="utf-8"))
        library = server.read_payload()["library"]
        self.assertEqual((library["artists"], library["albums"]), (1, 1))
        self.assertEqual(library["top_artists"], [["Новый исполнитель", 1]])

    def test_clearing_packed_track_and_disc_numbers_preserves_totals(self):
        media = MediaFile(self.track)
        media.update({"track": 3, "tracktotal": 12, "disc": 1, "disctotal": 2})
        media.save()
        body = self.edit(tags={"track": "", "disc": ""})
        server.edit_track_tags({**body, "mode": "real", "confirm": "EDIT_TRACK_TAGS"})
        saved = MediaFile(self.track)
        self.assertFalse(saved.track)
        self.assertFalse(saved.disc)
        self.assertEqual((saved.tracktotal, saved.disctotal), (12, 2))

    def test_editor_lookup_reuses_report_index_and_invalidates_it_on_change(self):
        server.read_track_editor(str(self.track))
        with patch.object(server, "read_embedded_payload", side_effect=AssertionError("Repeated report parse")):
            self.assertEqual(server.read_track_editor(str(self.track))["name"], self.track.name)
        payload = server.build_payload([], {"path": str(self.track.parent), "tracks": []})
        self.report.write_text(server.render_html(payload), encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "отсутствует"):
            server.read_track_editor(str(self.track))

    def test_report_failure_restores_original_audio_and_lyrics(self):
        sidecar = self.track.with_suffix(".txt")
        sidecar.write_text("Старый текст", encoding="utf-8")
        before = self.track.read_bytes()
        body = self.edit(tags={"title": "Правка"}, lyrics={"extension": ".txt", "text": "Новый текст"})
        with patch.object(server, "render_html", side_effect=OSError("report failure")):
            with self.assertRaises(OSError):
                server.edit_track_tags({**body, "mode": "real", "confirm": "EDIT_TRACK_TAGS"})
        self.assertEqual(self.track.read_bytes(), before)
        self.assertEqual(sidecar.read_text(encoding="utf-8"), "Старый текст")
