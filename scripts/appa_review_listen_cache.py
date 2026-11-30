"""Reuse a completed focus-only microphone assessment when reviewing the same audio."""

import json
import math
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from appa_review_listen import CLASSES, MODEL, NO_OWN_VOICE, OWN_VOICE, RMS_POLICY, allowed_listening_model


CACHE_DIR = Path(__file__).resolve().parents[1] / "analysis_outputs/audio_prep_three_cases/listening"
POLICY = "focus-own-contribution-v1"
ORDER_CHECK_CASE = "extra-05"
ORDER_CHECK_MAX_BYTES = 16 * 1024


def _usable(answer):
    if not isinstance(answer, dict) or not isinstance(answer.get("tracks"), dict):
        return False
    tracks = answer["tracks"]
    return (2 <= len(tracks) <= 4 and (answer.get("mainTrack") is None or answer["mainTrack"] in tracks)
            and all(isinstance(row, dict) and row.get("contribution") in ("meaningful", "none", "uncertain")
                    and row.get("action") in ("disable", "keep") and isinstance(row.get("why"), str)
                    and isinstance(row.get("classification"), str) for row in tracks.values()))


def _answer_policy(answer):
    if not answer.get("rmsInPrompt") and answer.get("promptPolicy", POLICY) == POLICY:
        return POLICY
    values = answer.get("focusRmsDbfs")
    if (answer.get("rmsInPrompt") is True and answer.get("promptPolicy") == RMS_POLICY
            and isinstance(answer.get("mainReason"), str) and answer["mainReason"].strip()
            and isinstance(values, dict) and values.keys() == answer["tracks"].keys()
            and all(type(value) in (int, float) and math.isfinite(value) for value in values.values())):
        return RMS_POLICY
    return None


def _path(case_id, digest):
    if not re.fullmatch(r"(?:[0-9]{1,4}m|extra-0[1-7])", case_id) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("청취 기록의 구간 또는 음원이 올바르지 않습니다.")
    return CACHE_DIR / f"{case_id}.json"


def load_saved_listening(case_id, digest, model=MODEL):
    legacy_path = _path(case_id, digest)
    if not allowed_listening_model(model, case_id.startswith("extra-")):
        raise ValueError("이 구간에 요청할 수 없는 Gemini 모델입니다.")
    model_dir = CACHE_DIR / model
    candidates = ((model_dir / RMS_POLICY / legacy_path.name, RMS_POLICY),
                  (model_dir / legacy_path.name, POLICY), (legacy_path, POLICY))
    for path, policy in candidates:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            answer = record["answer"]
            if (record["policy"] == policy and record["model"] == model
                    and record["case"] == case_id and record["pcmSha256"] == digest and _usable(answer)
                    and _answer_policy(answer) == policy and answer.get("listeningModel", MODEL) == model):
                return {**answer, "listeningModel": model}
        except (OSError, KeyError, TypeError, ValueError):
            continue
    return None


def load_order_check(review_id, case, pcm_digest, answer):
    """Return the comparison for this approved clip and exact current assessment."""
    if (not isinstance(review_id, str) or case["case"] != ORDER_CHECK_CASE or not case.get("supplemental")
            or pcm_digest != case.get("pcmSha256")):
        return None
    names = case["tracks"]
    try:
        with (CACHE_DIR / f"{ORDER_CHECK_CASE}-order-check.json").open("rb") as file:
            raw = file.read(ORDER_CHECK_MAX_BYTES + 1)
        if len(raw) > ORDER_CHECK_MAX_BYTES:
            return None
        record = json.loads(raw)
        model = record["model"]
        if (record["reviewId"] != review_id or record["case"] != ORDER_CHECK_CASE
                or record["pcmSha256"] != pcm_digest or record["focus"] != case["focus"]
                or record["firstOrder"] != names or record["reversedOrder"] != names[::-1]
                or model != answer["listeningModel"] or not allowed_listening_model(model, supplemental=True)
                or record["firstAnswer"] != answer):
            return None
        reversed_answer = record["reversedAnswer"]
        if (not _usable(reversed_answer) or reversed_answer["listeningModel"] != model
                or reversed_answer["tracks"].keys() != set(names)):
            return None
        first_main, reversed_main = answer["mainTrack"], reversed_answer["mainTrack"]
        reversed_tracks = reversed_answer["tracks"]
        for name, row in reversed_tracks.items():
            classification, contribution, action = row["classification"], row["contribution"], row["action"]
            spill = row["spillFrom"]
            if (classification not in CLASSES or (spill is not None and (spill == name or spill not in names))
                    or (action == "disable" and (contribution != "none" or classification not in NO_OWN_VOICE))
                    or (name == reversed_main and (contribution != "meaningful" or classification not in OWN_VOICE))):
                return None
        return {"firstMain": first_main, "reversedMain": reversed_main, "sameMain": first_main == reversed_main,
                "sameActions": all(answer["tracks"][name]["action"] == reversed_tracks[name]["action"] for name in names)}
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        return None


def save_listening(case_id, digest, listening):
    legacy_path = _path(case_id, digest)
    if not _usable(listening):
        raise ValueError("직접 발화 판단을 완료한 청취 결과가 필요합니다.")
    model = listening.get("listeningModel", MODEL)
    if not allowed_listening_model(model, case_id.startswith("extra-")):
        raise ValueError("이 구간에 저장할 수 없는 Gemini 모델입니다.")
    policy = _answer_policy(listening)
    if policy is None:
        raise ValueError("청취 프롬프트와 판정 구간 RMS 기록이 일치하지 않습니다.")
    model_dir = CACHE_DIR / model
    path = (model_dir / RMS_POLICY if policy == RMS_POLICY else model_dir) / legacy_path.name
    answer = {**listening, "listeningModel": model}
    record = {"policy": policy, "model": model, "case": case_id, "pcmSha256": digest, "answer": answer}
    data = json.dumps(record, ensure_ascii=False, allow_nan=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Local editors can finish a run while shared clients read the previous result.
    tmp = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=f".{case_id}-", delete=False)
    temp_path = Path(tmp.name)
    try:
        with tmp:
            tmp.write(data)
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)
