"""Blind audio comparison of a bounded set of synchronized review microphones."""

import base64
from http.client import HTTPException, HTTPSConnection
from io import BytesIO
import json
import os
import re
import wave

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly


MODEL = "gemini-4-hydrogen"
RMS_POLICY = "focus-rms-main-v2"
SUPPLEMENTAL_FLASH = "gemini-3.8-flash"
SUPPLEMENTAL_FLASH_LITE = "gemini-3.5-flash-lite"
SUPPLEMENTAL_MODELS = (SUPPLEMENTAL_FLASH, SUPPLEMENTAL_FLASH_LITE)
SUPPLEMENTAL_MODEL_ENV = "APPA_REVIEW_SUPPLEMENTAL_MODEL"
INTERACTIONS_REVISION = "2026-05-20"
TEMPORARY_HTTP_STATUSES = {502, 503, 504}
RESPONSE_TIMEOUT = 180
SERIAL_WAV_MAX_PCM_BYTES = 128 * 1024
SERIAL_PRESENTATIONS = {"audio/wav": "serial-mono-wav-v1", "audio/flac": "serial-mono-flac-v1"}
WAV_RATE = 16000
CLASSES = ["own_voice", "voice_and_spill", "spill_only", "no_voice", "unclear"]
CONTRIBUTIONS = ["meaningful", "none", "uncertain"]
OWN_VOICE = {"own_voice", "voice_and_spill"}
NO_OWN_VOICE = {"spill_only", "no_voice"}


class ListenError(RuntimeError):
    """A sanitized provider error that can be displayed in the review."""


class UnavailableError(ListenError):
    """The selected model is busy; keep the provider's numeric retry hint."""

    def __init__(self, model, retry_after=None):
        self.model = model
        self.retry_after = retry_after
        message = f"Gemini 청취 요청이 실패했습니다 (HTTP 503, {model})."
        if retry_after is not None:
            message += f" 서버가 안내한 재시도 간격은 {retry_after:g}초입니다."
        super().__init__(message)


def _unavailable_delay(response):
    raw = response.getheader("Retry-After")
    if isinstance(raw, str) and re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,9})?", raw.strip()):
        seconds = float(raw.strip())
        if seconds > 0:
            return seconds
    return None


class QuotaError(ListenError):
    """Only expose the provider's quota period and retry delay to the caller."""

    def __init__(self, *, daily=False, retry_after=None):
        self.daily = daily
        self.retry_after = retry_after
        label = "일일 사용량 한도" if daily else "사용량 한도"
        message = f"Gemini {label}에 도달했습니다 (HTTP 429)."
        if retry_after is not None and not daily:
            message += f" 서버가 안내한 재시도 간격은 {retry_after:g}초입니다."
        super().__init__(message)


def _quota_error(response):
    try:
        error = json.loads(response.read(32768))["error"]
    except (ValueError, KeyError, TypeError):
        error = {}
    return _quota_details(error, response.getheader("Retry-After"))


def _quota_details(error, retry_after=None):
    retry_values = [retry_after]
    if not isinstance(error, dict):
        error = {}
    diagnostics = [str(error.get("message", "")).lower()]
    for detail in error.get("details") or []:
        if not isinstance(detail, dict):
            continue
        if detail.get("@type", "").endswith("RetryInfo"):
            retry_values.append(detail.get("retryDelay"))
        for violation in detail.get("violations") or []:
            if isinstance(violation, dict):
                diagnostics.extend(str(violation.get(k, "")).lower() for k in ("quotaId", "quotaMetric"))
    daily = (error.get("code") == "quota_exceeded"
             or any(re.search(r"per[\s_-]*day|\bdaily\b|\brpd\b", item) for item in diagnostics))
    delays = [float(value.removesuffix("s")) for value in retry_values
              if isinstance(value, str) and re.fullmatch(r"\d{1,6}(?:\.\d{1,9})?s?", value)]
    return QuotaError(daily=daily, retry_after=max(delays, default=None))


def live_available():
    return bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))


def allowed_listening_model(model, supplemental=False):
    return model == MODEL or (supplemental and model in SUPPLEMENTAL_MODELS)


def listening_model(case):
    supplemental = bool(case.get("supplemental"))
    model = os.environ.get(SUPPLEMENTAL_MODEL_ENV, MODEL) if supplemental else MODEL
    if not allowed_listening_model(model, supplemental):
        raise ListenError("추가 검수에 설정된 Gemini 모델이 허용 목록에 없습니다.")
    return model


def _pcm16(samples):
    return np.clip(np.rint(samples * 32768), -32768, 32767).astype("<i2")


def _inline_wav(samples):
    buffer = BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setparams((1, 2, WAV_RATE, 0, "NONE", ""))
        writer.writeframes(_pcm16(samples).tobytes())
    return _audio_part(buffer, "audio/wav")


def _audio_part(buffer, mime_type):
    return {"inlineData": {"mimeType": mime_type, "data": base64.b64encode(buffer.getvalue()).decode("ascii")}}


def _serial_parts(labels, audio, rubric):
    # Each slot starts at the same instant in the original scene. The silence
    # between replays belongs only to the presentation, never to a judged mic.
    frames = audio.shape[1]
    gap = WAV_RATE // 2
    joined = np.zeros(len(labels) * frames + (len(labels) - 1) * gap, dtype=audio.dtype)
    timings = []
    for i, (label, channel) in enumerate(zip(labels, audio, strict=True)):
        start = i * (frames + gap)
        end = start + frames
        joined[start:end] = channel
        timings.append(f"Microphone {label}: {start / WAV_RATE:.4f} to {end / WAV_RATE:.4f} seconds.")
    if joined.size * np.dtype("<i2").itemsize > SERIAL_WAV_MAX_PCM_BYTES:
        buffer = BytesIO()
        sf.write(buffer, _pcm16(joined), WAV_RATE, format="FLAC", subtype="PCM_16")
        attachment = _audio_part(buffer, "audio/flac")
        container = "FLAC audio file"
    else:
        attachment = _inline_wav(joined)
        container = "WAV"
    prefix = (
        f"Listen to Korean dialogue microphones. The ONE {container} contains individual microphone recordings "
        "played one after another, separated by 0.5 seconds of added silence. Each slot replays the EXACT "
        "SAME judged interval from time zero of that interval. Relative loudness is preserved across microphones."
    )
    prompt = f"{prefix} {' '.join(timings)} Compare the slots as synchronized alternative microphones. {rubric}"
    return [{"text": prompt}, attachment]


def focus_rms_dbfs(samples):
    """Original PCM power in the judged time range, with digital silence floored at -180 dBFS."""
    values = np.asarray(samples, dtype=np.float64)
    return float(10 * np.log10(max(1e-18, np.mean(values * values))))


def _prepare_request(case, pcm, sample_rate, *, serial=False):
    names = case["tracks"]
    clip_start, clip_end = case["clip"]
    start, end = case["focus"]
    samples = np.asarray(pcm)
    if (sample_rate != 48000 or not 2 <= len(names) <= 4 or len(set(names)) != len(names)
            or not 0 < clip_end - clip_start <= 6.000001 or not clip_start <= start < end <= clip_end):
        raise ValueError("청취할 오디오 채널이나 구간을 확인해 주세요.")
    clip_first, clip_last = (round(seconds * sample_rate) for seconds in (clip_start, clip_end))
    first, last = (round(seconds * sample_rate) - clip_first for seconds in (start, end))
    if (samples.shape != (len(names), clip_last - clip_first) or not 0 <= first < last <= clip_last - clip_first
            or not np.isfinite(samples).all() or np.max(np.abs(samples)) > 1.000001):
        raise ValueError("청취할 오디오 채널이나 구간을 확인해 주세요.")
    # Crop before the resampling filter so no context reaches the judged audio.
    focus = samples[:, first:last].astype(float, copy=False)
    levels = {name: round(focus_rms_dbfs(channel), 2) for name, channel in zip(names, focus, strict=True)}
    audio = resample_poly(focus, 1, 3, axis=1)
    gain = min(10 ** (16 / 20), 0.90 / max(float(np.max(np.abs(audio))), 1e-12))
    labels = list("ABCD"[:len(names)])
    level_list = ", ".join(f"{label} = {levels[name]:.2f} dBFS" for label, name in zip(labels, names, strict=True))
    measurements = (
        "Original microphone RMS over this exact judged interval, before playback gain or resampling "
        f"(higher/less negative means louder; -180.00 dBFS is the measurement floor): {level_list}."
    )
    rubric = (
        "First decide each mic's "
        "contribution independently of whether you can identify any spill source. Use meaningful if "
        "you hear any distinct voice or vocal reaction from that mic, even a brief laugh, gasp, "
        "interjection, whisper or simultaneous speaker. Use none only if you are confident there is "
        "no such independent voice or reaction. Use uncertain if a separate voice could be present "
        "but you cannot tell. Keep both meaningful and uncertain. Silence, room sound and a copy of "
        "someone else's speech are not independent contributions. Shared words and lower loudness "
        "alone do not establish spill. Classify each mic as own_voice, voice_and_spill, spill_only, "
        "no_voice (no independent voice and no established spill), or unclear (independent voice is "
        "uncertain). Report the spill source only if you recognize it on another mic, otherwise use "
        "unclear, or none if there is no established spill. Set action to disable for contribution "
        "none with no_voice or spill_only even if the spill source is unknown. To choose main_track, "
        "identify which mic directly carries the principal utterance. Compare the supplied RMS levels "
        "with what you hear: when multiple mics carry the same words, a higher RMS supports the source "
        "mic if its voice also sounds more direct and the others sound like spill. Overall RMS can "
        "also include room noise, a loud brief reaction, or another voice. If a quieter mic carries "
        "the principal utterance, identify the audible cue that distinguishes it from the louder mic. "
        "Return unclear if no mic clearly carries the principal independent utterance or if the "
        "listening and level evidence conflict and cannot be resolved. Never assign main or disable "
        "a mic from RMS alone, playback order, or who speaks last. In main_reason, briefly explain "
        "in Korean which audible cue and measured RMS comparison support your choice or uncertainty; "
        "refer to the compared microphone labels and their given dBFS values. Give a short Korean "
        "reason focused on the independent voice or reaction for each mic. Return every label once."
    )
    audio *= gain
    if serial:
        parts = _serial_parts(labels, audio, f"{measurements} {rubric}")
    else:
        prompt = ("Listen to synchronized Korean dialogue microphones. All WAVs contain only the same "
                  f"{(last - first) / sample_rate:.3f}-second judged interval. {measurements} {rubric}")
        parts = [{"text": prompt}]
        for label, channel in zip(labels, audio, strict=True):
            parts.extend([{"text": f"Microphone {label}"}, _inline_wav(channel)])
    row = {
        "label": {"type": "string", "enum": labels},
        "contribution": {"type": "string", "enum": CONTRIBUTIONS},
        "classification": {"type": "string", "enum": CLASSES},
        "spill_from": {"type": "string", "enum": labels + ["none", "unclear"]},
        "action": {"type": "string", "enum": ["keep", "disable"]},
        "why": {"type": "string"},
    }
    schema = {"type": "object", "required": ["main_track", "main_reason", "tracks"], "properties": {
        "main_track": {"type": "string", "enum": labels + ["unclear"]},
        "main_reason": {"type": "string"},
        "tracks": {"type": "array", "items": {"type": "object", "properties": row, "required": list(row)}},
    }}
    return {"contents": [{"role": "user", "parts": parts}], "generationConfig": {
        "responseMimeType": "application/json", "responseJsonSchema": schema, "temperature": 0.2,
    }}, levels


def _payload(case, pcm, sample_rate, *, serial=False):
    return _prepare_request(case, pcm, sample_rate, serial=serial)[0]


def _interaction_payload(payload, model=MODEL):
    parts = []
    for part in payload["contents"][0]["parts"]:
        if "text" in part:
            parts.append({"type": "text", "text": part["text"]})
        else:
            audio = part["inlineData"]
            parts.append({"type": "audio", "mime_type": audio["mimeType"], "data": audio["data"]})
    output = {
        "model": model,
        "store": False,
        "input": parts,
        "response_format": {"type": "text", "mime_type": "application/json",
                            "schema": payload["generationConfig"]["responseJsonSchema"]},
    }
    thinking = payload["generationConfig"].get("thinkingConfig", {}).get("thinkingLevel")
    if thinking:
        output["generation_config"] = {"thinking_level": thinking.lower()}
    return output


def _decision(response, names, *, interactions=False, require_main_reason=False):
    mapping = dict(zip("ABCD", names))
    try:
        if interactions:
            if response["status"] != "completed":
                raise ValueError
            content = "".join(part["text"] for step in response["steps"]
                              if isinstance(step, dict) and step.get("type") == "model_output"
                              for part in step["content"] if isinstance(part, dict) and part.get("type") == "text")
        else:
            candidate = response["candidates"][0]
            if candidate["finishReason"] != "STOP":
                raise ValueError
            content = "".join(part["text"] for part in candidate["content"]["parts"]
                              if isinstance(part, dict) and "text" in part and not part.get("thought"))
        result = json.loads(content)
        main = result["main_track"]
        reason = result.get("main_reason")
        if require_main_reason or reason is not None:
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError
        rows = result["tracks"]
        if main not in [*mapping, "unclear"] or sorted(r["label"] for r in rows) != sorted(mapping):
            raise ValueError
        tracks = {}
        main_track = None
        for row in rows:
            label, kind = row["label"], row["classification"]
            source = row.get("spill_from")
            contribution = row.get("contribution")
            if (kind not in CLASSES or source not in [*mapping, "none", "unclear", None]
                    or ("contribution" in row and contribution not in CONTRIBUTIONS)
                    or row["action"] not in ("disable", "keep") or not isinstance(row["why"], str)):
                raise ValueError
            if contribution == "none" and (kind not in NO_OWN_VOICE or label == main):
                contribution, kind = "uncertain", "unclear"
            elif contribution == "meaningful" and kind in NO_OWN_VOICE:
                kind = "unclear"
            if label == main and kind in OWN_VOICE and contribution in ("meaningful", None):
                main_track = mapping[label]

            no_contribution = contribution == "none" and kind in NO_OWN_VOICE
            legacy_spill = contribution is None and kind == "spill_only" and source in mapping
            can_disable = (row["action"] == "disable" and label != main and source != label
                           and (no_contribution or legacy_spill))
            tracks[mapping[label]] = {"classification": kind, "contribution": contribution,
                                      "action": "disable" if can_disable else "keep",
                                      "spillFrom": mapping.get(source) if source != label else None,
                                      "why": row["why"].strip()[:600]}
        decision = {"mainTrack": main_track, "tracks": tracks}
        if reason:
            # Keep the model's labels while identifying their original microphones for reviewers.
            decision["mainReason"] = re.sub(
                r"(?<![A-Za-z0-9])([A-D])(?![A-Za-z0-9])",
                lambda m: f"{m[1]}({mapping[m[1]]})" if m[1] in mapping else m[1], reason.strip()[:1000],
            )
        return decision
    except (ValueError, KeyError, TypeError, IndexError):
        raise ListenError("Gemini의 마이크별 청취 응답을 확인할 수 없습니다.") from None


def _check_model_version(reported, model):
    # Google can return the selected model name or a dated/numbered revision.
    if (not isinstance(reported, str) or not re.fullmatch(
            re.escape(model) + r"(?:-(?:preview-)?[0-9][0-9.-]*)?", reported.removeprefix("models/"))):
        raise ListenError("Gemini 응답의 모델이 요청한 청취 모델과 일치하지 않습니다.")


def _post(path, payload, key, *, revision=None, read_timeout=None):
    headers = {"Content-Type": "application/json", "x-goog-api-key": key}
    if revision:
        headers["Api-Revision"] = revision
    conn = HTTPSConnection("generativelanguage.googleapis.com", timeout=60)
    try:
        conn.request("POST", path, json.dumps(payload).encode(), headers)
        if read_timeout is not None and conn.sock is not None:
            # Extend the response wait without changing the connect/send timeout.
            conn.sock.settimeout(read_timeout)
        response = conn.getresponse()
        if response.status == 429:
            raise _quota_error(response)
        if response.status == 503:
            return 503, _unavailable_delay(response)
        if response.status != 200:
            return response.status, None
        try:
            return response.status, json.loads(response.read(256 * 1024))
        except (ValueError, UnicodeError):
            raise ListenError("Gemini 응답을 읽지 못했습니다.") from None
    except TimeoutError:
        raise ListenError("Gemini 청취 요청의 대기 시간이 초과됐습니다.") from None
    except (OSError, HTTPException):
        raise ListenError("Gemini 청취 중 네트워크 연결이 끊겼습니다.") from None
    finally:
        conn.close()


def listen_to_case(case, pcm, sample_rate, *, model=None):
    if model is None:
        model = listening_model(case)
    if not allowed_listening_model(model, bool(case.get("supplemental"))):
        raise ListenError("이 검수 구간에 설정된 Gemini 모델이 허용 목록에 없습니다.")
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not key:
        raise ListenError("로컬 서버에 Gemini API 키를 설정해 주세요.")
    serial = model == MODEL and bool(case.get("supplemental"))
    payload, levels = _prepare_request(case, pcm, sample_rate, serial=serial)
    if serial or model == SUPPLEMENTAL_FLASH:
        payload["generationConfig"]["thinkingConfig"] = {"thinkingLevel": "LOW"}
    if serial:
        payload["generationConfig"]["maxOutputTokens"] = 2048
    status, result = _post(f"/v1beta/models/{model}:generateContent", payload, key, read_timeout=RESPONSE_TIMEOUT)
    interactions = status in TEMPORARY_HTTP_STATUSES
    if interactions:
        status, result = _post("/v1beta/interactions", _interaction_payload(payload, model), key,
                               revision=INTERACTIONS_REVISION, read_timeout=RESPONSE_TIMEOUT)
    if status == 503:
        raise UnavailableError(model, result)
    if status != 200:
        raise ListenError(f"Gemini 청취 요청이 실패했습니다 (HTTP {status}).")
    decision = _decision(result, case["tracks"], interactions=interactions, require_main_reason=True)
    reported = result.get("model" if interactions else "modelVersion")
    if reported is not None:
        _check_model_version(reported, model)
        decision["providerModelVersion"] = reported
    if serial:
        attachment = payload["contents"][0]["parts"][1]["inlineData"]
        decision["inputPresentation"] = SERIAL_PRESENTATIONS[attachment["mimeType"]]
    return {**decision, "listeningModel": model, "promptPolicy": RMS_POLICY, "rmsInPrompt": True,
            "focusRmsDbfs": levels}
