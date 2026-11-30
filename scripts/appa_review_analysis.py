"""Discover local WAV sessions and prepare bounded audio review clips."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryFile
from zipfile import BadZipFile

import fcntl
import numpy as np

from appa_gate_math import DEFAULT_PARAMS, compute_gate_plan
from appa_rms_decode import (
    ACTIVITY_HOP_SECONDS,
    ACTIVITY_SAMPLE_RATE,
    ACTIVITY_WINDOW_SECONDS,
)


SAMPLES_DIR = Path(__file__).resolve().parents[1] / "samples"
WAVEFORM_MIN_COLUMNS = 1200
WAVEFORM_MAX_COLUMNS = 60_000
WAVEFORM_COLUMNS_PER_SECOND = 8
PLAYBACK_RATE = 48000
SAMPLE_RATE = ACTIVITY_SAMPLE_RATE
WINDOW_SAMPLES = round(ACTIVITY_WINDOW_SECONDS * SAMPLE_RATE)
HOP_SAMPLES = round(ACTIVITY_HOP_SECONDS * SAMPLE_RATE)
RMS_CACHE_VERSION = 1
GATE_BOUNDS = {
    "activityThreshold": (0.1, 0.95),
    "dominanceMargin": (0, 0.5),
    "fallbackMinScore": (0, 0.95),
    "rmsGateDbfs": (-80, -25),
    "offGapFillSeconds": (0, 5),
    "minOnSeconds": (0, 2),
    "preRollSeconds": (0, 1),
    "releaseSeconds": (0, 1),
    "chunkMinutes": (0, 60),
    "noisePercentile": (0, 50),
    "activePercentile": (50, 100),
    "minDynamicRangeDb": (0, 40),
}


@dataclass(frozen=True)
class Track:
    id: str
    name: str
    path: Path
    duration: float
    offset: float
    size: int
    modified_ns: int


@dataclass(frozen=True)
class Source:
    id: str
    label: str
    tracks: tuple[Track, ...]

    @property
    def duration(self) -> float:
        return max(track.offset + track.duration for track in self.tracks)


def _display_name(value: str) -> str:
    return unicodedata.normalize("NFC", value)


def _track_name(path: Path) -> str:
    name = _display_name(path.stem)
    if name.endswith(" 복사본"):
        name = name.removesuffix(" 복사본")
        name = re.sub(r"^\d+\s+|_\d+$", "", name)
    return name or _display_name(path.stem)


def _id(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _binary(name: str) -> str:
    executable = shutil.which(name)
    if executable:
        return executable
    homebrew = Path("/opt/homebrew/bin") / name
    if homebrew.is_file():
        return str(homebrew)
    raise RuntimeError(f"{name} 실행 파일을 찾을 수 없습니다.")


@lru_cache(maxsize=256)
def _probe_audio(path: Path, size: int, modified_ns: int) -> tuple[float, float | None]:
    """Include file size and mtime in the probe cache key."""
    result = subprocess.run(
        [
            _binary("ffprobe"), "-v", "error", "-select_streams", "a:0",
            "-show_entries", "stream=duration,sample_rate:format_tags=time_reference",
            "-of", "json", str(path),
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode:
        return 0.0, None
    try:
        data = json.loads(result.stdout)
        stream = data["streams"][0]
        duration = float(stream["duration"])
    except (ValueError, KeyError, IndexError):
        return 0.0, None
    if not math.isfinite(duration) or duration <= 0:
        return 0.0, None

    try:
        reference = int(data["format"]["tags"]["time_reference"])
        offset = reference / int(stream["sample_rate"]) if reference >= 0 else None
    except (KeyError, ValueError, ZeroDivisionError):
        offset = None
    return duration, offset


def _discover() -> tuple[list[Source], list[str]]:
    root = Path(os.environ.get("APPA_REVIEW_SOURCES_DIR", SAMPLES_DIR)).expanduser()
    sources: list[Source] = []
    warnings: list[str] = []
    if not root.is_dir():
        return sources, warnings

    for directory in sorted(root.iterdir(), key=lambda path: _display_name(path.name).casefold()):
        if not directory.is_dir() or directory.name.startswith("."):
            continue
        source_id = _id(directory.name)
        label = _display_name(directory.name)
        candidates: list[tuple[Path, os.stat_result, float, float | None]] = []
        for path in sorted(directory.iterdir(), key=lambda path: _display_name(path.name).casefold()):
            if not path.is_file() or path.suffix.lower() != ".wav" or path.name.startswith("."):
                continue
            stat = path.stat()
            duration, clock_time = _probe_audio(path, stat.st_size, stat.st_mtime_ns)
            if duration == 0:
                warnings.append(f"{label} / {_display_name(path.name)} 파일의 오디오 길이를 확인할 수 없습니다.")
                continue
            candidates.append((path, stat, duration, clock_time))
        if candidates:
            # BWF time references are measured from midnight. Use the earliest
            # recorded track as zero, including when all tracks start at 01:00.
            origin = min((time for _, _, _, time in candidates if time is not None), default=0.0)
            tracks = tuple(
                Track(
                    _id(f"{source_id}/{path.name}"),
                    _track_name(path),
                    path,
                    duration,
                    time - origin if time is not None else 0.0,
                    stat.st_size,
                    stat.st_mtime_ns,
                )
                for path, stat, duration, time in candidates
            )
            sources.append(Source(source_id, label, tracks))
    return sources, warnings


def list_sources() -> dict:
    sources, warnings = _discover()
    default = next((source for source in sources if source.label == "미우새"), None)
    default = default or next(iter(sources), None)
    return {
        "sources": [
            {
                "id": source.id,
                "label": source.label,
                "duration": source.duration,
                "tracks": [
                    {"id": track.id, "name": track.name, "duration": track.duration, "offset": track.offset}
                    for track in source.tracks
                ],
            }
            for source in sources
        ],
        "defaultSourceId": default.id if default else None,
        **({"warnings": warnings} if warnings else {}),
    }


def _find_source(source_id: str) -> Source:
    sources, _ = _discover()
    for source in sources:
        if source.id == source_id:
            return source
    raise ValueError("선택한 오디오 소스를 찾을 수 없습니다.")


def _source_revision(source: Source) -> str:
    revision = hashlib.sha256(b"appa-review-v1\0")
    for track in source.tracks:
        revision.update(os.fsencode(track.path.resolve()))
        revision.update(f"\0{track.size}\0{track.modified_ns}\0".encode("ascii"))
    return revision.hexdigest()


def source_revision(source_id: str) -> str:
    return _source_revision(_find_source(source_id))


def _consume_audio(pipe, sample_count: int | None) -> tuple[np.ndarray, dict[str, list[float]] | None]:
    waveform_window = 0
    if sample_count is not None:
        columns = math.ceil(sample_count * WAVEFORM_COLUMNS_PER_SECOND / SAMPLE_RATE)
        columns = min(WAVEFORM_MAX_COLUMNS, max(WAVEFORM_MIN_COLUMNS, columns))
        waveform_window = max(1, math.ceil(sample_count / columns))
    rms_pending = np.empty(0, dtype=np.float32)
    wave_pending = np.empty(0, dtype=np.float32)
    rms_parts = []
    mins = []
    maxs = []

    for raw in iter(lambda: pipe.read(SAMPLE_RATE * 4 * 4), b""):
        samples = np.frombuffer(raw, dtype="<f4")
        rms_pending = np.concatenate((rms_pending, samples))
        if rms_pending.size >= WINDOW_SAMPLES:
            frames = np.lib.stride_tricks.sliding_window_view(rms_pending, WINDOW_SAMPLES)[::HOP_SAMPLES]
            rms_parts.append(np.mean(np.square(frames, dtype=np.float64), axis=1))
            rms_pending = rms_pending[len(frames) * HOP_SAMPLES:]

        if waveform_window:
            wave_pending = np.concatenate((wave_pending, samples))
            complete = wave_pending.size // waveform_window * waveform_window
            if complete:
                windows = wave_pending[:complete].reshape(-1, waveform_window)
                mins.extend(windows.min(axis=1))
                maxs.extend(windows.max(axis=1))
                wave_pending = wave_pending[complete:]

    if not rms_parts and rms_pending.size:
        rms_parts.append(np.array([np.mean(np.square(rms_pending, dtype=np.float64))]))
    if wave_pending.size:
        mins.append(wave_pending.min())
        maxs.append(wave_pending.max())
    if not rms_parts:
        raise RuntimeError("선택 구간에서 오디오를 읽을 수 없습니다.")

    power = np.concatenate(rms_parts)
    rms = np.round(10 * np.log10(power + 1e-12), 2)
    if not waveform_window:
        return rms, None
    waveform = {
        "mins": np.round(np.clip(np.asarray(mins, dtype=float), -1.0, 1.0), 4).tolist(),
        "maxs": np.round(np.clip(np.asarray(maxs, dtype=float), -1.0, 1.0), 4).tolist(),
    }
    return rms, waveform


def _prepare_track(track: Track, start: float, duration: float, target: Path | None) -> tuple[np.ndarray, dict | None]:
    end = start + duration
    track_end = track.offset + track.duration
    lead_samples = 0
    if start < track_end and end > track.offset:
        file_start = max(0.0, start - track.offset)
        overlap = min(end, track_end) - max(start, track.offset)
        source = ["-ss", f"{file_start:.6f}", "-t", f"{overlap:.6f}", "-i", str(track.path)]
        lead_samples = round(max(0.0, track.offset - start) * PLAYBACK_RATE)
    else:
        source = ["-f", "lavfi", "-i", f"anullsrc=r={PLAYBACK_RATE}:cl=mono"]
    filters = [f"aformat=sample_rates={PLAYBACK_RATE}:channel_layouts=mono"]
    if lead_samples:
        filters.append(f"adelay={lead_samples}S")
    filters.extend(["apad", f"atrim=duration={duration:.6f}"])
    graph = "[0:a:0]" + ",".join(filters)
    preview_args = []
    sample_count = None
    if target is not None:
        graph += ",asplit=2[preview][analysis]"
        preview_args = [
            "-map", "[preview]", "-ar", str(PLAYBACK_RATE), "-c:a", "libmp3lame", "-b:a", "64k",
            "-f", "mp3", str(target),
        ]
        sample_count = round(duration * SAMPLE_RATE)
    else:
        graph += "[analysis]"
    arguments = [
        _binary("ffmpeg"), "-hide_banner", "-v", "error", "-nostdin", "-y", *source,
        "-filter_complex", graph, *preview_args,
        "-map", "[analysis]", "-ar", str(SAMPLE_RATE), "-f", "f32le", "pipe:1",
    ]
    with TemporaryFile() as errors:
        with subprocess.Popen(arguments, stdout=subprocess.PIPE, stderr=errors) as process:
            try:
                rms, waveform = _consume_audio(process.stdout, sample_count)
            except BaseException:
                if process.poll() is None:
                    process.kill()
                raise
            if process.wait():
                raise RuntimeError(f"{track.name} 트랙의 오디오를 변환할 수 없습니다.")
    return rms, waveform


def _enabled_ranges(muted: list[dict[str, float]], duration: float) -> list[dict[str, float]]:
    """Keep the audio beyond the last complete RMS window enabled, as in Pro Tools."""
    cursor = 0.0
    enabled: list[dict[str, float]] = []
    for interval in muted:
        start = min(interval["start"], duration)
        if start > cursor:
            enabled.append({"start": cursor, "end": start})
        cursor = min(interval["end"], duration)
    if cursor < duration:
        enabled.append({"start": cursor, "end": duration})
    return enabled


def gate_settings(settings: dict | None = None) -> dict:
    """Validate all supplied gate controls and fill omitted values with defaults."""
    resolved = dict(DEFAULT_PARAMS)
    if settings is None:
        return resolved
    if not isinstance(settings, dict):
        raise ValueError("게이트 설정은 JSON 객체여야 합니다.")
    for key, value in settings.items():
        if key == "rmsGateMode":
            if not isinstance(value, str) or value not in ("post", "pre"):
                raise ValueError("RMS 하한 적용 순서를 확인해 주세요.")
        elif key in GATE_BOUNDS:
            lower, upper = GATE_BOUNDS[key]
            if type(value) not in (int, float) or not lower <= value <= upper:
                raise ValueError(f"{key} 값은 {lower}에서 {upper} 사이여야 합니다.")
            value = float(value) if value else 0.0
        else:
            raise ValueError(f"지원하지 않는 게이트 설정입니다. ({key})")
        resolved[key] = value
    return resolved


def _aligned_rms(rows: list[np.ndarray]) -> np.ndarray:
    frame_count = min(len(row) for row in rows)
    return np.vstack([row[:frame_count] for row in rows])


def _write_rms(path: Path, identity: dict, rows: np.ndarray) -> None:
    with NamedTemporaryFile(dir=path.parent, prefix=".rms-", suffix=".npz", delete=False) as file:
        temp_path = Path(file.name)
        try:
            np.savez_compressed(file, **identity, rms=rows)
            file.close()
            os.replace(temp_path, path)
        finally:
            temp_path.unlink(missing_ok=True)


def _read_rms(path: Path, identity: dict) -> np.ndarray | None:
    try:
        with np.load(path, allow_pickle=False) as cache:
            if not all(np.array_equal(cache[key], value) for key, value in identity.items()):
                return None
            rms = cache["rms"]
    except (OSError, ValueError, TypeError, KeyError, EOFError, BadZipFile):
        return None
    if rms.ndim != 2 or rms.shape[0] != len(identity["trackIds"]) or not rms.shape[1]:
        return None
    if rms.dtype != np.float64 or not np.isfinite(rms).all():
        return None
    return rms


def _rms_identity(source_id: str, revision: str, start: float, duration: float, tracks: list[dict]) -> dict:
    return {
        "version": RMS_CACHE_VERSION,
        "sourceId": source_id,
        "revision": revision,
        "start": start,
        "duration": duration,
        "trackIds": [track["id"] for track in tracks],
    }


def _gate_result(tracks: list[dict], rms: np.ndarray, duration: float, settings: dict) -> dict:
    starts = np.arange(rms.shape[1]) * ACTIVITY_HOP_SECONDS
    plan = compute_gate_plan(
        [track["id"] for track in tracks], rms, starts, ACTIVITY_HOP_SECONDS, duration, settings
    )
    return {
        "analysisEnd": min(duration, plan["range"]["end"]),
        "gateSettings": settings,
        "tracks": [
            {**track, "enabledIntervals": _enabled_ranges(plan["tracks"][track["id"]]["mutedIntervals"], duration)}
            for track in tracks
        ],
    }


def review_gate(base_dir: Path, base_session: dict, settings: dict | None) -> dict:
    """Build a gate plan from the base review's aligned RMS and playback assets."""
    resolved = gate_settings(settings)
    source_id = base_session["sourceId"]
    revision = base_session.get("revision")
    if not revision:
        raise ValueError("이 분석의 원본 기록을 확인할 수 없습니다. 같은 범위를 다시 분석해 주세요.")
    start = base_session["start"]
    duration = base_session["duration"]
    tracks = base_session["tracks"]
    identity = _rms_identity(source_id, revision, start, duration, tracks)
    path = base_dir / "rms.npz"
    with (base_dir / "rms.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        rms = _read_rms(path, identity)
        if rms is None:
            source = _find_source(source_id)
            if _source_revision(source) != revision or [track.id for track in source.tracks] != identity["trackIds"]:
                raise ValueError("원본 오디오가 바뀌었습니다. 같은 범위를 다시 분석해 주세요.")
            rms = _aligned_rms([_prepare_track(track, start, duration, None)[0] for track in source.tracks])
            if source_revision(source_id) != revision:
                raise ValueError("RMS를 준비하는 동안 원본이 바뀌었습니다. 같은 범위를 다시 분석해 주세요.")
            _write_rms(path, identity, rms)

    return _gate_result(tracks, rms, duration, resolved)


def prepare_review(
    source_id: str,
    start: float,
    end: float,
    session_dir: Path,
    on_progress: Callable[[float, str], None],
    settings: dict | None = None,
) -> dict:
    source = _find_source(source_id)
    revision = _source_revision(source)
    if not math.isfinite(start) or not math.isfinite(end) or not 0 <= start < end <= source.duration:
        raise ValueError("오디오 소스 내에서 시작 시간과 종료 시간을 선택해 주세요.")
    duration = end - start
    if duration < 1 / SAMPLE_RATE:
        raise ValueError("선택한 구간이 너무 짧습니다.")

    session_dir.mkdir(parents=True, exist_ok=True)
    tracks = []
    rms_by_track = []
    for index, track in enumerate(source.tracks):
        on_progress(index / (len(source.tracks) + 1), f"{track.name} 파형과 오디오 준비 중")
        target = session_dir / f"track{track.id}.mp3"
        rms, waveform = _prepare_track(track, start, duration, target)
        rms_by_track.append(rms)
        tracks.append({
            "id": track.id,
            "name": track.name,
            "waveform": waveform,
            "audioUrl": f"/api/review/audio?id={session_dir.name}&track={track.id}",
        })

    on_progress(len(tracks) / (len(tracks) + 1), "RMS 게이트 구간 계산 중")
    rms = _aligned_rms(rms_by_track)
    result = _gate_result(tracks, rms, duration, gate_settings(settings))
    with (session_dir / "rms.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if source_revision(source_id) != revision:
            raise ValueError("분석 도중 원본 파일이 바뀌었습니다. 구간을 다시 분석해 주세요.")
        _write_rms(session_dir / "rms.npz", _rms_identity(source_id, revision, start, duration, tracks), rms)

    on_progress(1.0, "오디오 검수 준비 완료")
    return {
        "start": start,
        "duration": duration,
        "sourceLabel": source.label,
        **result,
    }
