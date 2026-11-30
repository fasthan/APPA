#!/usr/bin/env python3
"""Cache Silero speech activity for a prepared APPA review's audio proxies."""

from __future__ import annotations

import argparse
import math
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from appa_review import job_lock, read_json, save_json, session_dir
from appa_review_analysis import _binary
from appa_review_stt import SAMPLE_RATE, VAD_MIN_SPEECH_MS, VAD_THRESHOLD, vad_model_path


WINDOW_SECONDS = 360
# Silero pads to a 32 ms frame and whisper.cpp rounds segment times to centiseconds.
DETECTOR_END_TOLERANCE = 0.04
COUNT = re.compile(r"^Detected (\d+) speech segments:\s*$", re.MULTILINE)
SEGMENT = re.compile(r"^Speech segment (\d+): start = ([\d.]+), end = ([\d.]+)\s*$", re.MULTILINE)


def detector_path(override: Path | None) -> Path:
    cache = Path.home() / "Library" / "Caches" / "APPA" / "whisper"
    name = "vad-speech-segments"
    if override is not None:
        candidates = [override.expanduser()]
    else:
        installed = shutil.which(name)
        candidates = [cache / build / "bin" / name for build in ("build-metal", "build")]
        if installed:
            candidates.append(Path(installed))
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path.resolve()
    raise RuntimeError("Could not find the whisper.cpp vad-speech-segments executable. Pass --detector PATH.")


def segments_seconds(output: str, window_length: float):
    counts = COUNT.findall(output)
    rows = SEGMENT.findall(output)
    if len(counts) != 1 or int(counts[0]) != len(rows):
        raise ValueError("Unexpected Silero output. Use the whisper.cpp vad-speech-segments example.")
    previous_start = 0.0
    for index, (ordinal, first, last) in enumerate(rows):
        # The example prints the raw whisper_vad_segments_get_segment_t* values in centiseconds.
        start, end = float(first) / 100, float(last) / 100
        if int(ordinal) != index or not previous_start <= start < end <= window_length + DETECTOR_END_TOLERANCE:
            raise ValueError(f"Invalid detected speech interval {ordinal}: {first}–{last} centiseconds.")
        previous_start = start
        yield start, end


def scan_track(path: Path, duration: float, detector_args: list[str], ffmpeg: str, stopped: Event):
    intervals: list[list[float]] = []
    with TemporaryDirectory(prefix="appa-review-vad-") as directory:
        wav = str(Path(directory) / "window.wav")
        for start in range(0, math.ceil(duration), WINDOW_SECONDS):
            if stopped.is_set():
                break
            end = min(duration, start + WINDOW_SECONDS)
            # Supply context on either side of the block, then keep only its own interval.
            lo, hi = max(0, start - 1), min(duration, end + 1)
            subprocess.run([
                ffmpeg, "-nostdin", "-v", "error", "-y", "-ss", f"{lo:.6f}", "-i", str(path),
                "-t", f"{hi - lo:.6f}", "-map", "0:a:0", "-ac", "1", "-ar", str(SAMPLE_RATE),
                "-c:a", "pcm_s16le", wav,
            ], capture_output=True, text=True, check=True)
            report = subprocess.run(detector_args + ["-f", wav], capture_output=True, text=True, check=True)
            for first, last in segments_seconds(report.stdout, hi - lo):
                left = max(start, round(lo + first, 3))
                right = min(end, round(lo + last, 3))
                if right <= left:
                    continue
                if intervals and left <= intervals[-1][1]:
                    intervals[-1][1] = max(right, intervals[-1][1])
                else:
                    intervals.append([left, right])
    return intervals


def fingerprint(paths):
    return [(item.st_ino, item.st_size, item.st_mtime_ns) for item in (path.stat() for path in paths)]


def cache_activity(session_id: str, override: Path | None = None) -> Path:
    selection = read_json(session_dir(session_id) / "session.json")
    directory = session_dir(selection.get("baseId", session_id)).resolve()
    manifest = directory / "session.json"
    output = directory / "speech-activity-v1.json"
    temporary = output.with_suffix(".tmp")
    with job_lock(directory, output.stem):
        try:
            temporary.unlink(missing_ok=True)
            manifest_revision = fingerprint([manifest])
            base = read_json(manifest)
            duration = base.get("duration", 0)
            if base.get("id") != directory.name or base.get("status") != "ready" or not (
                type(duration) in (int, float) and math.isfinite(duration) and duration > 0 and base.get("tracks")
            ):
                raise ValueError("Select a ready review with prepared audio proxies.")
            media = {track["id"]: (directory / f"track{track['id']}.mp3").resolve() for track in base["tracks"]}
            if len(media) != len(base["tracks"]) or any(
                path.parent != directory or not path.is_file() or not path.stat().st_size for path in media.values()
            ):
                raise ValueError("Review audio proxies are incomplete.")

            model = vad_model_path()
            if model is None:
                raise RuntimeError("A local Silero model is required. Set APPA_WHISPER_VAD_MODEL to its file.")
            detector = detector_path(override)
            ffmpeg = _binary("ffmpeg")
            detector_args = [
                str(detector), "-t", "1", "-np", "-vm", str(model),
                "-vt", str(VAD_THRESHOLD), "--vad-min-speech-duration-ms", str(VAD_MIN_SPEECH_MS),
            ]
            inputs = [*media.values(), model, detector]
            before = manifest_revision + fingerprint(inputs)
            stopped = Event()
            tracks = {}
            with ThreadPoolExecutor(max_workers=min(4, len(media))) as workers:
                tasks = {
                    workers.submit(scan_track, path, duration, detector_args, ffmpeg, stopped): track_id
                    for track_id, path in media.items()
                }
                try:
                    for task in as_completed(tasks):
                        track_id = tasks[task]
                        tracks[track_id] = task.result()
                        print(f"{track_id}: {len(tracks[track_id])} intervals", flush=True)
                except BaseException:
                    stopped.set()
                    raise
            if before != fingerprint([manifest, *inputs]):
                raise RuntimeError("Review audio or detector inputs changed during scanning. Run again.")
            save_json(output, {
                "version": 1, "baseId": base["id"], "revision": base.get("revision"), "model": model.name,
                "threshold": VAD_THRESHOLD, "minSpeechMs": VAD_MIN_SPEECH_MS,
                "tracks": {track_id: tracks[track_id] for track_id in media},
            })
        finally:
            temporary.unlink(missing_ok=True)
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session_id", help="A ready review ID or one of its gate variant IDs.")
    parser.add_argument("--detector", type=Path, metavar="PATH",
                        help="Path to whisper.cpp vad-speech-segments (centisecond output).")
    args = parser.parse_args()
    try:
        print(cache_activity(args.session_id, args.detector))
    except subprocess.CalledProcessError as error:
        parser.exit(1, f"{Path(error.cmd[0]).name} failed: {error.stderr.strip() or error.returncode}\n")
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    except KeyboardInterrupt:
        parser.exit(130, "Speech activity generation cancelled.\n")


if __name__ == "__main__":
    main()
