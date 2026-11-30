"""Local review sessions, background analysis and resumable per-track transcription."""

import hashlib
import json
import logging
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from threading import Lock
from time import monotonic

import fcntl

from appa_review_analysis import gate_settings, list_sources, prepare_review, review_gate, source_revision
from appa_review_stt import SILENCE_FLOOR_DBFS
from appa_review_transcript import audible_transcript


CACHE = Path(__file__).resolve().parents[1] / "analysis_outputs" / "review"
ANALYSIS_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="review-analysis")
SPEECH_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="review-speech")
OVERLAP_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="review-overlap")
CACHE_VERSION = 2
GATE_BASELINE_VERSION = 2
TRANSCRIPT_INPUT_POLICY = "gate-enabled-v1"
TRANSCRIPT_DETAIL_POLICY = "whisper-words-rms-v1"
TRANSCRIPT_UPGRADE_FILENAME = "transcript-upgrade.json"
TRANSCRIPT_GROUPS_VERSION = 2
LEGACY_GATE_SETTINGS = {
    "noisePercentile": 20.0,
    "activePercentile": 95.0,
    "minDynamicRangeDb": 12.0,
    "activityThreshold": 0.7,
    "dominanceMargin": 0.15,
    "fallbackMinScore": 0.0,
    "rmsGateDbfs": -55.0,
    "offGapFillSeconds": 2.0,
    "minOnSeconds": 0.6,
    "preRollSeconds": 0.1,
    "releaseSeconds": 0.25,
    "chunkMinutes": 20.0,
    "rmsGateMode": "post",
}
ID_PATTERN = re.compile(r"[0-9a-f]{24}")
SEARCH_CACHE_LOCK = Lock()
PUBLIC_CUE_FIELDS = ("trackId", "start", "end", "text")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path, value):
    # Each writer holds the corresponding job lock. Readers see a complete snapshot.
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")), encoding="utf-8")
    os.replace(temp, path)


def session_dir(session_id):
    if not isinstance(session_id, str) or not ID_PATTERN.fullmatch(session_id):
        raise ValueError("분석 세션 ID가 올바르지 않습니다.")
    directory = CACHE / session_id
    if not (directory / "session.json").is_file():
        raise FileNotFoundError("분석 세션을 찾을 수 없습니다.")
    return directory


@contextmanager
def job_lock(directory, name):
    with (directory / (name + ".lock")).open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def enqueue(directory, name, pool, initialize, work):
    # A second server, tab or retry can attach to the same active job.
    lock = (directory / (name + ".worker")).open("a+b")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        return
    try:
        if not initialize():
            lock.close()
            return

        def run():
            try:
                work()
            finally:
                lock.close()

        pool.submit(run)
    except Exception:
        lock.close()
        raise


def stored_gate_settings(session):
    # Before the baseline was versioned, persisted intervals used the first defaults.
    fallback = LEGACY_GATE_SETTINGS if session.get("gateBaselineVersion", 1) == 1 else {}
    return gate_settings({**fallback, **session.get("gateSettings", {})})


def start_analysis(source_id, start, end):
    if not isinstance(source_id, str) or not all(type(t) is int or (type(t) is float and math.isfinite(t)) for t in (start, end)):
        raise ValueError("음원과 분석 구간을 확인해 주세요.")
    source = next((s for s in list_sources()["sources"] if s["id"] == source_id), None)
    if source is None:
        raise ValueError("선택한 음원 폴더를 찾을 수 없습니다.")
    if not 0 <= start < end <= source["duration"] + 0.001:
        raise ValueError("분석 구간이 음원 길이를 벗어났습니다.")
    start, end = round(start, 3), min(source["duration"], round(end, 3))
    if end - start < 0.2 - 1e-9:
        raise ValueError("분석 구간은 0.2초 이상이어야 합니다.")
    revision = source_revision(source_id)
    times = [int(t) if t == int(t) else t for t in (start, end)]
    signature = [CACHE_VERSION, source_id, revision, *times]
    session_id = hashlib.sha256(json.dumps(signature).encode()).hexdigest()[:24]
    directory = CACHE / session_id
    directory.mkdir(parents=True, exist_ok=True)
    defaults = gate_settings()
    state = {"id": session_id, "sourceId": source_id, "sourceLabel": source["label"], "revision": revision,
             "start": start, "end": end, "duration": end - start, "status": "analyzing", "progress": 0,
             "gateBaselineVersion": GATE_BASELINE_VERSION, "gateSettings": defaults}
    with job_lock(directory, "request"):
        process_analysis(directory, state)
        base = read_json(directory / "session.json")
    return {"id": gate_variant(base, defaults)["id"]}


def media_complete(directory, session):
    for track in session.get("tracks", []):
        try:
            if (directory / f"track{track['id']}.mp3").stat().st_size == 0:
                return False
        except FileNotFoundError:
            return False
    return bool(session.get("tracks"))


def process_analysis(directory, state, retry=True):
    path = directory / "session.json"

    def initialize():
        if path.exists():
            current = read_json(path)
            if current["status"] == "ready" and media_complete(directory, current):
                return False
            if current["status"] == "error" and not retry:
                return False
            state["gateBaselineVersion"] = current.get("gateBaselineVersion", 1)
            state["gateSettings"] = stored_gate_settings(current)
        state.pop("tracks", None)
        state.update(status="analyzing", progress=0)
        save_json(path, state)
        return True

    def work():
        try:
            def progress(amount, message=""):
                save_json(path, {**state, "progress": amount, "message": message})

            if state.get("revision") and source_revision(state["sourceId"]) != state["revision"]:
                raise ValueError("원본 파일이 바뀌었습니다. 음원을 다시 선택해 RMS를 분석해 주세요.")
            output = prepare_review(
                state["sourceId"], state["start"], state["end"], directory, progress, state["gateSettings"]
            )
            if state.get("revision") and source_revision(state["sourceId"]) != state["revision"]:
                raise ValueError("분석 도중 원본 파일이 바뀌었습니다. 구간을 다시 분석해 주세요.")
            save_json(path, {**state, **output, "progress": 1, "status": "ready"})
        except Exception as exc:
            logging.exception("Review analysis failed")
            save_json(path, {**state, "status": "error", "error": str(exc)})
            return

    enqueue(directory, "analysis", ANALYSIS_POOL, initialize, work)


def variant_session_info(base, variant):
    result = {**base, "id": variant["id"], "baseId": base["id"], "gateSettings": variant["gateSettings"]}
    if base["status"] == "ready":
        result["analysisEnd"] = variant["analysisEnd"]
        result["tracks"] = [
            {**track, "enabledIntervals": variant["enabledByTrack"][track["id"]]} for track in base["tracks"]
        ]
    return result


def session_info(session_id):
    directory = session_dir(session_id)
    session = read_json(directory / "session.json")
    if "baseId" in session:
        base = session_info(session["baseId"])
        if base["status"] == "ready" and "enabledByTrack" not in session:
            session = gate_variant(base, session["gateSettings"])
        return variant_session_info(base, session)
    if session["status"] == "analyzing" or (session["status"] == "ready" and not media_complete(directory, session)):
        with job_lock(directory, "request"):
            process_analysis(directory, session, retry=False)
        session = read_json(directory / "session.json")
    session["gateSettings"] = stored_gate_settings(session)
    session.setdefault("gateBaselineVersion", 1)
    return session


def transcript_view(packet, selection, base, media_directory):
    # Strict cues were decoded and validated against the selected track's enabled intervals.
    if not packet.get("segments") or packet.get("inputPolicy") == TRANSCRIPT_INPUT_POLICY:
        return packet
    if "baseId" in selection:
        gates = selection.get("enabledByTrack", {})
    else:
        gates = {t["id"]: t.get("enabledIntervals", []) for t in base.get("tracks", [])}
    speech = {}
    path = media_directory / "speech-activity-v1.json"
    # The saved activity map uses unamplified proxies. Very quiet gate presets
    # perform their own sensitivity-adjusted voice check during recognition.
    if path.is_file() and stored_gate_settings(selection)["rmsGateDbfs"] >= SILENCE_FLOOR_DBFS:
        saved = read_json(path)
        if (saved.get("version") == 1 and saved.get("baseId") == base["id"]
                and saved.get("revision") == base.get("revision")
                and set(saved.get("tracks", {})) == {track["id"] for track in base["tracks"]}):
            speech = saved["tracks"]
    cutoff = selection.get("analysisEnd", base.get("analysisEnd", base["duration"]))
    return audible_transcript(packet, gates, speech, cutoff)


def transcript_group_key(segments, base):
    cues = [{key: cue[key] for key in PUBLIC_CUE_FIELDS} for cue in segments]
    value = [base["id"], base.get("revision"), cues]
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def describe_transcript_search(transcript, base, media_directory):
    detail = transcript.get("detailPolicy") == TRANSCRIPT_DETAIL_POLICY
    running = transcript.get("status") == "running" and (detail or transcript.get("showingPrevious"))
    rms = (media_directory / "rms.npz").is_file() or any(
        cue.get("rmsDbfs") is not None for cue in transcript.get("segments", ())
    )
    return {
        "cue": "ready",
        "detail": "running" if running else "ready" if detail else "unavailable",
        "rms": "ready" if rms else "unavailable",
        "revision": transcript_group_key(transcript.get("segments", []), base),
    }


def public_cue(cue):
    fields = {key: cue[key] for key in PUBLIC_CUE_FIELDS}
    if cue.get("rmsDbfs") is not None:
        fields["rmsDbfs"] = cue["rmsDbfs"]
    return fields


class ReviewSearch:
    """Serve one stable ordered cue snapshot, with the lexical index built on demand."""

    def __init__(self, transcript, base, media_directory):
        self.cues = transcript.get("segments", [])
        self.base = base
        self.media_directory = media_directory
        self.capabilities = describe_transcript_search(transcript, base, media_directory)
        self.index = None
        self.lock = Lock()

    def get_index(self):
        from appa_review_search import SearchIndex

        with self.lock:
            if self.index is None:
                measurements = self.measurements()
                names = {track["id"]: track["name"] for track in self.base.get("tracks", [])}
                self.index = SearchIndex(self.cues, measurements, names)
            return self.index

    def measurements(self):
        from appa_review_analysis import _read_rms, _rms_identity
        from appa_review_overlap import _cached_power, _dbfs

        tracks = self.base.get("tracks", [])
        rms = None
        if any(cue.get("rmsDbfs") is None for cue in self.cues):
            identity = _rms_identity(
                self.base["sourceId"], self.base.get("revision", ""),
                self.base["start"], self.base["duration"], tracks,
            )
            rms = _read_rms(self.media_directory / "rms.npz", identity)
        powers = {} if rms is None else {
            track["id"]: 10 ** (row / 10) for track, row in zip(tracks, rms)
        }
        measurements = []
        for cue in self.cues:
            dbfs = cue.get("rmsDbfs")
            row = powers.get(cue["trackId"])
            if dbfs is None and row is not None:
                dbfs = _dbfs(_cached_power(row, [(cue["start"], cue["end"])]))
            measurements.append({"rmsDbfs": dbfs, "details": cue.get("details", [])})
        return measurements

    def search(self, query, mode, track_id, min_rms, offset, limit):
        revision = self.capabilities["revision"]
        if mode == "detail" and self.capabilities["detail"] != "ready":
            return {"status": self.capabilities["detail"], "revision": revision, "results": [], "total": 0}
        if not self.cues:
            return {"status": "ready", "revision": revision, "results": [], "total": 0}
        matches = self.get_index().search(query, mode=mode, track_id=track_id, min_rms=min_rms)
        results = matches[offset:offset + limit] if mode == "detail" else matches
        return {"status": "ready", "revision": revision, "results": results, "total": len(matches)}


def file_version(path):
    try:
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size, stat.st_ino
    except FileNotFoundError:
        return None


@lru_cache(maxsize=2)
def cached_review_search(directory, media_directory, versions):
    selection = read_json(directory / "session.json")
    base = read_json(media_directory / "session.json") if media_directory != directory else selection
    packet = read_transcript(directory / "transcript.json")
    return ReviewSearch(transcript_view(packet, selection, base, media_directory), base, media_directory)


def local_review_search(session_id):
    directory = session_dir(session_id)
    selection = read_json(directory / "session.json")
    media_directory = session_dir(selection["baseId"]) if "baseId" in selection else directory
    versions = tuple(file_version(path) for path in (
        directory / "transcript.json", directory / "session.json", media_directory / "session.json",
        media_directory / "speech-activity-v1.json", media_directory / "rms.npz",
    ))
    with SEARCH_CACHE_LOCK:
        return cached_review_search(directory, media_directory, versions)


def cached_transcript_groups(path):
    try:
        state = read_json(path)
    except (OSError, ValueError):
        return {}
    if isinstance(state, dict) and (state.get("status") == "error" or
            (state.get("status") == "ready" and isinstance(state.get("groups"), list))):
        return state
    return {}


def prepare_transcript_groups(path, segments, base, media_directory):
    """Cache the display order for exactly this ordered list of cues."""
    with job_lock(path.parent, "overlap"):
        state = cached_transcript_groups(path)
        if state.get("status") == "ready":
            return state
        try:
            from appa_review_analysis import _read_rms, _rms_identity
            from appa_review_overlap import compute_transcript_groups

            tracks = base["tracks"]
            identity = _rms_identity(base["sourceId"], base.get("revision", ""), base["start"], base["duration"], tracks)
            rms = _read_rms(media_directory / "rms.npz", identity)
            media = {track["id"]: media_directory / f"track{track['id']}.mp3" for track in tracks}
            groups = compute_transcript_groups(segments, tracks, media, rms)
            state = {"status": "ready", "groups": groups}
        except Exception:
            logging.exception("Review transcript overlap analysis failed")
            state = {"status": "error"}
        save_json(path, state)
        return state


def transcript_group_fields(directory, transcript, base, media_directory, *, schedule=False, prepare=False):
    segments = transcript.get("segments", [])
    if (transcript.get("status") != "ready" and not transcript.get("showingPrevious")
            or len({cue["trackId"] for cue in segments}) < 2):
        return {}
    key = transcript_group_key(segments, base)
    path = directory / f"transcript-groups-v{TRANSCRIPT_GROUPS_VERSION}-{key}.json"
    state = cached_transcript_groups(path)
    if prepare and state.get("status") != "ready":
        state = prepare_transcript_groups(path, segments, base, media_directory)
    if not state and schedule:
        enqueue(
            directory, "overlap", OVERLAP_POOL,
            lambda: not cached_transcript_groups(path),
            lambda: prepare_transcript_groups(path, segments, base, media_directory),
        )
        state = cached_transcript_groups(path)
        if not state:
            return {"overlapStatus": "running"}
    if state.get("status") == "ready":
        return {"overlapStatus": "ready", "groups": state["groups"]}
    if state.get("status") == "error":
        return {"overlapStatus": "error"}
    return {}


def load_shared_review(session_id):
    """Read a completed review without resuming or creating analysis jobs."""
    directory = session_dir(session_id)
    selection = read_json(directory / "session.json")
    if "baseId" in selection:
        media_directory = session_dir(selection["baseId"])
        base = read_json(media_directory / "session.json")
        if base.get("status") != "ready" or "enabledByTrack" not in selection:
            raise ValueError("게이트 구간 계산이 완료된 리뷰만 공유할 수 있습니다.")
        session = variant_session_info(base, selection)
    else:
        media_directory = directory
        base = selection
        session = selection
    if session.get("status") != "ready" or not session.get("tracks"):
        raise ValueError("RMS 분석이 완료된 리뷰만 공유할 수 있습니다.")

    transcript_path = directory / "transcript.json"
    if not transcript_path.is_file():
        raise ValueError("대사 전사가 완료된 리뷰만 공유할 수 있습니다.")
    transcript = read_json(transcript_path)
    if transcript.get("status") != "ready":
        raise ValueError("대사 전사가 완료된 리뷰만 공유할 수 있습니다.")
    transcript = transcript_view(transcript, selection, base, media_directory)

    media_directory = media_directory.resolve()
    media = {}
    tracks = []
    for track in session["tracks"]:
        track_id = track["id"]
        path = (media_directory / f"track{track_id}.mp3").resolve()
        if path.parent != media_directory or not path.is_file() or path.stat().st_size == 0:
            raise ValueError("리뷰의 재생용 오디오가 준비되지 않았습니다.")
        media[track_id] = path
        tracks.append({
            **{key: track[key] for key in ("id", "name", "duration", "waveform", "enabledIntervals") if key in track},
            "audioUrl": f"/api/review/audio?id={session_id}&track={track_id}",
        })

    valid_cues = [segment for segment in transcript["segments"] if segment["trackId"] in media]
    segments = [public_cue(cue) for cue in valid_cues]
    group_fields = {}
    if len(segments) == len(transcript["segments"]):
        group_fields = transcript_group_fields(directory, transcript, base, media_directory)
    search = ReviewSearch({**transcript, "segments": valid_cues}, base, media_directory)

    public_session = {
        key: session[key] for key in ("sourceId", "sourceLabel", "start", "end", "duration", "analysisEnd")
        if key in session
    }
    settings = stored_gate_settings(session)
    return {
        "id": session_id,
        "sources": {"sharedReviewId": session_id, "sources": [], "gateDefaults": settings},
        "session": {**public_session, "id": session_id, "status": "ready", "progress": 1,
                    "gateSettings": settings, "tracks": tracks},
        "transcripts": {
            "status": "ready", "progress": 1,
            **({"inputPolicy": transcript["inputPolicy"]} if "inputPolicy" in transcript else {}),
            **group_fields,
            "search": search.capabilities,
            "segments": segments,
        },
        "media": media,
        "search": search,
    }


def apply_gate(session_id, settings):
    if not isinstance(settings, dict):
        raise ValueError("적용할 게이트 설정을 확인해 주세요.")
    current = read_json(session_dir(session_id) / "session.json")
    base_id = current.get("baseId", session_id)
    resolved = gate_settings({**stored_gate_settings(current), **settings})
    base = session_info(base_id)
    if base["status"] != "ready":
        raise ValueError("RMS 분석이 완료된 후 구간을 계산할 수 있습니다.")
    return {"id": gate_variant(base, resolved)["id"]}


def gate_variant(base, settings):
    if settings == stored_gate_settings(base):
        return base
    base_id = base["id"]
    # Each parameter set has its own intervals and transcript but shares the base audio and waveform.
    signature = json.dumps(["review-gate-v1", base_id, settings], sort_keys=True, separators=(",", ":"))
    variant_id = hashlib.sha256(signature.encode()).hexdigest()[:24]
    directory = CACHE / variant_id
    directory.mkdir(parents=True, exist_ok=True)
    with job_lock(directory, "gate"):
        path = directory / "session.json"
        cached = path.is_file()
        variant = read_json(path) if cached else {"id": variant_id, "baseId": base_id, "gateSettings": settings}
        if base["status"] == "ready" and "enabledByTrack" not in variant:
            plan = review_gate(session_dir(base_id), base, settings)
            variant["analysisEnd"] = plan["analysisEnd"]
            variant["enabledByTrack"] = {track["id"]: track["enabledIntervals"] for track in plan["tracks"]}
            save_json(path, variant)
        elif not cached:
            save_json(path, variant)
    return variant


def media_path(session_id, track_id):
    directory = session_dir(session_id)
    session = read_json(directory / "session.json")
    if "baseId" in session:
        return media_path(session["baseId"], track_id)
    if not any(track["id"] == track_id for track in session.get("tracks", [])):
        raise FileNotFoundError("트랙을 찾을 수 없습니다.")
    return directory / f"track{track_id}.mp3"


def read_transcript(path):
    try:
        return read_json(path)
    except FileNotFoundError:
        return {}


def transcript_packets(directory):
    # Read the checkpoint first. Its removal follows publication of the ready transcript.
    upgrade = read_transcript(directory / TRANSCRIPT_UPGRADE_FILENAME)
    current = read_transcript(directory / "transcript.json")
    if (current.get("status") != "ready" or has_transcript_details(current)
            or upgrade.get("inputPolicy") != TRANSCRIPT_INPUT_POLICY):
        upgrade = {}
    return current, upgrade


def has_transcript_details(transcript):
    return (transcript.get("inputPolicy") == TRANSCRIPT_INPUT_POLICY
            and transcript.get("detailPolicy") == TRANSCRIPT_DETAIL_POLICY)


def start_transcription(session_id, *, resume_only=False):
    directory = session_dir(session_id)
    path = directory / "transcript.json"
    checkpoint = path
    state = {}
    session = {}

    def initialize():
        nonlocal checkpoint
        previous, upgrade = transcript_packets(directory)
        if previous.get("status") == "ready":
            if has_transcript_details(previous):
                return False
            checkpoint = directory / TRANSCRIPT_UPGRADE_FILENAME
            previous = upgrade
        if resume_only and previous.get("status") != "running":
            return False
        if not has_transcript_details(previous):
            previous = {}
        session.update(session_info(session_id))
        if session["status"] != "ready":
            raise ValueError("RMS 분석과 게이트 구간 계산이 먼저 완료되어야 합니다.")
        completed = [track["id"] for track in session["tracks"] if track["id"] in previous.get("completed", [])]
        state.update(status="running", inputPolicy=TRANSCRIPT_INPUT_POLICY, detailPolicy=TRANSCRIPT_DETAIL_POLICY,
                     completed=completed, activeTrack=None,
                     segments=[s for s in previous.get("segments", []) if s["trackId"] in completed],
                     progress=len(completed) / len(session["tracks"]))
        save_json(checkpoint, state)
        return True

    def work():
        try:
            from appa_review_stt import transcribe_track

            tracks = session["tracks"]
            for index, track in enumerate(tracks):
                track_id = track["id"]
                if track_id in state["completed"]:
                    continue
                state["activeTrack"] = track_id
                state["progress"] = index / len(tracks)
                save_json(checkpoint, state)
                last_write = monotonic()

                def publish(force=False):
                    nonlocal last_write
                    if force or monotonic() - last_write >= 1:
                        save_json(checkpoint, state)
                        last_write = monotonic()

                def add(segment):
                    start = max(0, float(segment["start"]))
                    end = min(session["duration"], float(segment["end"]))
                    text = str(segment["text"]).strip()
                    if start < end and text and any(lo <= start and end <= hi for lo, hi in ranges):
                        cue = {"trackId": track_id, "start": start, "end": end, "text": text}
                        if segment.get("rmsDbfs") is not None:
                            cue["rmsDbfs"] = segment["rmsDbfs"]
                        if "details" in segment:
                            cue["details"] = [
                                detail for detail in segment["details"]
                                if start <= detail["start"] < detail["end"] <= end
                            ]
                        state["segments"].append(cue)
                        publish()

                def progress(fraction):
                    state["progress"] = (index + max(0.0, min(1.0, fraction))) / len(tracks)
                    publish()

                cutoff = session.get("analysisEnd", session["duration"])
                ranges = [(s["start"], min(s["end"], cutoff)) for s in track["enabledIntervals"]
                          if s["start"] < cutoff]
                if ranges:
                    transcribe_track(
                        media_path(session_id, track_id), ranges, add, progress,
                        rms_gate_dbfs=session["gateSettings"]["rmsGateDbfs"], detailed=True,
                    )
                state["completed"].append(track_id)
                state["progress"] = (index + 1) / len(tracks)
                publish(True)
            state.update(status="ready", progress=1, activeTrack=None)
        except Exception as exc:
            logging.exception("Review transcription failed")
            state.update(status="error", error=str(exc), activeTrack=None)
            save_json(checkpoint, state)
            return
        try:
            media_directory = session_dir(session.get("baseId", session_id))
            base = read_json(media_directory / "session.json")
            transcript_group_fields(directory, state, base, media_directory, prepare=True)
        except Exception:
            logging.exception("Could not prepare review transcript groups")
        save_json(path, state)
        if checkpoint != path:
            checkpoint.unlink(missing_ok=True)

    with job_lock(directory, "speech-request"):
        enqueue(directory, "speech", SPEECH_POOL, initialize, work)
        current, upgrade = transcript_packets(directory)
    return {"status": upgrade.get("status", current.get("status", "idle"))}


def transcripts(session_id, *, include_search=False):
    directory = session_dir(session_id)
    result, upgrade = transcript_packets(directory)
    # Resume only a previously requested job if its worker was interrupted.
    if result.get("status") == "running" or upgrade.get("status") == "running":
        start_transcription(session_id, resume_only=True)
        result, upgrade = transcript_packets(directory)
    if not result:
        return {"status": "idle", "progress": 0, "segments": []}
    if upgrade.get("status") == "running":
        result.update(status="running", showingPrevious=True, progress=upgrade["progress"],
                      completed=upgrade["completed"], activeTrack=upgrade.get("activeTrack"))
    elif result.get("status") == "ready":
        if result.get("inputPolicy") != TRANSCRIPT_INPUT_POLICY:
            result["upgradeAvailable"] = True
        elif not has_transcript_details(result):
            result["detailUpgradeAvailable"] = True
        if upgrade.get("status") == "error":
            result["upgradeError"] = upgrade["error"]
    selection = read_json(directory / "session.json")
    media_directory = session_dir(selection["baseId"]) if "baseId" in selection else directory
    base = read_json(media_directory / "session.json") if media_directory != directory else selection
    view = transcript_view(result, selection, base, media_directory)
    response = {**view, **transcript_group_fields(directory, view, base, media_directory, schedule=True)}
    if include_search:
        response.update(search=describe_transcript_search(view, base, media_directory),
                        segments=[public_cue(cue) for cue in view.get("segments", [])])
    return response
