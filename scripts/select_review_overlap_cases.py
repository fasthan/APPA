"""Reproduce the seven editorially selected overlap windows from the pinned APPA review."""

import argparse
from hashlib import sha256
from itertools import combinations
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
from scipy.signal import butter, correlate, sosfiltfilt

from appa_review import TRANSCRIPT_GROUPS_VERSION, session_dir, transcript_group_key
from appa_review_audio import SAMPLE_RATE
from appa_review_overlap import _normalize
from appa_review_overlap_demo import PILOT_ID, SUPPLEMENTAL_FILE, _clip_digest, _fetch_clip, audit_pilot


# These anchors preserve a spread of time, track counts, word matches, and waveform agreement.
SELECTION = (
    ("overlap-1002", (1002, 2550, 3506), "아니, 그러니까 웨이트"),
    ("overlap-2606", (2606, 3591), "강의 같은 게 있어서"),
    ("overlap-2778", (313, 1369, 2776, 3816), "이게 어쩔 수 없이 하게 돼요"),
    ("overlap-2943", (2943, 4288), "옆으로 쓱 지나가는데"),
    ("overlap-3049", (1911, 3049, 4404), "옆에 타면 저렇게 해 주신다고"),
    ("overlap-677", (677, 2171, 3229, 4657), "거의 사람이에요, 사람"),
    ("overlap-822", (822, 2369, 4910), "정확하게 얘기"),
)
BAND_HZ = (200, 4000)
MAX_LAG_MS = 20
BANDPASS = butter(4, BAND_HZ, btype="bandpass", fs=SAMPLE_RATE, output="sos")


def track_checks(pcm, names):
    rms = np.sqrt(np.mean(pcm * pcm, axis=1))
    levels = {name: round(float(20 * np.log10(max(value, 1e-12))), 2) for name, value in zip(names, rms, strict=True)}
    band = sosfiltfilt(BANDPASS, pcm, axis=1)
    norms = np.linalg.norm(band, axis=1)
    center = band.shape[1] - 1
    lag = SAMPLE_RATE * MAX_LAG_MS // 1000
    pairs = []
    for a, b in combinations(range(len(names)), 2):
        match = np.abs(correlate(band[a], band[b], method="fft")[center - lag:center + lag + 1])
        peak = int(np.argmax(match))
        pairs.append({"tracks": [names[a], names[b]],
                      "absCorrelation": round(float(match[peak] / (norms[a] * norms[b])), 4),
                      "absLagMs": round(abs(peak - lag) * 1000 / SAMPLE_RATE, 3)})
    return levels, pairs


def make_manifest():
    pilot = audit_pilot(PILOT_ID)
    if pilot is None:
        raise ValueError("The original reviewed session and audit do not match their pinned revisions")
    session = pilot.session
    directory = session_dir(PILOT_ID)
    session_bytes = (directory / "session.json").read_bytes()
    transcript_bytes = (directory / "transcript.json").read_bytes()
    transcript = json.loads(transcript_bytes)
    segments = transcript["segments"]
    key = transcript_group_key(segments, session)
    group_path = directory / f"transcript-groups-v{TRANSCRIPT_GROUPS_VERSION}-{key}.json"
    group_bytes = group_path.read_bytes()
    group_packet = json.loads(group_bytes)
    if transcript["status"] != "ready" or group_packet["status"] != "ready":
        raise ValueError("The transcript and its overlap groups must already be ready")
    groups = {group["id"]: group for group in group_packet["groups"]}
    tracks = {track["id"]: (index, track) for index, track in enumerate(session["tracks"])}
    historical = [case["clip"] for case in pilot.cases if not case.get("supplemental")]
    cases = []
    for number, (group_id, indices, excerpt) in enumerate(SELECTION, 1):
        member_set = set(indices)
        links = [link for link in groups[group_id]["links"] if {link["first"], link["second"]} <= member_set]
        related = {index for link in links for index in (link["first"], link["second"])}
        cues = [segments[index] for index in indices]
        channels, lane_tracks = zip(*(tracks[cue["trackId"]] for cue in cues), strict=True)
        names = [track["name"] for track in lane_tracks]
        left, right = (max(cue["start"] for cue in cues), min(cue["end"] for cue in cues))
        if (related != member_set or len(set(channels)) != len(channels) or right - left < .5
                or not any(_normalize(excerpt) in _normalize(cue["text"]) for cue in cues)
                or not all(link["evidence"]["overlapStart"] <= left <= right <= link["evidence"]["overlapEnd"] for link in links)):
            raise ValueError(f"{group_id} no longer identifies the selected concurrent cues")
        start = round((left + right) / 2 - 3, 3)
        end = round(start + 6, 3)
        if (not 0 <= start < left < right < end <= session["duration"]
                or any(start < old_end and old_start < end for old_start, old_end in historical)
                or cases and start < cases[-1]["clip"][1]):
            raise ValueError(f"{group_id} does not have an isolated six-second audition range")
        if not all(any(span["start"] <= left and right <= span["end"] for span in track["enabledIntervals"])
                   for track in lane_tracks):
            raise ValueError(f"{group_id} does not have an enabled gate on every participating track")

        pcm = _fetch_clip(pilot, {"clip": [start, end]})[list(channels)]
        offset = round(start * SAMPLE_RATE)
        focus_pcm = pcm[:, round(left * SAMPLE_RATE) - offset:round(right * SAMPLE_RATE) - offset]
        levels, pairs = track_checks(focus_pcm, names)
        hour, minute = divmod(int(left // 60), 60)
        time_label = f"{hour}시간 {minute}분대" if hour else f"{minute}분대"
        cases.append({
            "case": f"extra-{number:02d}", "title": f"{time_label} {len(names)}개 마이크 겹침",
            "clip": [start, end], "focus": [left, right], "tracks": names, "pcmSha256": _clip_digest(pcm),
            "groupId": group_id, "excerpt": excerpt,
            "selectionEvidence": {
                "cues": [{"index": index, "track": name, "start": cue["start"], "end": cue["end"], "text": cue["text"]}
                         for index, name, cue in zip(indices, names, cues, strict=True)],
                "links": links, "focusRmsDbfs": levels, "waveformPairs": pairs,
                "contextGateEdges": [{"track": track["name"], "time": span[edge], "edge": edge}
                                     for track in lane_tracks for span in track["enabledIntervals"]
                                     for edge in ("start", "end") if start < span[edge] < end],
            },
        })
    return {
        "reviewId": PILOT_ID, "originalSessionSha256": sha256(session_bytes).hexdigest(),
        "transcriptSha256": sha256(transcript_bytes).hexdigest(), "groupCache": group_path.name,
        "groupCacheSha256": sha256(group_bytes).hexdigest(), "sampleRate": SAMPLE_RATE,
        "pcmHashFormat": "channel-major little-endian signed 16-bit review PCM over clip",
        "correlationBandHz": BAND_HZ, "maxCorrelationLagMs": MAX_LAG_MS, "cases": cases,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true", help="Rebuild and compare with the saved manifest without writing it")
    args = parser.parse_args()
    manifest = make_manifest()
    data = json.dumps(manifest, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    if args.verify:
        if SUPPLEMENTAL_FILE.read_text(encoding="utf-8") != data:
            parser.error("The supplemental manifest differs from the reproduced manifest")
    else:
        with NamedTemporaryFile(dir=SUPPLEMENTAL_FILE.parent, prefix=".supplemental-cases-", delete=False) as output:
            try:
                output.write(data.encode())
                output.flush()
                os.replace(output.name, SUPPLEMENTAL_FILE)
            finally:
                Path(output.name).unlink(missing_ok=True)
    print(f"{len(manifest['cases'])} cases: {SUPPLEMENTAL_FILE}")


if __name__ == "__main__":
    main()
