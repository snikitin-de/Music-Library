import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.find_duplicates import (  # noqa: E402
    TrackInfo,
    duplicate_keep_key,
    group_duplicates,
    merge_duplicate_groups,
    group_review_candidates,
    normalize_artist_credit,
    normalize_text_key,
)


def track(
    name: str,
    *,
    artist: str = "Artist",
    albumartist: str = "Artist",
    album: str = "Album",
    title: str = "Title",
    track_number: str = "1",
    metadata_source: str = "tags",
    duration: int = 240,
) -> TrackInfo:
    return TrackInfo(
        path=Path(name),
        artist=artist,
        albumartist=albumartist,
        album=album,
        title=title,
        track=track_number,
        fmt="flac",
        bitrate=1000,
        sample_rate=44100,
        bit_depth=16,
        tag_score=5,
        has_cover=True,
        duration=duration,
        size=100,
        metadata_source=metadata_source,
    )


class DuplicateDetectionTests(unittest.TestCase):
    def test_exact_copies_are_reported_once_with_the_cyrillic_keeper(self) -> None:
        original = track("latin.flac", artist="Epidemia", albumartist="Epidemia", title="Вернись")
        copy = track("latin-copy.flac", artist="Epidemia", albumartist="Epidemia", title="Вернись")
        russian = track("russian.opus", artist="Эпидемия", albumartist="Эпидемия", title="Вернись")
        russian.fmt = "opus"
        for tagged in ([original, copy, russian], [original, russian]):
            with self.subTest(tagged=len(tagged)):
                groups = merge_duplicate_groups(group_duplicates(tagged), {("sha256", "same"): [original, copy]})
                self.assertEqual(len(groups), 1)
                key, items = next(iter(groups.items()))
                self.assertEqual(len(items), 3)
                self.assertEqual(set(item.path for item in items), {original.path, copy.path, russian.path})
                self.assertIs(max(items, key=lambda item: duplicate_keep_key(key, item)), russian)

    def test_transliteration_does_not_extend_an_ambiguous_cross_release_group(self) -> None:
        items = [
            track("latin-a.flac", artist="Epidemia", albumartist="Epidemia", title="Vernis", album="A", duration=238),
            track("russian-a.flac", artist="Эпидемия", albumartist="Эпидемия", title="Вернись", album="A", duration=240),
            track("russian-b.flac", artist="Эпидемия", albumartist="Эпидемия", title="Вернись", album="B", duration=244),
            track("latin-b.flac", artist="Epidemia", albumartist="Epidemia", title="Vernis", album="B", duration=246),
        ]
        groups = group_duplicates(items)
        self.assertEqual(list(groups.values()), [items[1:3]])

    def test_transliterated_tags_group_and_prefer_cyrillic_copy(self) -> None:
        for latin, cyrillic, latin_title, title in (
            ("Korol i Shut", "Король и Шут", "Ведьма и Осёл", "Ведьма и осёл"),
            ("Epidemia", "Эпидемия", "Vernis", "Вернись"),
            ("MakSim", "МакSим", "Ветром стать", "Ветром стать"),
        ):
            with self.subTest(artist=latin):
                first = track("latin.flac", artist=latin, albumartist=latin, title=latin_title)
                second = track("russian.opus", artist=cyrillic, albumartist=cyrillic, title=title)
                second.fmt = "opus"
                groups = group_duplicates([first, second])
                self.assertEqual(len(groups), 1)
                key, copies = next(iter(groups.items()))
                self.assertEqual(set(copy.path for copy in copies), {first.path, second.path})
                self.assertIs(max(copies, key=lambda copy: duplicate_keep_key(key, copy)), second)

    def test_transliteration_respects_release_track_number_duration_and_version(self) -> None:
        original = track("latin.flac", artist="Epidemia", albumartist="Epidemia", title="Вернись")
        for fields in (
            {"album": "Other Album"},
            {"track_number": "2"},
            {"duration": 246},
            {"duration": 0},
            {"title": "Вернись (Live)"},
            {"artist": "Ария", "albumartist": "Ария"},
        ):
            with self.subTest(fields=fields):
                tags = {"artist": "Эпидемия", "albumartist": "Эпидемия", "title": "Вернись"}
                tags.update(fields)
                self.assertEqual(group_duplicates([original, track("other.flac", **tags)]), {})

    def test_transliteration_does_not_match_different_names_in_cyrillic(self) -> None:
        first = track("first.flac", artist="Царь", albumartist="Царь")
        second = track("second.flac", artist="Тсарь", albumartist="Тсарь")
        self.assertEqual(group_duplicates([first, second]), {})

    def test_same_song_across_releases_is_auto_duplicate_when_duration_matches(self) -> None:
        items = [
            track("first.flac", album="Album", title="Song", track_number="1", duration=240),
            track("second.flac", album="Other Album", title="Song", track_number="1", duration=243),
        ]

        groups = group_duplicates(items)

        self.assertEqual(len(groups), 1)
        self.assertIn(("cross_release", "artist", "song"), groups)

    def test_same_album_track_is_auto_duplicate(self) -> None:
        items = [
            track("first.flac", album="Album", title="Song", track_number="01"),
            track("second.flac", album="Album", title="Song", track_number="1"),
        ]

        groups = group_duplicates(items)

        self.assertEqual(len(groups), 1)
        self.assertIn(("tags", "album_track", "artist", "album", "1", "song"), groups)

    def test_same_album_title_without_track_number_is_auto_duplicate(self) -> None:
        items = [
            track("first.opus", album="Album", title="Song", track_number=""),
            track("second.opus", album="Album", title="Song", track_number=""),
        ]

        groups = group_duplicates(items)

        self.assertEqual(len(groups), 1)
        self.assertIn(("tags", "album_title", "artist", "album", "song"), groups)

    def test_missing_track_matches_feature_credit_across_albums(self) -> None:
        items = [
            track(
                "Happier.flac",
                artist="Marshmello & Bastille",
                albumartist="Marshmello & Bastille",
                album="Happier",
                title="Happier",
                track_number="1",
            ),
            track(
                "Happier.opus",
                artist="Marshmello, Bastille",
                albumartist="Marshmello, Bastille",
                album="NOW That's What I Call Music! 101",
                title="Happier (feat. Bastille)",
                track_number="",
            ),
        ]

        groups = group_duplicates(items)

        self.assertEqual(len(groups), 1)
        self.assertIn(("missing_track_artist_title", "bastille + marshmello", "happier"), groups)

    def test_same_song_across_releases_needs_review_when_duration_differs(self) -> None:
        items = [
            track("first.opus", album="Album", title="Song", track_number="", duration=240),
            track("second.opus", album="Other Album", title="Song", track_number="", duration=260),
        ]

        self.assertEqual(group_duplicates(items), {})
        self.assertEqual(len(group_review_candidates(items, {})), 1)

    def test_missing_track_does_not_merge_live_version(self) -> None:
        items = [
            track("studio.flac", album="Album", title="Song", track_number="1"),
            track("live.opus", album="Other Album", title="Song (Live)", track_number=""),
        ]

        self.assertEqual(group_duplicates(items), {})

    def test_tagged_files_do_not_auto_duplicate_by_filename(self) -> None:
        items = [
            track("Song.flac", album="Album", title="Song", track_number="1"),
            track("Song (2).flac", album="Other Album", title="Different Song", track_number="2"),
        ]

        self.assertEqual(group_duplicates(items), {})

    def test_filename_fallback_can_duplicate_when_tags_are_unusable(self) -> None:
        items = [
            track("Song.flac", title="Song", metadata_source="filename", album="", track_number=""),
            track("Song (2).flac", title="Song", metadata_source="filename", album="", track_number=""),
        ]

        groups = group_duplicates(items)

        self.assertEqual(len(groups), 1)
        self.assertIn(("filename", "song"), groups)

    def test_title_normalization_handles_accents_and_fraction_glyphs(self) -> None:
        self.assertEqual(normalize_text_key("\u00c0 demi pardonn\u00e9e"), "a demi pardonnee")
        self.assertEqual(normalize_text_key("\u00bd Lovesong"), "1 2 lovesong")

    def test_artist_normalization_handles_common_collaboration_separators(self) -> None:
        self.assertEqual(
            normalize_artist_credit("R3HAB x A Touch Of Class"),
            normalize_artist_credit("R3HAB, A Touch Of Class"),
        )
        self.assertEqual(
            normalize_artist_credit("DJ Snake with Lauv"),
            normalize_artist_credit("DJ Snake, LAUV"),
        )


if __name__ == "__main__":
    unittest.main()
