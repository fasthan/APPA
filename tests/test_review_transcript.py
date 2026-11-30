import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from appa_review_transcript import audible_transcript


class CachedTranscriptTest(unittest.TestCase):
    def test_each_cue_needs_voice_and_an_open_gate_on_its_own_track(self):
        gates = {mic: [{"start": 1.0, "end": 2.0}] for mic in ("a", "b")}
        speech = {"a": [[1.25, 1.75]], "b": []}
        original = [{"trackId": mic, "start": 0.8, "end": 2.25, "text": "대사"} for mic in gates]
        self.assertEqual(audible_transcript({"segments": original}, gates, speech, 1.6)["segments"], [
            {"trackId": "a", "start": 1.25, "end": 1.6, "text": "대사"}
        ])
        self.assertEqual(original[0]["start"], 0.8)
        self.assertEqual(original[0]["end"], 2.25)

    def test_legacy_reviews_without_a_voice_map_use_only_unambiguous_gate_bounds(self):
        gates = {"a": [{"start": 1, "end": 2}, {"start": 3, "end": 4}]}
        cues = [{"trackId": "a", "start": start, "end": end, "text": "대사"}
                for start, end in [(0.75, 1.25), (2, 3), (1, 4)]]
        result = audible_transcript({"segments": cues}, gates, {}, 4)
        self.assertEqual(result["segments"], [{**cues[0], "start": 1}])
