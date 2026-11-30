"""Transcribe active Korean speech locally with a multilingual whisper.cpp model."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import wave
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal, NotRequired, TypedDict

import numpy as np


MODEL_FILENAME = "ggml-small-q5_1.bin"
VAD_MODEL_FILENAME = "ggml-silero-v5.1.2.bin"
VAD_THRESHOLD = 0.35
VAD_MIN_SPEECH_MS = 100
SAMPLE_RATE = 16_000
DECODER_PREROLL_SECONDS = 0.25
# This guards against near-silent proxy samples, independently of the editable gate floor.
SILENCE_FLOOR_DBFS = -65
SILENCE_MARGIN_DB = 6
SILENCE_FRAME_SAMPLES = SAMPLE_RATE // 20
QUIET_WINDOW_TARGET_PEAK = 8192
ISOLATED_WORD_MAX_SECONDS = 1.2
MAX_WINDOW_SECONDS = 120.0
BATCH_WINDOW_COUNT = 24
PROGRESS_PATTERN = re.compile(r"whisper_print_progress_callback: progress =\s*(\d+)%")
INPUT_PATTERN = re.compile(r"^main: processing '(.*)' \(")
VAD_SPAN_PATTERN = re.compile(
    r"^whisper_vad: vad_segment_info: orig_start: ([\d.]+), orig_end: ([\d.]+), "
    r"vad_start: ([\d.]+), vad_end: ([\d.]+)"
)
INFERENCE_LOCK = threading.Lock()


@dataclass(frozen=True)
class AudioWindow:
    path: Path
    start: float
    end: float
    audible: tuple[tuple[float, float], ...]
    original_pcm: Path | None = None


@dataclass(frozen=True)
class VadSpan:
    start: float
    end: float
    compact_start: float
    compact_end: float


class TranscriptDetail(TypedDict):
    start: float
    end: float
    text: str
    rmsDbfs: float
    textStart: int
    textEnd: int
    timing: NotRequired[Literal["single-cue"]]


class TranscriptSegment(TypedDict):
    start: float
    end: float
    text: str
    rmsDbfs: NotRequired[float]
    details: NotRequired[list[TranscriptDetail]]


def vad_model_path() -> Path | None:
    override = os.environ.get("APPA_WHISPER_VAD_MODEL")
    if override:
        path = Path(override).expanduser()
        if not path.is_file():
            raise RuntimeError("APPA_WHISPER_VAD_MODEL must point to a local Whisper VAD model.")
        return path

    cache_dir = Path.home() / "Library" / "Caches" / "APPA" / "whisper"
    bundled = sorted(cache_dir.glob("whisper.cpp-*/models/for-tests-silero-v5.1.2-ggml.bin"), reverse=True)
    return next((path for path in [cache_dir / VAD_MODEL_FILENAME, *bundled] if path.is_file()), None)


def _runtime() -> tuple[Path, Path, Path]:
    cache_dir = Path.home() / "Library" / "Caches" / "APPA" / "whisper"
    cli_override = os.environ.get("APPA_WHISPER_CLI")
    if cli_override:
        cli = Path(cli_override).expanduser()
    else:
        metal_cli = cache_dir / "build-metal" / "bin" / "whisper-cli"
        cpu_cli = cache_dir / "build" / "bin" / "whisper-cli"
        installed_cli = shutil.which("whisper-cli")
        cli = next((path for path in (metal_cli, cpu_cli) if path.is_file()), None)
        if cli is None:
            cli = Path(installed_cli) if installed_cli else cpu_cli

    model_override = os.environ.get("APPA_WHISPER_MODEL")
    model = Path(model_override).expanduser() if model_override else cache_dir / MODEL_FILENAME
    if not cli.is_file() or not os.access(cli, os.X_OK):
        raise RuntimeError("Local speech recognition needs whisper-cli. Set APPA_WHISPER_CLI to its executable.")
    if not model.is_file():
        raise RuntimeError(f"Local speech recognition needs {MODEL_FILENAME}. Set APPA_WHISPER_MODEL to the model file.")

    ffmpeg = Path(shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg")
    if not ffmpeg.is_file() or not os.access(ffmpeg, os.X_OK):
        raise RuntimeError("Local speech recognition needs FFmpeg on PATH.")
    return cli, model, ffmpeg


def _audio_windows(ranges: list[tuple[float, float]]) -> list[tuple[float, float]]:
    merged: list[tuple[float, float]] = []
    for start, end in sorted(ranges):
        if not (math.isfinite(start) and math.isfinite(end) and end > max(0.0, start)):
            continue
        start = max(0.0, start)
        if merged and start <= merged[-1][1]:
            previous_start, previous_end = merged[-1]
            merged[-1] = (previous_start, max(previous_end, end))
        else:
            merged.append((start, end))

    windows = []
    for start, end in merged:
        while end - start > MAX_WINDOW_SECONDS:
            window_end = start + MAX_WINDOW_SECONDS
            windows.append((start, window_end))
            start = window_end
        windows.append((start, end))
    return windows


def _audible_intervals(
    samples: np.ndarray, start: float, silence_floor_dbfs: float = SILENCE_FLOOR_DBFS
) -> tuple[tuple[float, float], ...]:
    if not samples.size:
        return ()
    frames = np.arange(0, samples.size, SILENCE_FRAME_SAMPLES)
    lengths = np.minimum(SILENCE_FRAME_SAMPLES, samples.size - frames)
    pcm_power = np.add.reduceat(np.square(samples, dtype=np.float64), frames) / lengths
    floor = (32768 * 10 ** (silence_floor_dbfs / 20)) ** 2
    boundaries = np.flatnonzero(np.diff(pcm_power >= floor, prepend=False, append=False))
    return tuple(
        (start + int(frames[begin]) / SAMPLE_RATE,
         start + min(samples.size, int(finish) * SILENCE_FRAME_SAMPLES) / SAMPLE_RATE)
        for begin, finish in zip(boundaries[::2], boundaries[1::2])
    )


def _write_window(
    ffmpeg: Path, audio_path: Path, start: float, end: float, output: Path, rms_gate_dbfs: float | None
) -> AudioWindow:
    # Snap inward to whole STT samples, accounting for floating-point roundoff.
    start = math.ceil(math.nextafter(start * SAMPLE_RATE, -math.inf)) / SAMPLE_RATE
    end = math.floor(math.nextafter(end * SAMPLE_RATE, math.inf)) / SAMPLE_RATE
    if end <= start:
        return AudioWindow(output, start, start, ())

    # Warm the decoder, then discard both outside regions before the resampler sees them.
    seek = max(0.0, start - DECODER_PREROLL_SECONDS)
    trim = f"atrim=start={start - seek:.6f}:end={end - seek:.6f},asetpts=PTS-STARTPTS"
    result = subprocess.run(
        [
            str(ffmpeg), "-nostdin", "-v", "error", "-ss", f"{seek:.6f}",
            "-i", str(audio_path), "-t", f"{end - start:.6f}", "-map", "0:a:0",
            "-af", trim, "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", str(output),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise RuntimeError(f"FFmpeg could not read the transcription audio: {result.stderr.strip()}")
    with wave.open(str(output)) as audio:
        parameters = audio.getparams()
        samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")
    actual_end = min(end, start + samples.size / SAMPLE_RATE)
    silence_floor = SILENCE_FLOOR_DBFS
    if rms_gate_dbfs is not None:
        silence_floor = min(silence_floor, rms_gate_dbfs - SILENCE_MARGIN_DB)
    audible = _audible_intervals(samples, start, silence_floor)
    if audible and rms_gate_dbfs is not None and rms_gate_dbfs < SILENCE_FLOOR_DBFS:
        # Gain helps VAD see intentionally retained quiet speech after the original PCM passes the guard.
        peak = np.abs(samples.astype(np.int32)).max()
        if peak < QUIET_WINDOW_TARGET_PEAK:
            scaled = np.rint(samples * (QUIET_WINDOW_TARGET_PEAK / peak)).astype("<i2")
            gained = output.with_stem(output.stem + "-gain")
            with wave.open(str(gained), "wb") as audio:
                audio.setparams(parameters)
                audio.writeframes(scaled.tobytes())
            return AudioWindow(gained, start, actual_end, audible, original_pcm=output)
    return AudioWindow(output, start, actual_end, audible)


def _rms_dbfs(window: AudioWindow, samples: np.ndarray, start: float, end: float) -> float | None:
    first = max(0, math.ceil((start - window.start) * SAMPLE_RATE - 1e-7))
    last = min(samples.size, math.floor((end - window.start) * SAMPLE_RATE + 1e-7))
    if last <= first:
        return None
    power = float(np.mean(np.square(samples[first:last], dtype=np.float64))) / 32768**2
    return round(10 * math.log10(max(power, 1e-12)), 3)


def _source_offsets(start: float, end: float, vad_spans: tuple[VadSpan, ...] | None):
    if vad_spans is None:
        return start, end
    # The v1.8.2 CLI emits raw token times even though segment times are mapped.
    # Reconstruct copied speech samples only; exclude inserted silence and VAD overlap padding.
    for span in vad_spans:
        compact_end = min(span.compact_end, span.compact_start + span.end - span.start)
        if span.compact_start - 1e-7 <= start < end <= compact_end + 1e-7:
            return span.start + (start - span.compact_start), span.start + (end - span.compact_start)
    return None


def _lexical_words(phrase: str) -> list[re.Match[str]]:
    return [word for word in re.finditer(r"\S+", phrase) if any(char.isalnum() for char in word.group())]


def isolated_word_detail(segment: TranscriptSegment) -> TranscriptDetail | None:
    """Use a short measured native cue when it contains one lexical eojeol."""
    words = _lexical_words(segment["text"])
    level = segment.get("rmsDbfs")
    duration = segment["end"] - segment["start"]
    if len(words) != 1 or level is None or not 0 < duration <= ISOLATED_WORD_MAX_SECONDS + 1e-7:
        return None
    word = words[0]
    return {"start": segment["start"], "end": segment["end"], "text": word.group(), "rmsDbfs": level,
            "textStart": word.start(), "textEnd": word.end(), "timing": "single-cue"}


def _word_details(
    entry: dict,
    segment: TranscriptSegment,
    window: AudioWindow,
    samples: np.ndarray,
    vad_spans: tuple[VadSpan, ...] | None,
    special_token_start: int,
) -> list[TranscriptDetail]:
    phrase = segment["text"]
    raw = bytearray()
    token_spans = []
    for token in entry.get("tokens", []):
        if token["id"] >= special_token_start:
            continue
        # A Hangul character may straddle two or more BPE tokens.
        piece = token["text"].encode("utf-8", errors="surrogateescape")
        token_spans.append((len(raw), len(raw) + len(piece), token.get("offsets")))
        raw.extend(piece)
    if not raw or raw.strip() != phrase.encode("utf-8"):
        return []
    leading = len(raw) - len(raw.lstrip())
    positions = [leading]
    for character in phrase:
        positions.append(positions[-1] + len(character.encode("utf-8")))

    details: list[TranscriptDetail] = []
    for word in _lexical_words(phrase):
        letters = [index for index in range(word.start(), word.end()) if phrase[index].isalnum()]
        left, right = positions[letters[0]], positions[letters[-1] + 1]
        pieces = [(start, end, offsets) for start, end, offsets in token_spans if start < right and left < end]
        if not pieces or any(not offsets for _, _, offsets in pieces):
            continue
        if raw[pieces[0][0]:positions[word.start()]].strip() or raw[positions[word.end()]:pieces[-1][1]].strip():
            # A single token spanning multiple words does not give their separate times.
            continue
        starts = [offsets["from"] / 1000 for _, _, offsets in pieces]
        ends = [offsets["to"] / 1000 for _, _, offsets in pieces]
        if starts != sorted(starts) or ends != sorted(ends) or any(a > b or a < 0 for a, b in zip(starts, ends)):
            continue
        mapped = _source_offsets(starts[0], ends[-1], vad_spans)
        if mapped is None:
            continue
        start = max(segment["start"], round(window.start + mapped[0], 3))
        end = min(segment["end"], round(window.start + mapped[1], 3))
        if end <= start or (details and start < details[-1]["end"]):
            continue
        if not any(start < hi and lo < end for lo, hi in window.audible):
            continue
        level = _rms_dbfs(window, samples, start, end)
        if level is not None:
            details.append({"start": start, "end": end, "text": word.group(), "rmsDbfs": level,
                            "textStart": word.start(), "textEnd": word.end()})
    return details


def _emit_segments(
    window: AudioWindow,
    on_segment: Callable[[TranscriptSegment], None],
    *,
    detailed: bool = False,
    vad_spans: tuple[VadSpan, ...] | None = None,
) -> None:
    output = window.path.with_suffix(".wav.json")
    try:
        # whisper.cpp can emit an incomplete UTF-8 token in an otherwise valid cue.
        result = json.loads(output.read_text(encoding="utf-8", errors="surrogateescape"))
    except (OSError, ValueError) as error:
        raise RuntimeError(f"Whisper did not write a readable transcript: {error}") from error

    samples = None
    if detailed:
        with wave.open(str(window.original_pcm or window.path)) as audio:
            samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")
    special_token_start = 50257 if result.get("model", {}).get("multilingual", True) else 50256
    for entry in result["transcription"]:
        offsets = entry["offsets"]
        segment_start = max(window.start, window.start + offsets["from"] / 1000)
        segment_end = min(window.end, window.start + offsets["to"] / 1000)
        transcript = entry["text"].encode("utf-8", errors="surrogateescape").decode("utf-8", errors="replace").strip()
        support = [(start, end) for start, end in window.audible if segment_start < end and start < segment_end]
        if not transcript or segment_end <= segment_start or not support:
            continue
        start = max(window.start, round(max(segment_start, support[0][0]), 3))
        end = min(window.end, round(min(segment_end, support[-1][1]), 3))
        if end > start:
            segment: TranscriptSegment = {"start": start, "end": end, "text": transcript}
            if samples is not None:
                level = _rms_dbfs(window, samples, start, end)
                if level is not None:
                    segment["rmsDbfs"] = level
                details = _word_details(entry, segment, window, samples, vad_spans, special_token_start)
                if details:
                    segment["details"] = details
                elif (detail := isolated_word_detail(segment)) is not None:
                    segment["details"] = [detail]
            on_segment(segment)


def _transcribe_windows(
    cli: Path,
    model: Path,
    vad_model: Path | None,
    windows: list[AudioWindow],
    on_segment: Callable[[TranscriptSegment], None],
    on_seconds: Callable[[float], None],
    *,
    detailed: bool = False,
) -> None:
    args = [
        str(cli), "-m", str(model), "-l", "ko", "--print-progress",
        "--output-json-full" if detailed else "--output-json", "-t", str(min(4, os.cpu_count() or 1)),
    ]
    if os.environ.get("APPA_WHISPER_CPU") == "1":
        args.append("--no-gpu")
    if vad_model:
        args.extend([
            "--vad", "--vad-model", str(vad_model), "--vad-threshold", str(VAD_THRESHOLD),
            "--vad-min-speech-duration-ms", str(VAD_MIN_SPEECH_MS),
        ])
    args.extend(str(window.path) for window in windows)
    completed_seconds = 0.0
    next_output = 0
    current_path = None
    maps = {}
    log_tail: deque[str] = deque(maxlen=12)

    def emit(window):
        spans = tuple(maps.pop(str(window.path), ())) if vad_model else None
        _emit_segments(window, on_segment, detailed=detailed, vad_spans=spans)

    with INFERENCE_LOCK, subprocess.Popen(
        args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    ) as process:
        assert process.stderr is not None
        try:
            for line in process.stderr:
                if line.strip():
                    log_tail.append(line.strip())

                # The preceding output file has been closed when the next input starts.
                processing = INPUT_PATTERN.match(line)
                if processing:
                    current_path = processing.group(1)
                    while next_output < len(windows):
                        window = windows[next_output]
                        if not window.path.with_suffix(".wav.json").is_file():
                            break
                        emit(window)
                        completed_seconds += window.end - window.start
                        next_output += 1
                        on_seconds(completed_seconds)

                if detailed and vad_model and current_path is not None:
                    span = VAD_SPAN_PATTERN.match(line)
                    if span:
                        maps.setdefault(current_path, []).append(VadSpan(*map(float, span.groups())))

                progress = PROGRESS_PATTERN.search(line)
                if progress and next_output < len(windows):
                    window = windows[next_output]
                    fraction = min(100, int(progress.group(1))) / 100
                    on_seconds(completed_seconds + fraction * (window.end - window.start))

            if process.wait() != 0:
                raise RuntimeError("Local Whisper transcription failed. " + " ".join(log_tail))

            for window in windows[next_output:]:
                emit(window)
                completed_seconds += window.end - window.start
                on_seconds(completed_seconds)
        except BaseException:
            if process.poll() is None:
                process.kill()
            raise


def transcribe_track(
    audio_path: Path,
    ranges: list[tuple[float, float]],
    on_segment: Callable[[TranscriptSegment], None],
    on_progress: Callable[[float], None],
    *,
    rms_gate_dbfs: float | None = None,
    detailed: bool = True,
) -> None:
    """Transcribe active intervals and emit timestamps relative to the input media."""
    on_progress(0.0)
    windows = _audio_windows(ranges)
    if not windows:
        on_progress(1.0)
        return

    cli, model, ffmpeg = _runtime()
    vad_model = vad_model_path()
    total_seconds = sum(end - start for start, end in windows)
    completed_seconds = 0.0
    last_progress = 0.0

    def report_progress(seconds: float) -> None:
        nonlocal last_progress
        progress = min(1.0, (completed_seconds + seconds) / total_seconds)
        if progress > last_progress:
            last_progress = progress
            on_progress(progress)

    for index in range(0, len(windows), BATCH_WINDOW_COUNT):
        batch = windows[index:index + BATCH_WINDOW_COUNT]
        with tempfile.TemporaryDirectory(prefix="appa-review-speech-") as directory:
            prepared = []
            for i, (start, end) in enumerate(batch):
                output = Path(directory) / f"window-{i:02d}.wav"
                window = _write_window(ffmpeg, audio_path, start, end, output, rms_gate_dbfs)
                if window.end > window.start and window.audible:
                    prepared.append(window)
            if prepared:
                _transcribe_windows(cli, model, vad_model, prepared, on_segment, report_progress, detailed=detailed)

        report_progress(sum(end - start for start, end in batch))
        completed_seconds += sum(end - start for start, end in batch)

    if last_progress < 1.0:
        on_progress(1.0)
