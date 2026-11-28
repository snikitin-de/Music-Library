"""Recognize one audio file through the unofficial Shazam client.

The caller must obtain explicit user approval before invoking this helper.
It prints a compact JSON object and never modifies the audio file.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import subprocess
import sys
import warnings
import wave
from pathlib import Path

def decode_to_wav_bytes(path: Path, start: float | None = None, length: float | None = None) -> bytes:
    import imageio_ffmpeg
    raw = subprocess.run(
        [
            imageio_ffmpeg.get_ffmpeg_exe(),
            *(['-ss', str(start)] if start is not None else []),
            "-v", "error", "-i", str(path),
            *(['-t', str(length)] if length is not None else []),
            "-f", "s16le", "-acodec", "pcm_s16le",
            "-ac", "1", "-ar", "44100", "pipe:1",
        ],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=60,
    ).stdout
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(44100)
        wav.writeframes(raw)
    return output.getvalue()


def metadata_value(track: dict, title: str) -> str:
    for section in track.get("sections", []) or []:
        if section.get("type") != "SONG":
            continue
        for item in section.get("metadata", []) or []:
            if str(item.get("title", "")).casefold() == title.casefold():
                return str(item.get("text", "") or "").strip()
    return ""


async def recognize(path: Path, start=None, length=None) -> dict[str, object]:
    # Audio is decoded explicitly with the bundled executable, not pydub's PATH default.
    with warnings.catch_warnings():
        warnings.filterwarnings('ignore',message="Couldn't find ffmpeg or avconv.*",category=RuntimeWarning,module='pydub.utils')
        from shazamio import Shazam
    result = await asyncio.wait_for(Shazam().recognize(decode_to_wav_bytes(path, start, length)), timeout=35)
    track = result.get("track") or {}
    if not track:
        return {"ok": False, "error": "Shazam не распознал запись."}
    return {
        "ok": True,
        "artist": str(track.get("subtitle", "") or "").strip(),
        "title": str(track.get("title", "") or "").strip(),
        "album": metadata_value(track, "Album"),
        "year": metadata_value(track, "Released"),
        "genre": str((track.get("genres") or {}).get("primary", "") or "").strip(),
        "track_id": str(track.get("key", "") or ""),
        "url": str(track.get("url", "") or ""),
        "matches": len(result.get("matches", []) or []),
    }


def recognition_error(error: Exception) -> str:
    if isinstance(error,ModuleNotFoundError):
        return 'В окружении Shazam отсутствует модуль '+str(error.name or 'зависимостей')+'.'
    if isinstance(error,(TimeoutError,subprocess.TimeoutExpired)):
        return 'Shazam не ответил вовремя.'
    if isinstance(error,subprocess.CalledProcessError):
        return 'Не удалось подготовить аудио для Shazam.'
    return 'Не удалось распознать аудио через Shazam.'


async def recognize_segments(path: Path) -> dict:
    from mutagen import File
    audio = File(path)
    duration = float(getattr(getattr(audio, 'info', None), 'length', 0) or 0)
    if duration <= 0:
        raise RuntimeError('Не удалось определить длительность аудио.')
    offsets = sorted({round(max(0, min(duration - 12, duration * fraction)), 2) for fraction in (.15, .45, .75)})
    results = []
    for offset in offsets:
        try:
            result = await recognize(path, offset, min(12, duration))
        except Exception as error:
            result = {'ok':False, 'error':recognition_error(error)}
        results.append({'offset':offset, **result})
    return {'ok':True, 'segments':results}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", required=True)
    parser.add_argument('--segments', action='store_true')
    args = parser.parse_args()
    path = Path(args.file)
    if not path.is_file():
        raise SystemExit(f"Audio file does not exist: {path}")
    try:
        result=asyncio.run(recognize_segments(path) if args.segments else recognize(path))
    except Exception as error:
        message=recognition_error(error)
        result={'ok':False,'error':message}
        if args.segments:
            result['segments']=[{'offset':0,'ok':False,'error':message}]
        else:
            print(json.dumps(result,ensure_ascii=False))
            print(message,file=sys.stderr)
            return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
