import json
import math
import shutil
import sys
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import appa_review_stt as stt


class ReviewSpeechTest(unittest.TestCase):
    def test_windows_never_extend_into_a_muted_gap(self):
        self.assertEqual(
            stt._audio_windows([(4, 6), (1, 2), (2.05, 3), (2.5, 3.5), (9, 130)]),
            [(1, 2), (2.05, 3.5), (4, 6), (9, 129), (129, 130)],
        )

    def test_cues_require_audio_and_stay_inside_the_original_gate(self):
        samples = np.zeros(stt.SAMPLE_RATE, dtype=np.int16)
        samples[2400:4000] = np.tile([-30, 30], 800)
        self.assertEqual(stt._audible_intervals(np.zeros_like(samples), 500.0), ())
        audible = stt._audible_intervals(samples, 500.0)
        self.assertEqual(audible, ((500.15, 500.25),))

        entries = [
            {"offsets": {"from": 0, "to": 110}, "text": "앞 무음"},
            {"offsets": {"from": 0, "to": 450}, "text": "실제 대사"},
            {"offsets": {"from": 500, "to": 5500}, "text": "뒤 무음"},
        ]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "speech.wav"
            path.with_suffix(".wav.json").write_text(json.dumps({"transcription": entries}))
            window = stt.AudioWindow(path, 500.0, 500.3, audible)
            segments = []
            stt._emit_segments(window, segments.append)

        self.assertEqual(segments, [{"start": 500.15, "end": 500.25, "text": "실제 대사"}])

    def test_pcm_support_can_follow_a_deliberately_quiet_gate(self):
        samples = np.tile(np.array([-5, 5], dtype=np.int16), 800)
        self.assertFalse(stt._audible_intervals(samples, 30.0))
        self.assertEqual(stt._audible_intervals(samples, 30.0, -81), ((30.0, 30.1),))

    def test_resampler_receives_only_source_audio_inside_the_gate(self):
        ffmpeg = Path(shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg")
        if not ffmpeg.is_file():
            self.skipTest("FFmpeg is required to test audio decoding")

        source_rate = 48_000
        first, last = 12_005, 36_013
        samples = np.full(source_rate, 30_000, dtype="<i2")
        samples[first:last] = 0
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.wav"
            with wave.open(str(source), "wb") as audio:
                audio.setparams((1, 2, source_rate, 0, "NONE", "not compressed"))
                audio.writeframes(samples.tobytes())
            output = Path(directory) / "stt.wav"
            window = stt._write_window(ffmpeg, source, first / source_rate, last / source_rate, output, -55)
            with wave.open(str(output)) as audio:
                result = audio.readframes(audio.getnframes())

        self.assertEqual(window.start, 4_002 / stt.SAMPLE_RATE)
        self.assertEqual(window.end, 12_004 / stt.SAMPLE_RATE)
        self.assertEqual(result, bytes((12_004 - 4_002) * 2))
        self.assertFalse(window.audible)

    def test_detail_offsets_follow_vad_source_spans_and_original_pcm(self):
        def write_pcm(path, samples):
            with wave.open(str(path), "wb") as audio:
                audio.setparams((1, 2, stt.SAMPLE_RATE, 0, "NONE", "not compressed"))
                audio.writeframes(samples.tobytes())

        def token(piece, start, end):
            return {"id": 500, "text": piece, "offsets": {"from": start, "to": end}}

        original = np.zeros(11 * stt.SAMPLE_RATE, dtype="<i2")
        original[3 * stt.SAMPLE_RATE:5 * stt.SAMPLE_RATE] = 120
        original[9 * stt.SAMPLE_RATE:] = 240
        hangul_bytes = " 사진을".encode()
        entry = {
            "text": " 사진을 하나 보세요.",
            "offsets": {"from": 3000, "to": 10500},
            "tokens": [
                token(hangul_bytes[:2].decode("utf-8", "surrogateescape"), 120, 180),
                token(hangul_bytes[2:].decode("utf-8", "surrogateescape"), 180, 600),
                token(" 하나", 1980, 2250),  # Crosses speech/inserted silence.
                token(" 보세요", 2400, 2800),
                token(".", 4000, 4000),
            ],
        }
        spans = (stt.VadSpan(3, 5, 0, 2.1), stt.VadSpan(9, 11, 2.2, 4.2))
        with TemporaryDirectory() as directory:
            path = Path(directory) / "gain.wav"
            pcm = Path(directory) / "original.wav"
            write_pcm(pcm, original)
            write_pcm(path, original * 4)
            payload = json.dumps({"transcription": [entry]}, ensure_ascii=False)
            path.with_suffix(".wav.json").write_bytes(payload.encode("utf-8", "surrogateescape"))
            window = stt.AudioWindow(path, 100, 111, ((103, 105), (109, 111)), original_pcm=pcm)
            segments = []
            stt._emit_segments(window, segments.append, detailed=True, vad_spans=spans)

            without_mapping = []
            stt._emit_segments(window, without_mapping.append, detailed=True, vad_spans=())

        self.assertEqual(len(segments), 1)
        segment = segments[0]
        self.assertEqual((segment["start"], segment["end"], segment["text"]), (103, 110.5, "사진을 하나 보세요."))
        self.assertEqual(segment["details"], [
            {"start": 103.12, "end": 103.6, "text": "사진을", "textStart": 0, "textEnd": 3,
             "rmsDbfs": round(20 * math.log10(120 / 32768), 3)},
            {"start": 109.2, "end": 109.6, "text": "보세요.", "textStart": 7, "textEnd": 11,
             "rmsDbfs": round(20 * math.log10(240 / 32768), 3)},
        ])
        self.assertEqual(without_mapping[0], {key: value for key, value in segment.items() if key != "details"})

    def test_single_lexical_eojeol_can_use_its_measured_cue(self):
        cue = {"text": "― 야!", "start": 14.4, "end": 14.67, "rmsDbfs": -37.1}
        self.assertEqual(stt.isolated_word_detail(cue), {
            "text": "야!", "textStart": 2, "textEnd": 4, "start": 14.4, "end": 14.67, "rmsDbfs": -37.1,
            "timing": "single-cue",
        })
        self.assertIsNone(stt.isolated_word_detail({**cue, "text": "야! 여기"}))
        self.assertIsNone(stt.isolated_word_detail({**cue, "text": "!"}))
        self.assertIsNone(stt.isolated_word_detail({"text": "야!", "start": 14.4, "end": 14.67}))
        self.assertIsNotNone(stt.isolated_word_detail({**cue, "start": 3982.22, "end": 3983.42}))
        self.assertIsNone(stt.isolated_word_detail({**cue, "start": 3982.22, "end": 3987.71}))
