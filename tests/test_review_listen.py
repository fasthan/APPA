import base64
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
import wave

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from appa_review_listen import (
    RESPONSE_TIMEOUT, INTERACTIONS_REVISION, MODEL, RMS_POLICY, SUPPLEMENTAL_FLASH, SUPPLEMENTAL_FLASH_LITE,
    SUPPLEMENTAL_MODEL_ENV, ListenError, QuotaError, UnavailableError,
    _decision, _payload, _prepare_request, listen_to_case,
)


class ListenTests(unittest.TestCase):
    names = ["주 마이크", "보조 마이크"]
    own_voice = {"label": "A", "classification": "own_voice", "action": "keep", "why": "직접 발화", "spill_from": "none"}
    spill = {"label": "B", "classification": "spill_only", "action": "disable", "why": "누음", "spill_from": "A"}

    @staticmethod
    def packet(rows, main="A", reason="마이크 A에서 직접음이 들립니다."):
        result = {"main_track": main, "tracks": rows}
        if reason is not None:
            result["main_reason"] = reason
        answer = json.dumps(result)
        return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": answer}]}}]}

    def expected_live(self, packet, model=MODEL):
        return {**_decision(packet, self.names), "listeningModel": model, "promptPolicy": RMS_POLICY,
                "rmsInPrompt": True, "focusRmsDbfs": dict.fromkeys(self.names, -180.0)}

    def test_blind_wavs_only_include_focus_and_share_gain(self):
        case = {"clip": [10, 11], "focus": [10.2, 10.4], "tracks": ["주 마이크", "보조 마이크"]}
        tone = 0.1 * np.sin(np.arange(48000) * (2 * np.pi * 440 / 48000))
        tracks = np.array([tone, tone / 4])
        tracks[0, :9600] = 0.9
        tracks[1, 19200:] = -0.8
        payload = _payload(case, tracks, 48000)
        parts = payload["contents"][0]["parts"]
        self.assertIn("0.200-second judged interval", parts[0]["text"])
        self.assertNotIn(case["tracks"][0], json.dumps(payload, ensure_ascii=False))
        baseline = _payload(case, np.array([tone, tone / 4]), 48000)["contents"][0]["parts"]
        self.assertEqual(parts[1:], baseline[1:])
        schema = payload["generationConfig"]["responseJsonSchema"]["properties"]["tracks"]["items"]
        self.assertIn("contribution", schema["required"])
        self.assertEqual(set(schema["properties"]["contribution"]["enum"]), {"meaningful", "none", "uncertain"})
        self.assertIn("no_voice", schema["properties"]["classification"]["enum"])
        levels = []
        for part in [parts[2], parts[4]]:
            audio = base64.b64decode(part["inlineData"]["data"])
            with wave.open(io.BytesIO(audio)) as wav:
                self.assertEqual((wav.getframerate(), wav.getnframes(), wav.getnchannels()), (16000, 3200, 1))
                levels.append(np.max(np.abs(np.frombuffer(wav.readframes(3200), dtype="<i2"))))
        self.assertAlmostEqual(levels[0] / levels[1], 4, places=2)
        with self.assertRaises(ValueError):
            _payload({**case, "clip": [10, 20]}, np.array([tone, tone]), 48000)

    def test_requires_all_labels_and_preserves_known_legacy_spill_only(self):
        a, b = self.own_voice, self.spill
        accepted = _decision(self.packet([a, b]), self.names)
        self.assertEqual(accepted["mainTrack"], self.names[0])
        legacy = accepted["tracks"][self.names[1]]
        self.assertEqual(legacy["spillFrom"], self.names[0])
        self.assertEqual(legacy["action"], "disable")
        self.assertIsNone(legacy["contribution"])
        for change in [{"classification": "voice_and_spill"}, {"classification": "no_voice"},
                       {"spill_from": "B"}, {"spill_from": "unclear"}]:
            row = _decision(self.packet([a, {**b, **change}]), self.names)["tracks"][self.names[1]]
            self.assertEqual(row["action"], "keep")
            self.assertIsNone(row["contribution"])
        for invalid in [self.packet([a, a]), self.packet([a]), self.packet([a, b], main="Z"),
                        self.packet([a, {**b, "contribution": "unknown"}])]:
            with self.assertRaises(ListenError):
                _decision(invalid, self.names)

    def test_focus_rms_matches_original_samples_and_labels_in_both_presentations(self):
        names = ["화자 이름 하나", "화자 이름 둘", "화자 이름 셋"]
        case = {"clip": [12, 12.02], "focus": [12.005, 12.015], "tracks": names}
        samples = np.full((3, 960), 0.9, dtype=float)
        samples[0, 240:720] = .1
        samples[1, 240:720] = 0
        samples[2, 240:720] = -.01
        # Half-time .1 amplitude contributes half the power of a full-window .1 signal.
        samples[0, 240:480] = 0
        for serial in (False, True):
            for order in ([0, 1, 2], [2, 1, 0]):
                with self.subTest(serial=serial, order=order):
                    ordered_names = [names[i] for i in order]
                    body, levels = _prepare_request({**case, "tracks": ordered_names}, samples[order], 48000,
                                                    serial=serial)
                    self.assertEqual(levels, dict(zip(names, [-23.01, -180., -40.], strict=True)))
                    prompt = body["contents"][0]["parts"][0]["text"]
                    self.assertIn("before playback gain or resampling", prompt)
                    for label, name in zip("ABC", ordered_names):
                        self.assertIn(f"{label} = {levels[name]:.2f} dBFS", prompt)
                        self.assertNotIn(name, prompt)
                    schema = body["generationConfig"]["responseJsonSchema"]
                    self.assertIn("main_reason", schema["required"])

    def test_live_main_reason_is_required_and_labels_map_to_the_original_order(self):
        rows = [self.own_voice, self.spill]
        for missing in (None, "", "  ", 12):
            with (self.subTest(reason=missing),
                  patch("appa_review_listen.HTTPSConnection", return_value=self.mock_connection(
                      200, self.packet(rows, reason=missing))), self.assertRaises(ListenError)):
                self.listen()
        legacy = _decision(self.packet(rows, reason=None), self.names)
        self.assertNotIn("mainReason", legacy)
        packet = self.packet(rows, reason="A는 -25.00 dBFS, B는 -20.00 dBFS. A의 발음이 선명합니다.")
        result = _decision(packet, self.names, require_main_reason=True)
        self.assertEqual(result["mainReason"],
                         "A(주 마이크)는 -25.00 dBFS, B(보조 마이크)는 -20.00 dBFS. A(주 마이크)의 발음이 선명합니다.")

    def test_explicit_no_contribution_can_disable_without_a_source(self):
        a = {**self.own_voice, "contribution": "meaningful"}
        for kind, source in [("no_voice", "none"), ("spill_only", "unclear"), ("no_voice", None)]:
            with self.subTest(kind=kind, source=source):
                b = {**self.spill, "classification": kind, "spill_from": source, "contribution": "none"}
                row = _decision(self.packet([a, b]), self.names)["tracks"][self.names[1]]
                self.assertEqual((row["contribution"], row["action"]), ("none", "disable"))
                self.assertIsNone(row["spillFrom"])
        b = {"label": "B", "classification": "no_voice", "contribution": "none", "action": "disable", "why": "룸톤"}
        result = _decision(self.packet([a, b], main="unclear"), self.names)
        self.assertIsNone(result["mainTrack"])
        self.assertEqual(result["tracks"][self.names[1]]["action"], "disable")

    def test_independent_and_uncertain_reactions_always_stay(self):
        a = {**self.own_voice, "contribution": "meaningful"}
        cases = [("voice_and_spill", "meaningful", "meaningful"), ("spill_only", "meaningful", "meaningful"),
                 ("spill_only", "uncertain", "uncertain"), ("own_voice", "none", "uncertain"),
                 ("voice_and_spill", "none", "uncertain"), ("unclear", "none", "uncertain")]
        for kind, claimed, safe in cases:
            with self.subTest(kind=kind, contribution=claimed):
                b = {**self.spill, "classification": kind, "contribution": claimed, "why": "짧은 반응"}
                row = _decision(self.packet([a, b]), self.names)["tracks"][self.names[1]]
                self.assertEqual((row["contribution"], row["action"]), (safe, "keep"))

    def test_conflicting_main_and_self_reference_do_not_trigger_disable(self):
        a = {**self.own_voice, "contribution": "meaningful"}
        b = {**self.spill, "contribution": "none"}
        false_main = _decision(self.packet([a, b], main="B"), self.names)
        self.assertIsNone(false_main["mainTrack"])
        self.assertEqual(false_main["tracks"][self.names[1]]["action"], "keep")
        self_reference = _decision(self.packet([a, {**b, "spill_from": "B"}]), self.names)
        self.assertEqual(self_reference["tracks"][self.names[1]]["action"], "keep")
        self.assertIsNone(self_reference["tracks"][self.names[1]]["spillFrom"])

    def test_ambiguous_main_does_not_select_an_independent_voice(self):
        a = {**self.own_voice, "contribution": "meaningful"}
        b = {**a, "label": "B"}
        for rows in [[a, b], [b, a]]:
            result = _decision(self.packet(rows, main="unclear"), self.names)
            self.assertIsNone(result["mainTrack"])
            self.assertTrue(all(row["action"] == "keep" for row in result["tracks"].values()))

    def mock_connection(self, status, result=None):
        response = Mock(status=status)
        if status in (200, 429):
            response.read.return_value = json.dumps(result).encode()
            response.getheader.return_value = None
        else:
            response.read.side_effect = AssertionError("Provider error bodies must not be read")
        connection = Mock()
        connection.getresponse.return_value = response
        return connection

    def listen(self, *, supplemental=False):
        case = {"clip": [10, 10.05], "focus": [10.01, 10.03], "tracks": self.names, "supplemental": supplemental}
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}):
            return listen_to_case(case, np.zeros((2, 2400)), 48000)

    def test_generate_content_success_uses_only_one_request(self):
        packet = self.packet([self.own_voice, self.spill])
        primary = self.mock_connection(200, packet)
        with patch("appa_review_listen.HTTPSConnection", return_value=primary) as connection:
            self.assertEqual(self.listen(), self.expected_live(packet))
        connection.assert_called_once_with("generativelanguage.googleapis.com", timeout=60)
        primary.request.assert_called_once()
        primary.close.assert_called_once()
        self.assertEqual(primary.request.call_args.args[:2], ("POST", f"/v1beta/models/{MODEL}:generateContent"))

    def test_requesting_hydrogen_rejects_a_different_returned_model(self):
        packet = self.packet([self.own_voice, self.spill])
        for returned in (SUPPLEMENTAL_FLASH_LITE, MODEL + "-lite"):
            primary = self.mock_connection(200, {**packet, "modelVersion": returned})
            with (self.subTest(returned=returned), patch("appa_review_listen.HTTPSConnection", return_value=primary),
                  self.assertRaisesRegex(ListenError, "모델이 요청한")):
                self.listen()
        revision = MODEL + "-001"
        primary = self.mock_connection(200, {**packet, "modelVersion": revision})
        with patch("appa_review_listen.HTTPSConnection", return_value=primary):
            self.assertEqual(self.listen()["providerModelVersion"], revision)

    def test_serial_mono_slots_preserve_every_anonymous_pcm_sample(self):
        names = ["hidden one", "hidden two", "hidden three", "hidden four"]
        case = {"clip": [87, 87.125], "focus": [87.012, 87.12345], "tracks": names}
        rng = np.random.default_rng(543)
        samples = rng.uniform(-1, 1, size=(4, 6000)) * np.array([.2, .053, .014, .005])[:, None]
        before = _payload(case, samples, 48000)
        after = _payload(case, samples, 48000, serial=True)
        individual_parts = before["contents"][0]["parts"]
        prompt, joined = after["contents"][0]["parts"]
        self.assertEqual(before["generationConfig"], after["generationConfig"])

        def frames(part):
            with wave.open(io.BytesIO(base64.b64decode(part["inlineData"]["data"])), "rb") as f:
                self.assertEqual((f.getframerate(), f.getnchannels(), f.getsampwidth()), (16000, 1, 2))
                return np.frombuffer(f.readframes(f.getnframes()), dtype="<i2")

        combined = frames(joined)
        start = 0
        for i, name in enumerate(names):
            self.assertNotIn(name, prompt["text"])
            label = "ABCD"[i]
            self.assertEqual(individual_parts[1 + i * 2], {"text": f"Microphone {label}"})
            mic = frames(individual_parts[2 + i * 2])
            end = start + len(mic)
            self.assertIn(f"Microphone {label}: {start / 16000:.4f} to {end / 16000:.4f} seconds.", prompt["text"])
            np.testing.assert_array_equal(combined[start:end], mic)
            if i + 1 < len(names):
                self.assertEqual(np.count_nonzero(combined[end:end + 8000]), 0)
            start = end + 8000
        self.assertEqual(len(combined), end)
        self.assertIn("EXACT SAME judged interval from time zero", prompt["text"])
        self.assertEqual(prompt["text"].split("First decide")[1], individual_parts[0]["text"].split("First decide")[1])

    def test_serial_codec_boundary_and_pcm_roundtrip_through_provider_request(self):
        # Two slots with one 8000-sample silence. At 28768 samples per slot
        # the encoded PCM is exactly 128 KiB, and one extra sample selects FLAC.
        rng = np.random.default_rng(914)
        packet = self.packet([self.own_voice, self.spill])
        for frames, fmt, presentation in ((28768, "wav", "serial-mono-wav-v1"),
                                          (28769, "flac", "serial-mono-flac-v1")):
            with self.subTest(fmt=fmt):
                count = frames * 3
                case = {"clip": [0, count / 48000], "focus": [0, count / 48000],
                        "tracks": self.names, "supplemental": True}
                pcm = rng.uniform(-.2, .2, (2, count)) * np.array([1, .13])[:, None]
                baseline = _payload(case, pcm, 48000)
                connection = self.mock_connection(200, packet)
                with (patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}),
                      patch("appa_review_listen.HTTPSConnection", return_value=connection)):
                    answer = listen_to_case(case, pcm, 48000, model=MODEL)
                sent = json.loads(connection.request.call_args.args[2])
                self.assertEqual(answer["inputPresentation"], presentation)
                self.assertEqual(sent["generationConfig"]["responseJsonSchema"],
                                 baseline["generationConfig"]["responseJsonSchema"])
                prompt, attachment = sent["contents"][0]["parts"]
                self.assertIn("The ONE " + fmt.upper(), prompt["text"])
                self.assertTrue(all(name not in prompt["text"] for name in self.names))
                self.assertEqual(attachment["inlineData"]["mimeType"], "audio/" + fmt)

                def decode(part):
                    data = io.BytesIO(base64.b64decode(part["inlineData"]["data"]))
                    with sf.SoundFile(data) as audio:
                        self.assertEqual((audio.channels, audio.samplerate, audio.subtype), (1, 16000, "PCM_16"))
                        return audio.read(dtype="int16")

                parts = baseline["contents"][0]["parts"]
                expected = np.concatenate((decode(parts[2]), np.zeros(8000, dtype=np.int16), decode(parts[4])))
                self.assertEqual(len(expected), frames * 2 + 8000)
                np.testing.assert_array_equal(decode(attachment), expected)

    def test_hydrogen_supplemental_records_serial_presentation_on_both_transports(self):
        packet = self.packet([self.own_voice, self.spill])
        text = packet["candidates"][0]["content"]["parts"][0]["text"]
        interaction = {"model": MODEL, "status": "completed", "steps": [
            {"type": "model_output", "content": [{"type": "text", "text": text}]},
        ]}
        for first_status in (200, 503):
            primary = self.mock_connection(first_status, {**packet, "modelVersion": MODEL})
            fallback = self.mock_connection(200, interaction)
            with (self.subTest(first_status=first_status), patch.dict("os.environ", {SUPPLEMENTAL_MODEL_ENV: MODEL}),
                  patch("appa_review_listen.HTTPSConnection", side_effect=[primary, fallback]) as calls):
                decision = self.listen(supplemental=True)
            self.assertEqual(decision["inputPresentation"], "serial-mono-wav-v1")
            self.assertEqual((decision["providerModelVersion"], decision["listeningModel"]), (MODEL, MODEL))
            self.assertEqual(primary.request.call_args.args[1], f"/v1beta/models/{MODEL}:generateContent")
            body = json.loads(primary.request.call_args.args[2])
            self.assertEqual(body["generationConfig"]["thinkingConfig"], {"thinkingLevel": "LOW"})
            self.assertEqual(body["generationConfig"]["maxOutputTokens"], 2048)
            audios = body["contents"][0]["parts"]
            self.assertEqual(len(audios), 2)
            self.assertIn("0.5 seconds", audios[0]["text"])
            if first_status == 503:
                self.assertEqual(calls.call_count, 2)
                alternative = json.loads(fallback.request.call_args.args[2])
                self.assertEqual(alternative["input"][1]["data"], audios[1]["inlineData"]["data"])
                self.assertEqual(alternative["input"][0]["text"], audios[0]["text"])
                self.assertEqual(alternative["model"], MODEL)
                self.assertIs(alternative["store"], False)
            else:
                self.assertEqual(calls.call_count, 1)

    def test_final_fallback_preserves_only_a_positive_503_hint(self):
        for header, expected in [(" 30 ", 30), ("1.25", 1.25), ("0", None), ("private", None)]:
            first, last = self.mock_connection(503), self.mock_connection(503)
            first.getresponse.return_value.getheader.return_value = "5"
            last.getresponse.return_value.getheader.return_value = header
            with (self.subTest(header=header), patch("appa_review_listen.HTTPSConnection", side_effect=[first, last]) as calls,
                  self.assertRaises(UnavailableError) as caught):
                self.listen()
            self.assertEqual(calls.call_count, 2)
            self.assertEqual((caught.exception.model, caught.exception.retry_after), (MODEL, expected))
            self.assertNotIn("private", str(caught.exception))

    def test_temporary_status_uses_one_stateless_interaction_with_same_audio_and_schema(self):
        a = {**self.own_voice, "contribution": "meaningful"}
        b = {**self.spill, "contribution": "none"}
        primary_answer = self.packet([a, b])
        text = primary_answer["candidates"][0]["content"]["parts"][0]["text"]
        interaction = {"model": MODEL, "status": "completed", "steps": [
            {"type": "thought", "content": [{"type": "text", "text": "unused intermediate thought"}]},
            {"type": "model_output", "content": [{"type": "text", "text": text[:30]},
                                                 {"type": "text", "text": text[30:]}]},
        ]}
        primary = self.mock_connection(503)
        fallback = self.mock_connection(200, interaction)
        with (patch("appa_review_listen.HTTPSConnection", side_effect=[primary, fallback]) as connections,
              patch("appa_review_listen._prepare_request", wraps=_prepare_request) as encode):
            self.assertEqual(self.listen(), {**self.expected_live(primary_answer), "providerModelVersion": MODEL})
        encode.assert_called_once()
        self.assertEqual(connections.call_count, 2)
        for connection in (primary, fallback):
            connection.request.assert_called_once()
            connection.close.assert_called_once()
        _, _, primary_body, primary_headers = primary.request.call_args.args
        method, path, fallback_body, fallback_headers = fallback.request.call_args.args
        self.assertEqual((method, path), ("POST", "/v1beta/interactions"))
        self.assertEqual(fallback_headers, {**primary_headers, "Api-Revision": INTERACTIONS_REVISION})
        primary_request = json.loads(primary_body)
        fallback_request = json.loads(fallback_body)
        self.assertEqual(fallback_request["model"], MODEL)
        self.assertIs(fallback_request["store"], False)
        self.assertNotIn("test-key", primary_body.decode() + fallback_body.decode() + path)
        self.assertEqual(fallback_request["response_format"], {
            "type": "text", "mime_type": "application/json",
            "schema": primary_request["generationConfig"]["responseJsonSchema"],
        })
        for old, new in zip(primary_request["contents"][0]["parts"], fallback_request["input"], strict=True):
            if "text" in old:
                self.assertEqual(new, {"type": "text", "text": old["text"]})
            else:
                self.assertEqual(new, {"type": "audio", "mime_type": "audio/wav", "data": old["inlineData"]["data"]})

    def test_configured_flash_is_supplemental_only_and_keeps_the_same_model_on_fallback(self):
        packet = self.packet([self.own_voice, self.spill])
        text = packet["candidates"][0]["content"]["parts"][0]["text"]
        interaction = {"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": text}]}]}
        baseline = self.mock_connection(200, packet)
        unavailable = self.mock_connection(503)
        alternate = self.mock_connection(200, interaction)
        with (patch.dict("os.environ", {SUPPLEMENTAL_MODEL_ENV: SUPPLEMENTAL_FLASH}),
              patch("appa_review_listen.HTTPSConnection", side_effect=[baseline, unavailable, alternate])):
            self.assertEqual(self.listen()["listeningModel"], MODEL)
            self.assertEqual(self.listen(supplemental=True)["listeningModel"], SUPPLEMENTAL_FLASH)
        self.assertEqual(baseline.request.call_args.args[1], f"/v1beta/models/{MODEL}:generateContent")
        self.assertEqual(unavailable.request.call_args.args[1], f"/v1beta/models/{SUPPLEMENTAL_FLASH}:generateContent")
        self.assertNotIn("thinkingConfig", json.loads(baseline.request.call_args.args[2])["generationConfig"])
        self.assertEqual(json.loads(unavailable.request.call_args.args[2])["generationConfig"]["thinkingConfig"],
                         {"thinkingLevel": "LOW"})
        alternate_body = json.loads(alternate.request.call_args.args[2])
        self.assertEqual(alternate_body["model"], SUPPLEMENTAL_FLASH)
        self.assertEqual(alternate_body["generation_config"], {"thinking_level": "low"})
        baseline.sock.settimeout.assert_called_once_with(RESPONSE_TIMEOUT)
        unavailable.sock.settimeout.assert_called_once_with(RESPONSE_TIMEOUT)
        alternate.sock.settimeout.assert_called_once_with(RESPONSE_TIMEOUT)

    def test_flash_lite_uses_unary_with_default_thinking_and_extended_response_wait(self):
        packet = self.packet([self.own_voice, self.spill])
        primary = self.mock_connection(200, packet)
        with (patch.dict("os.environ", {SUPPLEMENTAL_MODEL_ENV: SUPPLEMENTAL_FLASH_LITE}),
              patch("appa_review_listen.HTTPSConnection", return_value=primary) as connect):
            self.assertEqual(self.listen(supplemental=True), self.expected_live(packet, SUPPLEMENTAL_FLASH_LITE))
        connect.assert_called_once_with("generativelanguage.googleapis.com", timeout=60)
        primary.request.assert_called_once()
        method, path, body, _ = primary.request.call_args.args
        self.assertEqual((method, path), ("POST", f"/v1beta/models/{SUPPLEMENTAL_FLASH_LITE}:generateContent"))
        self.assertNotIn("thinkingConfig", json.loads(body)["generationConfig"])
        primary.sock.settimeout.assert_called_once_with(RESPONSE_TIMEOUT)
        primary.close.assert_called_once()

    def test_transport_timeout_is_sanitized_and_terminal(self):
        for error, message in ((TimeoutError("private timeout"), "대기 시간이 초과"),
                               (ConnectionResetError("private connection"), "연결이 끊겼")):
            with self.subTest(error=type(error).__name__):
                primary = self.mock_connection(200)
                primary.getresponse.side_effect = error
                with (patch.dict("os.environ", {SUPPLEMENTAL_MODEL_ENV: SUPPLEMENTAL_FLASH}),
                      patch("appa_review_listen.HTTPSConnection", return_value=primary) as connect):
                    with self.assertRaisesRegex(ListenError, message) as caught:
                        self.listen(supplemental=True)
                self.assertNotIn("private", str(caught.exception))
                connect.assert_called_once()
                primary.close.assert_called_once()
                primary.sock.settimeout.assert_called_once_with(RESPONSE_TIMEOUT)

    def test_body_read_timeout_does_not_trigger_an_interactions_retry(self):
        primary = self.mock_connection(200)
        primary.getresponse.return_value.read.side_effect = TimeoutError("private response body timeout")
        with (patch.dict("os.environ", {SUPPLEMENTAL_MODEL_ENV: SUPPLEMENTAL_FLASH}),
              patch("appa_review_listen.HTTPSConnection", return_value=primary) as connect):
            with self.assertRaisesRegex(ListenError, "대기 시간이 초과"):
                self.listen(supplemental=True)
        connect.assert_called_once()
        primary.close.assert_called_once()

    def test_bad_config_or_attempted_flash_override_for_baseline_never_contacts_provider(self):
        with (patch.dict("os.environ", {SUPPLEMENTAL_MODEL_ENV: "gemini-unapproved"}),
              patch("appa_review_listen.HTTPSConnection") as connection):
            with self.assertRaisesRegex(ListenError, "허용 목록"):
                self.listen(supplemental=True)
            for model in (SUPPLEMENTAL_FLASH, SUPPLEMENTAL_FLASH_LITE):
                with self.assertRaisesRegex(ListenError, "허용 목록"):
                    listen_to_case({}, None, 48000, model=model)
        connection.assert_not_called()

    def test_client_errors_are_terminal_and_do_not_trigger_a_fallback(self):
        for status in (400, 401, 403, 404, 429):
            with self.subTest(status=status):
                primary = self.mock_connection(status)
                with patch("appa_review_listen.HTTPSConnection", return_value=primary) as connection:
                    with self.assertRaisesRegex(ListenError, f"HTTP {status}"):
                        self.listen()
                connection.assert_called_once()
                primary.close.assert_called_once()

    def test_fallback_failure_is_terminal(self):
        for status, body, message in [(503, None, "HTTP 503"), (200, {"status": "failed", "steps": []}, "마이크별")]:
            with self.subTest(status=status):
                primary = self.mock_connection(502)
                fallback = self.mock_connection(status, body)
                with patch("appa_review_listen.HTTPSConnection", side_effect=[primary, fallback]) as connections:
                    with self.assertRaisesRegex(ListenError, message):
                        self.listen()
                self.assertEqual(connections.call_count, 2)
                fallback.close.assert_called_once()

    def test_quota_reports_only_period_and_duration(self):
        details = [
            {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "38.5s"},
            {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
             "violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel"}]},
        ]
        primary = self.mock_connection(429, {"error": {"message": "private project detail", "details": details}})
        primary.getresponse.return_value.getheader.return_value = "45"
        with patch("appa_review_listen.HTTPSConnection", return_value=primary):
            with self.assertRaises(QuotaError) as caught:
                self.listen()
        self.assertTrue(caught.exception.daily)
        self.assertEqual(caught.exception.retry_after, 45)
        self.assertNotIn("private", str(caught.exception))
