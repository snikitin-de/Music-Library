"""Read and stage edits through the same MediaFile library used by beets."""

import base64
import hashlib
import json
import math
import re
import shutil
import tempfile
from contextlib import ExitStack
from datetime import date
from pathlib import Path

from mediafile import Image, ImageType, MediaFile, UnreadableFileError, image_mime_type

from report_rename import atomic_write


COVER_LIMIT = 10 * 1024 * 1024
LYRICS_LIMIT = 256 * 1024
REQUEST_LIMIT = 16 * 1024 * 1024
LYRICS_EXTENSIONS = (".lrc", ".txt")
MAIN_FIELDS = ("title", "artist", "album", "albumartist", "date", "track", "tracktotal",
               "disc", "disctotal", "genres", "genre", "composer", "comments")
LABELS = dict(
    zip(MAIN_FIELDS, ("Название", "Исполнитель", "Альбом", "Исполнитель альбома", "Дата выпуска",
                      "Номер трека", "Всего треков", "Номер диска", "Всего дисков",
                      "Жанры", "Жанр", "Композитор", "Комментарий"), strict=True)
)
LABELS.update({
    "artists": "Исполнители", "albumartists": "Исполнители альбома", "lyricists": "Авторы текста",
    "lyricist": "Автор текста", "composers": "Композиторы", "composer_sort": "Композитор для сортировки",
    "arrangers": "Аранжировщики", "arranger": "Аранжировщик", "grouping": "Группировка",
    "subtitle": "Подзаголовок", "url": "Ссылка", "lyrics": "Встроенный текст",
    "synced_lyrics": "Синхронизированный текст (строка и время в мс)",
    "copyright": "Авторские права", "bpm": "Темп (уд/мин)", "comp": "Сборник",
    "albumtypes": "Типы альбома", "albumtype": "Тип альбома", "label": "Лейбл",
    "artist_sort": "Исполнитель для сортировки", "albumartist_sort": "Исполнитель альбома для сортировки",
    "catalognums": "Номера по каталогу", "catalognum": "Номер по каталогу", "barcode": "Штрихкод",
    "disctitle": "Название диска", "encoder": "Кодировщик", "script": "Письменность",
    "languages": "Языки", "language": "Язык", "country": "Страна", "albumstatus": "Статус альбома",
    "media": "Носитель", "albumdisambig": "Уточнение альбома", "original_date": "Дата первого выпуска",
    "artist_credit": "Исполнитель в титрах", "artists_credit": "Исполнители в титрах",
    "artists_sort": "Исполнители для сортировки", "albumartist_credit": "Исполнитель альбома в титрах",
    "albumartists_credit": "Исполнители альбома в титрах", "albumartists_sort": "Исполнители альбома для сортировки",
    "remixers": "Авторы ремикса", "acoustid_fingerprint": "Отпечаток AcoustID",
    "rg_track_gain": "Усиление трека (ReplayGain)", "rg_album_gain": "Усиление альбома (ReplayGain)",
    "rg_track_peak": "Пик трека (ReplayGain)", "rg_album_peak": "Пик альбома (ReplayGain)",
    "r128_track_gain": "Усиление трека (R128)", "r128_album_gain": "Усиление альбома (R128)",
    "initial_key": "Тональность",
})


def open_media(path):
    try:
        return MediaFile(path)
    except UnreadableFileError as error:
        raise RuntimeError("Редактирование тегов этого аудиоформата недоступно.") from error


def writable_styles(media, name):
    return tuple(style for style in vars(MediaFile)[name].styles(media.mgfile) if not style.read_only)


def describe_fields(media):
    names = [name for name in MediaFile.fields()
             if name not in {"art", "images", "year", "month", "day", "original_year", "original_month", "original_day"}
             and writable_styles(media, name)]
    # MediaFile exposes a scalar alias for some list fields (for example genre/genres).
    multiple_styles = {writable_styles(media, name) for name in names if hasattr(vars(MediaFile)[name], "single_field")}
    result = {}
    for name in sorted(names, key=lambda key: (MAIN_FIELDS.index(key) if key in MAIN_FIELDS else len(MAIN_FIELDS), key)):
        field = vars(MediaFile)[name]
        value = getattr(media, name)
        kind = "text"
        main = name in MAIN_FIELDS
        if hasattr(field, "single_field"):
            kind = "lines"
            value = "\n".join(value or [])
            main = main or any(writable_styles(media, key) == writable_styles(media, name)
                               for key in MAIN_FIELDS if key in names)
        elif writable_styles(media, name) in multiple_styles:
            continue
        elif name in {"date", "original_date"}:
            kind = "date"
            prefix = "original_" if name == "original_date" else ""
            parts = [getattr(media, prefix + part) for part in ("year", "month", "day")]
            value = "-".join(f"{part:0{4 if i == 0 else 2}d}" for i, part in enumerate(parts) if part)
        elif name == "synced_lyrics":
            kind = "timed"
            value = json.dumps(value, ensure_ascii=False) if value else ""
        elif field.out_type is bool:
            kind = "bool"
            value = "true" if value else ""
        elif field.out_type in {int, float}:
            kind = "integer" if field.out_type is int else "number"
            value = "" if value in (None, 0) else str(value)
        elif name in {"lyrics", "comments"}:
            kind = "multiline"
        result[name] = {"name": name, "label": LABELS.get(name, name), "kind": kind,
                        "main": main, "value": value or ""}
    return result


def file_stamp(path):
    try:
        stat = path.lstat()
    except FileNotFoundError:
        return None
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def revision(path):
    return digest([str(path), file_stamp(path), *(file_stamp(path.with_suffix(ext)) for ext in LYRICS_EXTENSIONS)])


def parse_value(kind, value):
    if not isinstance(value, str) or "\0" in value or len(value.encode("utf-8")) > LYRICS_LIMIT:
        raise ValueError
    if not value.strip():
        return None
    if kind == "lines":
        return [line.strip() for line in value.splitlines() if line.strip()]
    if kind == "date":
        if not re.fullmatch(r"\d{4}(?:-\d{2}){0,2}", value):
            raise ValueError
        parts = [int(part) for part in value.split("-")]
        date(*(parts + [1] * (3 - len(parts))))
        return parts
    if kind == "bool":
        if value not in {"true", "false"}:
            raise ValueError
        return value == "true"
    if kind == "integer":
        return int(value)
    if kind == "number":
        number = float(value)
        if not math.isfinite(number):
            raise ValueError
        return number
    if kind == "timed":
        lines = json.loads(value)
        if not isinstance(lines, list) or any(
            not isinstance(pair, list) or len(pair) != 2 or not isinstance(pair[0], str)
            or type(pair[1]) is not int or not 0 <= pair[1] < 2**32 for pair in lines
        ):
            raise ValueError
        return [tuple(pair) for pair in lines]
    return value


def prepare_edit(path, media, body, audio_extensions):
    fields = describe_fields(media)
    incoming = body.get("tags", {})
    if not isinstance(incoming, dict) or incoming.keys() - fields.keys():
        raise RuntimeError("Запрос содержит недоступные теги.")
    changes = {}
    for name, value in incoming.items():
        field = fields[name]
        try:
            parsed = parse_value(field["kind"], value)
            if name in {"track", "tracktotal", "disc", "disctotal", "bpm"} and parsed is not None and not 0 < parsed < 65536:
                raise ValueError
        except (ValueError, UnicodeError) as error:
            raise RuntimeError(f"Некорректное значение поля «{field['label']}».") from error
        if field["value"] != value:
            changes[name] = parsed

    cover = body.get("cover")
    image = None
    if cover is not None:
        if not isinstance(cover, str) or len(cover) > (COVER_LIMIT + 2) // 3 * 4:
            raise RuntimeError("Размер обложки превышает 10 МБ.")
        try:
            data = base64.b64decode(cover, validate=True)
        except ValueError as error:
            raise RuntimeError("Не удалось прочитать обложку.") from error
        if len(data) > COVER_LIMIT or image_mime_type(data) not in {"image/jpeg", "image/png"}:
            raise RuntimeError("Загрузите обложку в формате JPEG или PNG размером до 10 МБ.")
        if not writable_styles(media, "images"):
            raise RuntimeError("Формат трека не поддерживает встроенную обложку.")
        image = Image(data, desc="Cover", type=ImageType.front)

    lyrics = body.get("lyrics")
    sidecar = None
    lyrics_bytes = None
    if lyrics is not None:
        if not isinstance(lyrics, dict) or lyrics.get("extension") not in LYRICS_EXTENSIONS:
            raise RuntimeError("Загрузите текст в формате .lrc или .txt.")
        value = lyrics.get("text")
        if not isinstance(value, str) or not value.strip() or "\0" in value:
            raise RuntimeError("Файл с текстом песни пуст или не читается.")
        lyrics_bytes = value.encode("utf-8")
        if len(lyrics_bytes) > LYRICS_LIMIT:
            raise RuntimeError("Размер текста песни превышает 256 КБ.")
        sidecar = path.with_suffix(lyrics["extension"])
        if file_stamp(sidecar) is not None and (not sidecar.is_file() or sidecar.resolve() != sidecar):
            raise RuntimeError("Путь к тексту песни занят другим объектом.")
        if any(other != path and other.suffix.lower() in audio_extensions
               and other.stem.casefold() == path.stem.casefold() and other.is_file()
               for other in path.parent.iterdir()):
            raise RuntimeError("В папке несколько треков с одинаковым именем. Текст будет общим для них.")
        if sidecar.suffix == ".txt" and path.with_suffix(".lrc").is_file():
            raise RuntimeError("У трека уже есть файл .lrc. Загрузите .lrc, чтобы заменить его.")
    return fields, changes, image, sidecar, lyrics_bytes


def write_audio(path, changes, image):
    media = open_media(path)
    for name in ("date", "original_date"):
        if name in changes:
            parts = changes.pop(name)
            delattr(media, name)
            prefix = "original_" if name == "original_date" else ""
            for part, value in zip(("year", "month", "day"), parts or []):
                setattr(media, prefix + part, value)
    for number, total in (("track", "tracktotal"), ("disc", "disctotal")):
        if number in changes and changes[number] is None and changes.get(total, getattr(media, total)):
            total_keys = {style.key for style in writable_styles(media, total)}
            if any(style.key in total_keys for style in writable_styles(media, number)):
                # Deleting the first member of an ID3/MP4 pair deletes both members.
                changes[number] = 0
    media.update(changes)
    if image is not None:
        others = [item for item in media.images or [] if item.type != ImageType.front]
        # MP4 stores no picture types. Its first image is the front cover.
        if media.type in {"aac", "alac"}:
            others = others[1:]
        descriptions = {item.desc for item in others}
        suffix = 2
        while image.desc in descriptions:
            image.desc = f"Cover ({suffix})"
            suffix += 1
        media.images = [image, *others]
    media.save()


def apply_edit(path, changes, image, sidecar, lyrics, backup_root, expected, refresh):
    audio_changes = bool(changes or image)
    backup = Path(tempfile.mkdtemp(prefix="edit-", dir=backup_root))
    audio_backup = backup / path.name
    sidecar_backup = backup / sidecar.name if sidecar else None
    audio_written = sidecar_written = False
    atomic_write(backup / "manifest.json", json.dumps({
        "audio": str(path) if audio_changes else None,
        "lyrics": str(sidecar) if sidecar else None,
        "lyrics_existed": bool(sidecar and sidecar.exists()),
    }, ensure_ascii=False, indent=2).encode("utf-8"))

    with ExitStack() as cleanup:
        try:
            if audio_changes:
                shutil.copy2(path, audio_backup)
                with tempfile.NamedTemporaryFile(prefix=".tag-edit-", suffix=path.suffix,
                                                 dir=path.parent, delete=False) as handle:
                    staged = Path(handle.name)
                cleanup.callback(staged.unlink, missing_ok=True)
                shutil.copy2(audio_backup, staged)
                try:
                    write_audio(staged, changes.copy(), image)
                except (ValueError, OSError, TypeError, UnreadableFileError) as error:
                    raise RuntimeError(f"Не удалось записать теги: {error}") from error
            if sidecar and sidecar.exists():
                shutil.copy2(sidecar, sidecar_backup)
            if revision(path) != expected:
                raise RuntimeError("Файл изменился. Откройте редактор заново.")
            if audio_changes:
                staged.replace(path)
                audio_written = True
            if sidecar:
                atomic_write(sidecar, lyrics)
                sidecar_written = True
            return backup, refresh()
        except Exception:
            if sidecar_written:
                if sidecar_backup.exists():
                    atomic_write(sidecar, sidecar_backup.read_bytes())
                else:
                    sidecar.unlink()
            if audio_written:
                shutil.copy2(audio_backup, staged)
                staged.replace(path)
            raise
