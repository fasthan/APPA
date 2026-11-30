"""Read-only audition for the approved overlap cases of a review."""

from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import logging
import math
from pathlib import Path
import re
from threading import Lock, Thread

import numpy as np

from appa_review_audio import CHUNK_FRAMES, SAMPLE_RATE, ReviewPCM, local_pcm_source, pcm_chunks
from appa_review_listen import MODEL as PILOT_MODEL, focus_rms_dbfs
from appa_review_listen_cache import load_order_check, load_saved_listening, save_listening


PILOT_ID = "e96e0d98f69c568076679acf"
PILOT_FILE = Path(__file__).resolve().parents[1] / "analysis_outputs/audio_prep_three_cases/test-results.json"
PILOT_SHA256 = "7fedb928d1934a0fa98a21470848dd63c7526449297dc241feeb0136fdb4b6da"
SUPPLEMENTAL_FILE = PILOT_FILE.with_name("supplemental-cases.json")
SUPPLEMENTAL_IDS = tuple(f"extra-{number:02}" for number in range(1, 8))
MISSING_LISTENING = "이 구간은 아직 저장된 Gemini 4 Hydrogen 청취 판정이 없습니다."
# Digest of channel-major signed LE16 samples, in each pilot's blind track order.
LIVE_CLIP_DIGESTS = {
    "49m": "952b2d6c773da2d29382d06853acc3a6cab73e4f787c6b4aac61e3e9bbe6ae8a",
    "92m": "3e3417e28b0627c48cbfff8d0e4c2490064b2ce86f8a97a40a3c4d64c41948a0",
    "164m": "79b7461f003328730c1a3d4ccdf6724fc862049cde171a0c46a6fa073e1babb0",
}
CASE_TITLES = {"49m": "49분대 누음", "92m": "1시간 32분대 누음", "164m": "2시간 44분대 동시 발화"}
DECISION_POLICY = "gemini_only"
CONTRIBUTIONS = {"meaningful", "none", "uncertain"}


class ListeningFailure(RuntimeError):
    """A listening error safe to show in the local review UI."""


class ListeningBatchPause(ListeningFailure):
    def __init__(self, message, retry_after):
        super().__init__(message)
        self.retry_after = retry_after


class ListeningCapacityFailure(ListeningBatchPause):
    missing_reason = "capacity"


class ListeningQuotaFailure(ListeningBatchPause):
    missing_reason = "quota"

    def __init__(self, message, retry_after, daily):
        super().__init__(message, retry_after)
        self.quota = {"retryAfter": retry_after, "daily": bool(daily)}


class RetryUnavailable(RuntimeError):
    """There is no matching finished live run with failed cases to retry."""


class AuditionBusy(RuntimeError):
    """Another audition is in progress."""


@dataclass(frozen=True)
class Pilot:
    session: dict
    source: ReviewPCM
    cases: tuple
    supplemental_status: str = "missing"


def _identity(path):
    meta = path.stat()
    return path, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns


def _approved_supplements(key, session, session_digest):
    if key is None:
        return (), "missing"
    path, _, size, *_ = key
    try:
        if size > 64 * 1024:
            raise ValueError
        data = json.loads(path.read_bytes())
        if data["reviewId"] != session["id"] or data["originalSessionSha256"] != session_digest:
            raise ValueError
        entries = data["cases"]
        if not isinstance(entries, list) or not 1 <= len(entries) <= len(SUPPLEMENTAL_IDS):
            raise ValueError
        if tuple(item["case"] for item in entries) != SUPPLEMENTAL_IDS[:len(entries)]:
            raise ValueError
        names = {track["name"] for track in session["tracks"]}
        result = []
        previous_end = 0
        for item in entries:
            start, end = item["clip"]
            left, right = item["focus"]
            spans = (start, left, right, end)
            if any(type(time) not in (float, int) or not math.isfinite(time)
                   or abs(round(time * SAMPLE_RATE) - time * SAMPLE_RATE) > 1e-5 for time in spans):
                raise ValueError
            if (not previous_end <= start < left < right < end <= session["duration"]
                    or end - start > 6.000001 or right - left < .5 - 1e-6
                    or min(left - start, end - right) < .025 - 1e-6):
                raise ValueError
            participants = item["tracks"]
            if (not isinstance(participants, list) or not 2 <= len(participants) <= 4
                    or len(set(participants)) != len(participants) or not set(participants) <= names):
                raise ValueError
            digest = item["pcmSha256"]
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError
            title = item.get("title", f"추가 검수 {len(result) + 1}")
            if not isinstance(title, str) or not 1 <= len(title.strip()) <= 120:
                raise ValueError
            case = {"case": item["case"], "title": title.strip(), "clip": [start, end], "focus": [left, right],
                    "tracks": participants, "pcmSha256": digest, "supplemental": True}
            group_id = item.get("groupId")
            if isinstance(group_id, str) and re.fullmatch(r"overlap-[0-9]{1,8}", group_id):
                case["groupId"] = group_id
            excerpt = item.get("excerpt")
            if isinstance(excerpt, str) and excerpt.strip():
                case["excerpt"] = excerpt.strip()[:200]
            result.append(case)
            previous_end = end
        return tuple(result), "ready"
    except (OSError, TypeError, KeyError, ValueError, OverflowError):
        logging.warning("Supplemental overlap manifest did not match the approved review")
        return (), "error"


@lru_cache(maxsize=2)
def _read_pilot(pilot_key, session_key, supplemental_key=None):
    raw = pilot_key[0].read_bytes()
    if hashlib.sha256(raw).hexdigest() != PILOT_SHA256:
        return None
    evidence = json.loads(raw)
    stored_session = session_key[0].read_bytes()
    session_digest = hashlib.sha256(stored_session).hexdigest()
    if (evidence["reviewId"] != PILOT_ID or evidence["model"] != PILOT_MODEL
            or session_digest != evidence["originalSessionSha256"]):
        return None
    session = json.loads(stored_session)
    if session["status"] != "ready" or "baseId" in session:
        return None
    tracks = session["tracks"]
    names = {track["name"] for track in tracks}
    cases = evidence["cases"]
    if len(names) != len(tracks) or tuple(case["case"] for case in cases) != tuple(CASE_TITLES):
        return None
    for case in cases:
        start, end = case["clip"]
        left, right = case["focus"]
        if (not 0 <= start < left < right < end <= session["duration"] or end - start > 6.000001
                or not 2 <= len(case["tracks"]) <= 4 or len(set(case["tracks"])) != len(case["tracks"])
                or not set(case["tracks"]) <= names):
            return None
    baseline = tuple({**case, "pcmSha256": LIVE_CLIP_DIGESTS[case["case"]]} for case in cases)
    supplemental, status = _approved_supplements(supplemental_key, session, session_digest)
    return Pilot(session, local_pcm_source(PILOT_ID), baseline + supplemental, status)


def audit_pilot(review_id):
    if review_id != PILOT_ID:
        return None
    from appa_review import session_dir

    try:
        try:
            supplemental_key = _identity(SUPPLEMENTAL_FILE)
        except FileNotFoundError:
            supplemental_key = None
        return _read_pilot(_identity(PILOT_FILE), _identity(session_dir(review_id) / "session.json"), supplemental_key)
    except (OSError, ValueError, TypeError, KeyError):
        return None


def live_available():
    from appa_review_listen import live_available as available

    return available()


def _provenance(listen):
    return {"listening": listen, "requestedModel": PILOT_MODEL, "model": PILOT_MODEL,
            "measurement": "review-pcm", "decisionPolicy": DECISION_POLICY}


def unavailable():
    return {"status": "unavailable", "cases": [], "message": "이 리뷰에는 검증된 겹침 시연 구간이 없습니다."}


def _case_view(case, track_by_name):
    start, end = case["clip"]
    focus_start, focus_end = case["focus"]
    return {"id": case["case"], "title": case.get("title") or CASE_TITLES[case["case"]], "start": start, "end": end,
            "supplemental": bool(case.get("supplemental")),
            **{key: case[key] for key in ("groupId", "excerpt") if key in case},
            "focusStart": focus_start, "focusEnd": focus_end, "status": "pending", "phase": None,
            "decisionPolicy": DECISION_POLICY, "rmsInPrompt": False, "mainReason": "",
            "reason": "", "patches": [], "evidence": [], "contributionEvidence": [],
            "tracks": [{"trackId": track_by_name[name]["id"], "name": name, "rmsDbfs": None,
                        "classification": None, "contribution": None, "action": "keep", "decisionReason": None,
                        "why": ""} for name in case["tracks"]]}


def _fetch_clip(pilot, case):
    first, last = (round(time * SAMPLE_RATE) for time in case["clip"])
    first_chunk = first // CHUNK_FRAMES
    last_chunk = (last - 1) // CHUNK_FRAMES
    channel_count = len(pilot.source.paths)
    decoded = [np.frombuffer(pcm_chunks.get(pilot.source, index), dtype="<i2").reshape(-1, channel_count)
               for index in range(first_chunk, last_chunk + 1)]
    start = first - first_chunk * CHUNK_FRAMES
    return np.concatenate(decoded)[start:start + last - first].T.astype(np.float64) / 32768


def _historical(case):
    comparisons = case.get("comparisons")
    if comparisons is None:
        return None
    names = {row["gemini"]["label"]: row["track"] for row in comparisons}
    return {"mainTrack": case["geminiMainTrack"], "tracks": {
        entry["track"]: {"classification": entry["gemini"]["classification"], "action": entry["gemini"]["action"],
                         "why": entry["gemini"]["why"], "spillFrom": names.get(entry["gemini"]["spill_from"])}
        for entry in comparisons}}


def _clip_digest(clip):
    return hashlib.sha256((clip * 32768).astype("<i2").tobytes()).hexdigest()


def _approved_digest(case):
    return case.get("pcmSha256") or LIVE_CLIP_DIGESTS.get(case["case"])


def _listening_cache_digest(case, pcm_digest):
    if not case.get("supplemental"):
        return pcm_digest
    clip_frames = [round(time * SAMPLE_RATE) for time in case["clip"]]
    focus_frames = [round(time * SAMPLE_RATE) for time in case["focus"]]
    identity = [PILOT_ID, case["case"], pcm_digest, clip_frames, focus_frames, case["tracks"]]
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _live(case, clip, *, model=None):
    import appa_review_listen as listening

    if _clip_digest(clip) != _approved_digest(case):
        raise ListeningFailure("현재 재생 PCM이 승인된 시연 음원과 일치하지 않습니다.")
    try:
        return listening.listen_to_case(deepcopy(case), clip, SAMPLE_RATE, model=model)
    except listening.ListenError as error:
        if isinstance(error, getattr(listening, "QuotaError", ())):
            raise ListeningQuotaFailure(str(error), error.retry_after, error.daily) from None
        if isinstance(error, getattr(listening, "UnavailableError", ())):
            raise ListeningCapacityFailure(str(error), error.retry_after) from None
        raise ListeningFailure(str(error)) from None


def _new_listening(case, clip):
    listening = _live(case, clip, model=PILOT_MODEL)
    if listening.get("listeningModel", PILOT_MODEL) != PILOT_MODEL:
        raise ListeningFailure("응답과 요청의 Gemini 모델 정보가 일치하지 않습니다.")
    if case.get("supplemental") and not _has_explicit_contributions(case, listening):
        raise ListeningFailure("추가 구간의 마이크별 자체 발화 판단을 확인할 수 없습니다.")
    return {**listening, "listeningModel": PILOT_MODEL}


def _has_explicit_contributions(case, listening):
    tracks = listening.get("tracks", {}) if isinstance(listening, dict) else {}
    return (isinstance(tracks, dict) and tracks.keys() == set(case["tracks"])
            and all(isinstance(row, dict) and row.get("contribution") in CONTRIBUTIONS for row in tracks.values()))


def _reused_listening(case, digest):
    if digest == _approved_digest(case):
        try:
            saved = load_saved_listening(case["case"], _listening_cache_digest(case, digest), PILOT_MODEL)
            if _has_explicit_contributions(case, saved) and saved["listeningModel"] == PILOT_MODEL:
                return saved, "saved_contribution"
        except Exception as exc:
            logging.warning("Could not reuse overlap listening response (%s)", type(exc).__name__)
    historical = _historical(case)
    return (historical, "historical") if historical is not None else (None, "missing")


def _apply_listening(case, tracks, clip, listening, listening_source="historical"):
    view = _case_view(case, tracks)
    main = listening.get("mainTrack")
    view["mainTrackId"] = tracks[main]["id"] if main in case["tracks"] else None
    clip_start = round(case["clip"][0] * SAMPLE_RATE)
    first, last = (round(time * SAMPLE_RATE) - clip_start for time in case["focus"])
    view["rmsInPrompt"] = listening.get("rmsInPrompt") is True
    view["mainReason"] = listening.get("mainReason", "") if view["rmsInPrompt"] else ""
    levels = (listening["focusRmsDbfs"] if view["rmsInPrompt"] else {
        name: focus_rms_dbfs(clip[index, first:last]) for index, name in enumerate(case["tracks"])
    })
    loudest = max(levels, key=levels.get)
    view["loudestTrackId"] = tracks[loudest]["id"] if levels[loudest] > -90 else None

    for row in view["tracks"]:
        name = row["name"]
        verdict = listening["tracks"][name]
        classification = verdict["classification"]
        contribution = verdict.get("contribution")
        action = verdict["action"]
        if (name == main or contribution in ("meaningful", "uncertain")
                or classification not in ("spill_only", "no_voice")
                or classification == "no_voice" and contribution != "none"):
            action = "keep"
        row.update(rmsDbfs=round(levels[name], 3), classification=classification, contribution=contribution,
                   why=verdict.get("why", ""), action=action, suggestedAction=action)
        reference = verdict.get("spillFrom")
        if reference in case["tracks"] and reference != name:
            row["referenceTrackId"] = tracks[reference]["id"]
        if action == "disable":
            row["decisionReason"] = "gemini_listening"
            view["patches"].append({"trackId": row["trackId"], "start": view["focusStart"], "end": view["focusEnd"],
                                    "edgeFadeMs": 5, "decisionReason": "gemini_listening"})

    muted = len(view["patches"])
    reason = (f"Gemini 청취 판단에 따라 B에서 판정 구간의 마이크 {muted}개를 음소거합니다." if muted
              else "Gemini 청취 판단에 따라 B에서 모든 마이크를 유지합니다.")
    return {**view, "status": "ready", "listeningSource": listening_source,
            "listeningModel": listening.get("listeningModel", PILOT_MODEL), "reason": reason}


class Audition:
    """One in-memory run, scoped separately to local and shared audiences."""

    def __init__(self):
        self.lock = Lock()
        self.packet = None
        self.pilot = None
        self.retrying = False

    @staticmethod
    def _initial(pilot, listen="historical", case_id=None, missing_only=False):
        tracks = {track["name"]: track for track in pilot.session["tracks"]}
        cases = [_case_view(case, tracks) for case in pilot.cases]
        for item in cases:
            if (case_id is not None and item["id"] != case_id
                    or case_id is None and listen == "live" and not missing_only and item["supplemental"]):
                item["status"] = "skipped"
        packet = {"status": "idle", "provenance": _provenance(listen), "selectedCaseId": case_id,
                  "missingOnly": missing_only, "supplementalStatus": pilot.supplemental_status, "cases": cases}
        if pilot.supplemental_status == "error":
            packet["supplementalError"] = "추가 검수 목록을 원본 리뷰와 대조할 수 없습니다."
        return packet

    @staticmethod
    def _snapshot(packet):
        cases = packet["cases"]
        statuses = [case["status"] for case in cases]
        total = len(statuses) - statuses.count("skipped")
        done = statuses.count("ready")
        missing = statuses.count("missing")
        models = sorted({case["listeningModel"] for case in cases if case.get("listeningModel")})
        provenance = {**packet["provenance"], "model": models[0] if len(models) == 1 else None, "models": models}
        return {**deepcopy(packet), "provenance": provenance, "selectedCount": total, "completedCount": done,
                "settledCount": done + statuses.count("error") + missing, "missingCount": missing,
                "supplementalCount": sum(case.get("supplemental", False) for case in cases),
                "liveCount": sum(case.get("listeningSource") == "live" and case["status"] == "ready" for case in cases),
                "savedCount": sum(case.get("listeningSource") == "saved_contribution" and case["status"] == "ready" for case in cases)}

    def get(self, pilot):
        if pilot is None:
            return unavailable()
        with self.lock:
            packet = self.packet if self.pilot is pilot else self._initial(pilot)
            return self._snapshot(packet)

    def start(self, pilot, listen, case_id=None, missing_only=False):
        if pilot is None:
            return unavailable()
        with self.lock:
            if self.packet is not None and self.packet["status"] == "running":
                if (self.pilot is pilot and self.packet["provenance"]["listening"] == listen
                        and self.packet.get("selectedCaseId") == case_id and self.packet.get("missingOnly", False) == missing_only):
                    return self._snapshot(self.packet)
                raise AuditionBusy
            if missing_only and not any(case.get("supplemental") for case in pilot.cases):
                raise ValueError("이 리뷰에 추가로 승인된 검수 구간이 없습니다.")
            packet = self._initial(pilot, listen, case_id, missing_only)
            selected = [index for index, case in enumerate(packet["cases"]) if case["status"] == "pending"]
            if not selected:
                raise ValueError("알 수 없는 시연 구간입니다.")
            self.pilot = pilot
            self.packet = packet
            return self._launch(pilot, listen, selected)

    def retry_failed(self, pilot):
        with self.lock:
            if (pilot is None or self.pilot is not pilot or self.packet is None
                    or self.packet["provenance"]["listening"] != "live"):
                raise RetryUnavailable
            if self.packet["status"] == "running" and self.retrying:
                return self._snapshot(self.packet)
            if self.packet["status"] != "error":
                raise RetryUnavailable
            failed = [i for i, item in enumerate(self.packet["cases"]) if item["status"] == "error" or item.get("refreshError")
                      or item["status"] == "missing" and item.get("missingReason") in ("capacity", "quota")]
            if not failed:
                raise RetryUnavailable

            tracks = {track["name"]: track for track in pilot.session["tracks"]}
            for index in failed:
                self.packet["cases"][index] = _case_view(pilot.cases[index], tracks)
            self.retrying = True
            return self._launch(pilot, "live", failed)

    def _launch(self, pilot, listen, case_indices):
        self.packet["status"] = "running"
        self.packet.pop("error", None)
        self.packet.pop("quota", None)
        self.packet.pop("retryAfter", None)
        self.packet.pop("retryReason", None)
        args = pilot, listen, case_indices, self.packet.get("missingOnly", False)
        Thread(target=self._run, args=args, name="overlap-audition", daemon=True).start()
        return self._snapshot(self.packet)

    def _update(self, index, update):
        with self.lock:
            self.packet["cases"][index].update(update)

    def _run(self, pilot, listen, case_indices, missing_only):
        tracks = {track["name"]: track for track in pilot.session["tracks"]}
        track_indices = {track["name"]: index for index, track in enumerate(pilot.session["tracks"])}
        pause = None
        for index in case_indices:
            case = pilot.cases[index]
            self._update(index, {"status": "running", "phase": "loading"})
            try:
                clip = _fetch_clip(pilot, case)[[track_indices[name] for name in case["tracks"]]]
                digest = _clip_digest(clip)
                if case.get("pcmSha256") and digest != _approved_digest(case):
                    raise ListeningFailure("현재 재생 PCM이 승인된 시연 음원과 일치하지 않습니다.")
                listening, source = None, "missing"
                if listen == "historical" or missing_only or digest == _approved_digest(case):
                    listening, source = _reused_listening(case, digest)
                use_live = listen == "live" and (not missing_only or case.get("supplemental")
                                                 and not (listening and listening.get("rmsInPrompt") is True))
                refresh_error = str(pause) if use_live and pause else None
                if use_live and pause is None:
                    self._update(index, {"phase": "listening", "listeningSource": "live", "listeningModel": PILOT_MODEL})
                    try:
                        listening = _new_listening(case, clip)
                        source = "live"
                    except ListeningFailure as error:
                        if listening is None:
                            raise
                        # Keep the saved assessment playable until a new one actually succeeds.
                        refresh_error = str(error)
                        if isinstance(error, ListeningBatchPause):
                            pause = error
                if listening is None:
                    reason = str(pause) if use_live and pause else MISSING_LISTENING
                    self._update(index, {"status": "missing", "phase": None, "listeningSource": "missing", "reason": reason,
                                         "missingReason": pause.missing_reason if use_live and pause else "unsaved"})
                    continue
                self._update(index, {"phase": "applying", "listeningSource": source,
                                     "listeningModel": listening.get("listeningModel", PILOT_MODEL)})
                decision = _apply_listening(case, tracks, clip, listening, source)
                if source in ("live", "saved_contribution"):
                    order_check = load_order_check(pilot.session.get("id"), case, digest, listening)
                    if order_check is not None:
                        decision["orderCheck"] = order_check
                if refresh_error:
                    decision["refreshError"] = refresh_error
                self._update(index, decision)
                if source == "live" and _has_explicit_contributions(case, listening):
                    try:
                        save_listening(case["case"], _listening_cache_digest(case, digest), listening)
                    except Exception as exc:
                        logging.warning("Could not save overlap listening response (%s)", type(exc).__name__)
            except Exception as exc:
                logging.warning("Overlap audition failed for %s (%s)", case["case"], type(exc).__name__)
                if isinstance(exc, ListeningBatchPause):
                    pause = exc
                reason = str(exc) if isinstance(exc, ListeningFailure) else "이 구간의 Gemini 청취 결과를 적용하지 못했습니다."
                self._update(index, {"status": "error", "phase": None,
                                     "listeningSource": "error", "reason": reason})
        with self.lock:
            self.retrying = False
            failed = any(case["status"] == "error" or case.get("refreshError") for case in self.packet["cases"])
            self.packet["status"] = "error" if failed else "ready"
            if failed:
                self.packet["error"] = "일부 시연 구간을 준비하지 못했습니다."
            if pause is not None:
                self.packet.update(retryAfter=pause.retry_after, retryReason=pause.missing_reason, error=str(pause))
                if isinstance(pause, ListeningQuotaFailure):
                    self.packet["quota"] = pause.quota


local_audition = Audition()
shared_audition = Audition()
