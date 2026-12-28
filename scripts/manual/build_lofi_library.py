"""Cắt các video có chương thành từng bài Opus cho kênh lofi 24/7 (music/lofi.py).

Tải nguồn trước ở máy nhà, rồi chạy script và chép thư mục kết quả lên VPS:

    yt-dlp -f 251 --write-info-json -o "SOURCE/%(id)s.%(ext)s" <link video hoặc playlist>
    python scripts/manual/build_lofi_library.py SOURCE lofi_music

Bài đã có trong thư mục kết quả được giữ nguyên, nên có thể chạy lại để thêm video mới.
"""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from music.loudness import (  # noqa: E402
    fast_measurement_command,
    measurement_command,
    normalization_command,
    parse_linear_measurement,
    parse_loudness_stats,
)

RATE = 8000
WINDOW = RATE // 10
SEARCH_BEFORE, SEARCH_AFTER = 4.0, 5.0
QUIET_LEVEL = (32768 * 10 ** (-50 / 20)) ** 2
TAIL_SECONDS = 3.0
_CHAPTER = re.compile(r'^\s*(?:\d+\.\s*)?["“『「](?P<title>.+)["”』」]\s*(?P<artist>.*?)\s*$')


def split_name(chapter):
    """'1. 『曲名』 作者' hoặc '1. "Title" Artist' -> (tên bài, tác giả)."""
    match = _CHAPTER.match(chapter)
    if match:
        return match["title"].strip(), match["artist"]
    return re.sub(r"^\s*\d+\.\s*", "", chapter).strip(), ""


def quietest_point(levels, mark):
    """Mốc chương có thể lệch vài giây; dời nó tới chỗ lặng nhất ở gần đó."""
    first = max(0, round((mark - SEARCH_BEFORE) * 10))
    window = levels[first:round((mark + SEARCH_AFTER) * 10)]
    return (first + int(window.argmin()) + 0.5) / 10 if len(window) else mark


def trim_silence(levels, start, end):
    """Bỏ khoảng lặng dài ở hai đầu, nhất là đoạn cuối video."""
    loud = (levels[round(start * 10):round(end * 10)] > QUIET_LEVEL).nonzero()[0]
    if not len(loud):
        return start, end
    return max(start, start + loud[0] / 10 - 0.5), min(end, start + loud[-1] / 10 + TAIL_SECONDS)


def loudness_levels(path):
    pcm = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"],
        check=True, capture_output=True,
    ).stdout
    samples = numpy.frombuffer(pcm, dtype="<i2").astype("float32")
    samples = samples[: len(samples) // WINDOW * WINDOW].reshape(-1, WINDOW)
    return (samples ** 2).mean(axis=1), len(samples) / 10


def plan_tracks(info_path):
    info = json.loads(info_path.read_text(encoding="utf-8"))
    audio = next(p for p in info_path.parent.glob(f"{info['id']}.*") if p.suffix in {".webm", ".opus", ".m4a"})
    levels, length = loudness_levels(audio)
    chapters = info.get("chapters") or [{"start_time": 0, "title": info["title"]}]
    starts = [0.0] + [quietest_point(levels, chapter["start_time"]) for chapter in chapters[1:]]
    tracks = []
    for number, (chapter, start, end) in enumerate(zip(chapters, starts, starts[1:] + [length]), 1):
        start, end = trim_silence(levels, start, end)
        title, artist = split_name(chapter["title"])
        tracks.append({"source": audio, "start": start, "length": end - start,
                       "file": f"{info['id']}-{number:02d}.opus", "title": title, "artist": artist})
    return tracks


def _ffmpeg(command):
    return subprocess.run(command, check=True, capture_output=True, text=True, encoding="utf-8", errors="replace").stderr


def build_track(track, out):
    final = out / track["file"]
    if not final.exists():
        with tempfile.TemporaryDirectory() as folder:
            cut = Path(folder) / "cut.wav"
            _ffmpeg(["ffmpeg", "-y", "-v", "error", "-ss", f"{track['start']:.2f}", "-t", f"{track['length']:.2f}",
                     "-i", str(track["source"]), "-vn", "-af",
                     f"afade=t=in:d=0.02,afade=t=out:st={track['length'] - 1:.2f}:d=1", "-c:a", "pcm_s24le", str(cut)])
            stats = parse_linear_measurement(_ffmpeg(fast_measurement_command(str(cut))))
            if stats is None:
                stats = parse_loudness_stats(_ffmpeg(measurement_command(str(cut))))
            partial = out / f"{track['file']}.part.opus"
            _ffmpeg(normalization_command(str(cut), str(partial), stats))
            partial.replace(final)
    print(f"{track['file']}  {track['length']:6.1f}s  {track['title']} – {track['artist']}", flush=True)
    return {key: track[key] for key in ("file", "title", "artist")}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    index = args.out / "library.json"
    library = {}
    if index.exists():
        library = {item["file"]: item for item in json.loads(index.read_text(encoding="utf-8"))}
    with ThreadPoolExecutor(args.workers) as pool:
        plans = pool.map(plan_tracks, sorted(args.source.glob("*.info.json")))
        tracks = [track for plan in plans for track in plan]
        for item in pool.map(lambda track: build_track(track, args.out), tracks):
            library[item["file"]] = item
    index.write_text(json.dumps(list(library.values()), ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(library)} bài trong {args.out}")


if __name__ == "__main__":
    main()
