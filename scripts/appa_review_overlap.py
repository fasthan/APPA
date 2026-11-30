"""Group overlapping, text-similar transcript cues and rank by measured RMS."""

from __future__ import annotations

import math
import shutil
import subprocess
import unicodedata
from collections import defaultdict
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np

from appa_rms_decode import ACTIVITY_HOP_SECONDS, ACTIVITY_SAMPLE_RATE, ACTIVITY_WINDOW_SECONDS


MIN_OVERLAP = 0.5
MIN_SHORTER_OVERLAP = 0.60
MIN_NORMALIZED_CHARS = 8
MIN_MATCHED_CHARS = 7
MIN_TEXT_SIMILARITY = 0.65
DECODER_PREROLL_SECONDS = 0.25
EPSILON = 1e-7


@dataclass(frozen=True)
class Cue:
    index: int
    track: str
    start: float
    end: float
    normalized: str


@dataclass(frozen=True)
class Match:
    first: Cue
    second: Cue
    start: float
    end: float
    overlap_fraction: float
    similarity: float
    matched: int


def _normalize(text: str) -> str:
    return "".join(character for character in unicodedata.normalize("NFC", text).casefold() if character.isalnum())


def _candidates(segments, track_ids):
    cues = []
    for index, row in enumerate(segments):
        track, text = row.get("trackId"), row.get("text")
        start, end = row.get("start"), row.get("end")
        if track not in track_ids or not isinstance(text, str):
            continue
        if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in (start, end)):
            continue
        if not 0 <= start < end or end - start + EPSILON < MIN_OVERLAP:
            continue
        normalized = _normalize(text)
        if len(normalized) >= MIN_NORMALIZED_CHARS:
            cues.append(Cue(index, track, start, end, normalized))

    active = []
    for next_cue in sorted(cues, key=lambda cue: (cue.start, cue.end, cue.index)):
        active = [cue for cue in active if cue.end + EPSILON >= next_cue.start + MIN_OVERLAP]
        for cue in active:
            if cue.track == next_cue.track:
                continue
            start, end = next_cue.start, min(cue.end, next_cue.end)
            overlap = end - start
            shorter_duration = min(cue.end - cue.start, next_cue.end - next_cue.start)
            if overlap + EPSILON < MIN_OVERLAP or overlap / shorter_duration + EPSILON < MIN_SHORTER_OVERLAP:
                continue
            blocks = SequenceMatcher(None, cue.normalized, next_cue.normalized, autojunk=False).get_matching_blocks()
            matched = sum(block.size for block in blocks)
            shorter_text = min(len(cue.normalized), len(next_cue.normalized))
            similarity = 2 * matched / (len(cue.normalized) + len(next_cue.normalized))
            strong_text = matched >= MIN_MATCHED_CHARS and similarity + EPSILON >= MIN_TEXT_SIMILARITY
            partial_text = matched >= 6 and matched / shorter_text >= 0.50 and max(block.size for block in blocks) >= 4
            if strong_text or partial_text:
                yield Match(cue, next_cue, start, end, overlap / shorter_duration, similarity, matched)
        active.append(next_cue)


def _merge_intervals(intervals):
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _cached_power(row, intervals):
    """Integrate sliding RMS-frame power over the selected times."""
    hop = ACTIVITY_HOP_SECONDS
    # Treat each cached frame as representative of one hop around its center.
    first_boundary = (ACTIVITY_WINDOW_SECONDS - hop) / 2
    cache_end = (len(row) - 1) * hop + ACTIVITY_WINDOW_SECONDS
    total_power = 0.0
    total_time = 0.0
    for start, end in intervals:
        if end > cache_end + EPSILON:
            return None
        left = min(len(row) - 1, max(0, math.floor((start - first_boundary) / hop)))
        right = min(len(row), max(left + 1, math.ceil((end - first_boundary) / hop)))
        starts = first_boundary + np.arange(left, right) * hop
        ends = starts + hop
        if left == 0:
            starts[0] = 0.0
        if right == len(row):
            ends[-1] = cache_end
        weights = np.maximum(0, np.minimum(end, ends) - np.maximum(start, starts))
        total_power += float(np.dot(row[left:right], weights))
        total_time += float(weights.sum())
    return total_power / total_time if total_time > 0 else None


def _read_pcm(ffmpeg, path, start, end):
    seek = max(0.0, start - DECODER_PREROLL_SECONDS)
    trim = f"atrim=start={start - seek:.6f}:end={end - seek:.6f},asetpts=PTS-STARTPTS"
    try:
        result = subprocess.run(
            [ffmpeg, "-nostdin", "-v", "error", "-ss", f"{seek:.6f}", "-i", str(path), "-map", "0:a:0",
             "-af", trim, "-ac", "1", "-ar", str(ACTIVITY_SAMPLE_RATE), "-f", "f32le", "pipe:1"],
            check=True, capture_output=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return np.frombuffer(result.stdout, dtype="<f4").astype(np.float64)


def _pcm_power(ffmpeg, path, intervals):
    total_power, total_samples = 0.0, 0
    for start, end in intervals:
        samples = _read_pcm(ffmpeg, path, start, end)
        if samples is None or not samples.size:
            return None
        power = float(np.dot(samples, samples))
        if not math.isfinite(power):
            return None
        total_power += power
        total_samples += samples.size
    return total_power / total_samples if total_samples else None


def _dbfs(power):
    return None if power is None else round(10 * math.log10(max(power, 1e-12)), 3)


def _link(match):
    first, second = sorted((match.first.index, match.second.index))
    return {
        "first": first,
        "second": second,
        "evidence": {
            "overlapStart": round(match.start, 3),
            "overlapEnd": round(match.end, 3),
            "overlapSeconds": round(match.end - match.start, 3),
            "overlapFraction": round(match.overlap_fraction, 4),
            "textSimilarity": round(match.similarity, 4),
            "matchedChars": match.matched,
        },
    }


def compute_transcript_groups(
    segments: Sequence[Mapping],
    tracks: Sequence[Mapping],
    media_paths: Mapping[str, Path | str],
    rms: np.ndarray | None = None,
) -> list[dict]:
    """Group all text/time candidates and preserve each direct match.

    An index's RMS covers the union of its own direct links' overlap times.
    Cached rows are dBFS in track order with APPA's 0.2 s windows and
    0.1 s hop. When no suitable cache exists, decode the aligned media only
    for those intervals. Missing measurements cannot remove graph members.
    The winner and related order use measured power, then original index.
    """
    rows = {track["id"]: index for index, track in enumerate(tracks)}
    matches = list(_candidates(segments, rows))
    if not matches:
        return []

    neighbors = defaultdict(set)
    intervals = defaultdict(list)
    track_by_index = {}
    links = defaultdict(list)
    for match in matches:
        first, second = match.first.index, match.second.index
        neighbors[first].add(second)
        neighbors[second].add(first)
        for cue in (match.first, match.second):
            intervals[cue.index].append((match.start, match.end))
            track_by_index[cue.index] = cue.track
        link = _link(match)
        links[link["first"]].append(link)

    power_rows = None
    if rms is not None:
        dbfs = np.asarray(rms)
        if dbfs.ndim == 2 and dbfs.shape[0] == len(tracks) and dbfs.shape[1] and np.isfinite(dbfs).all():
            power_rows = 10 ** (dbfs / 10)

    ffmpeg = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    ffmpeg_available = Path(ffmpeg).is_file()
    measurements = {}
    pending = []
    for index, spans in intervals.items():
        track = track_by_index[index]
        union = _merge_intervals(spans)
        power = _cached_power(power_rows[rows[track]], union) if power_rows is not None else None
        if power is not None:
            measurements[index] = (power, "cached-rms")
        elif ffmpeg_available and track in media_paths:
            pending.append((index, media_paths[track], union))
        else:
            measurements[index] = (None, None)

    def decode(pending_cue):
        index, media_path, union = pending_cue
        power = _pcm_power(ffmpeg, media_path, union)
        return index, (power, "decoded-pcm" if power is not None else None)

    if pending:
        with ThreadPoolExecutor(max_workers=4) as pool:
            measurements.update(pool.map(decode, pending))

    def rank(index):
        power, _ = measurements[index]
        return (power is None, -power if power is not None else 0, index)

    unvisited = set(neighbors)
    groups = []
    for index in sorted(neighbors):
        if index not in unvisited:
            continue
        component = []
        stack = [index]
        unvisited.remove(index)
        while stack:
            member = stack.pop()
            component.append(member)
            for other in neighbors[member] & unvisited:
                unvisited.remove(other)
                stack.append(other)
        primary, *related = sorted(component, key=rank)
        primary_power, primary_source = measurements[primary]
        groups.append({
            "id": f"overlap-{primary}",
            "primary": primary,
            "rmsDbfs": _dbfs(primary_power),
            "rmsSource": primary_source,
            "rmsBasis": "incident-overlap-union",
            "related": [
                {"index": member, "kind": "candidate",
                 "rmsDbfs": _dbfs(measurements[member][0]), "rmsSource": measurements[member][1]}
                for member in related
            ],
            "links": [
                link for member in sorted(component)
                for link in sorted(links[member], key=lambda link: link["second"])
            ],
        })
    return sorted(groups, key=lambda group: group["primary"])
