from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import appa_review_listen_cache as cache
from appa_review_listen import MODEL, SUPPLEMENTAL_FLASH, SUPPLEMENTAL_FLASH_LITE


class ListenCacheTests(unittest.TestCase):
    def test_reuse_requires_same_audio_policy_and_an_explicit_assessment(self):
        digest = "a" * 64
        answer = {"mainTrack": "직접", "tracks": {
            "직접": {"classification": "own_voice", "contribution": "meaningful", "action": "keep", "why": "직접 대사"},
            "빈 마이크": {"classification": "no_voice", "contribution": "none", "action": "disable", "why": "룸톤"},
        }}
        with TemporaryDirectory() as directory, patch.object(cache, "CACHE_DIR", Path(directory)):
            cache.save_listening("49m", digest, answer)
            self.assertEqual(cache.load_saved_listening("49m", digest), {**answer, "listeningModel": MODEL})
            self.assertIsNone(cache.load_saved_listening("49m", "b" * 64))
            with patch.object(cache, "POLICY", "new-policy"):
                self.assertIsNone(cache.load_saved_listening("49m", digest))
            del answer["tracks"]["빈 마이크"]["contribution"]
            with self.assertRaises(ValueError):
                cache.save_listening("49m", digest, answer)
            self.assertEqual(cache.load_saved_listening("49m", digest)["tracks"]["빈 마이크"]["contribution"], "none")
            file = Path(directory) / MODEL / "49m.json"
            record = json.loads(file.read_text())
            record["case"] = "92m"
            file.write_text(json.dumps(record))
            self.assertIsNone(cache.load_saved_listening("49m", digest))
            file.write_text("{")
            self.assertIsNone(cache.load_saved_listening("49m", digest))

    def test_model_specific_records_coexist_with_legacy_answers(self):
        digest = "a" * 64
        base = {"mainTrack": None, "tracks": {
            name: {"classification": "no_voice", "contribution": "none", "action": "disable", "why": "룸톤"}
            for name in ("A", "B")
        }}
        case = "extra-01"
        lite = {**base, "listeningModel": SUPPLEMENTAL_FLASH_LITE}
        hydrogen = {**base, "listeningModel": MODEL}
        flash = {**base, "listeningModel": SUPPLEMENTAL_FLASH}
        with TemporaryDirectory() as directory, patch.object(cache, "CACHE_DIR", Path(directory)):
            legacy = Path(directory) / f"{case}.json"
            record = {"policy": cache.POLICY, "model": SUPPLEMENTAL_FLASH_LITE, "case": case,
                      "pcmSha256": digest, "answer": lite}
            legacy.write_text(json.dumps(record))
            original = legacy.read_bytes()
            self.assertIsNone(cache.load_saved_listening(case, digest))
            self.assertEqual(cache.load_saved_listening(case, digest, SUPPLEMENTAL_FLASH_LITE), lite)
            cache.save_listening(case, digest, hydrogen)
            cache.save_listening(case, digest, flash)
            self.assertEqual(legacy.read_bytes(), original)
            self.assertEqual(cache.load_saved_listening(case, digest), hydrogen)
            self.assertEqual(cache.load_saved_listening(case, digest, SUPPLEMENTAL_FLASH), flash)
            self.assertEqual(cache.load_saved_listening(case, digest, SUPPLEMENTAL_FLASH_LITE), lite)
            # Both the enclosing record and the answer must identify the requested model.
            path = Path(directory) / MODEL / f"{case}.json"
            path.write_text(json.dumps({**record, "model": MODEL}))
            self.assertIsNone(cache.load_saved_listening(case, digest))
            path.write_text(json.dumps({**record, "answer": hydrogen}))
            self.assertIsNone(cache.load_saved_listening(case, digest))
            with self.assertRaises(ValueError):
                cache.save_listening("49m", digest, lite)
            with self.assertRaises(ValueError):
                cache.load_saved_listening(case, digest, "../another-model")

            # A baseline record written before answers carried provenance still has a trusted envelope.
            legacy_base = Path(directory) / "49m.json"
            legacy_base.write_text(json.dumps({**record, "case": "49m", "model": MODEL, "answer": base}))
            self.assertEqual(cache.load_saved_listening("49m", digest), hydrogen)

    def test_prefers_matching_rms_policy_without_replacing_audio_only_records(self):
        case = "extra-05"
        digest = "a" * 64
        old = {"mainTrack": None, "listeningModel": MODEL, "tracks": {
            name: {"classification": "unclear", "contribution": "uncertain", "action": "keep", "why": "불확실"}
            for name in ("A", "B")}}
        new = {**old, "rmsInPrompt": True, "promptPolicy": cache.RMS_POLICY,
               "focusRmsDbfs": {"A": -40.04, "B": -25.21}, "mainReason": "둘 다 직접 발화가 불분명합니다."}
        with TemporaryDirectory() as directory, patch.object(cache, "CACHE_DIR", Path(directory)):
            cache.save_listening(case, digest, old)
            previous_path = Path(directory) / MODEL / f"{case}.json"
            previous = previous_path.read_bytes()
            self.assertEqual(cache.load_saved_listening(case, digest), old)
            cache.save_listening(case, digest, new)
            self.assertEqual(previous, previous_path.read_bytes())
            self.assertEqual(cache.load_saved_listening(case, digest), new)
            with self.assertRaises(ValueError):
                cache.save_listening(case, digest, {**new, "focusRmsDbfs": {"B": -25.21}})
            new_path = previous_path.parent / cache.RMS_POLICY / previous_path.name
            current = json.loads(new_path.read_text())
            for change in ({"policy": cache.POLICY}, {"pcmSha256": "b" * 64},
                           {"answer": {**new, "mainReason": ""}}, {"answer": old}):
                new_path.write_text(json.dumps({**current, **change}))
                self.assertEqual(cache.load_saved_listening(case, digest), old)

    def test_order_check_requires_exact_review_pcm_and_current_answer(self):
        review_id, digest = "a" * 24, "b" * 64
        case = {"case": "extra-05", "supplemental": True, "pcmSha256": digest,
                "focus": [14, 16], "tracks": ["A", "B", "C"]}
        answer = {"mainTrack": "A", "tracks": {
            name: {"classification": "own_voice", "contribution": "meaningful", "action": "keep",
                   "spillFrom": None, "why": "직접 대사"} for name in case["tracks"]
        }, "listeningModel": SUPPLEMENTAL_FLASH_LITE}
        reversed_answer = {**deepcopy(answer), "mainTrack": "C"}
        record = {"reviewId": review_id, "case": case["case"], "pcmSha256": digest, "focus": case["focus"],
                  "model": answer["listeningModel"], "firstOrder": case["tracks"], "reversedOrder": case["tracks"][::-1],
                  "firstAnswer": answer, "reversedAnswer": reversed_answer}
        with TemporaryDirectory() as directory, patch.object(cache, "CACHE_DIR", Path(directory)):
            path = Path(directory) / "extra-05-order-check.json"

            def load(overrides=None, *, current=answer, active_case=case):
                path.write_text(json.dumps({**record, **(overrides or {})}))
                return cache.load_order_check(review_id, active_case, digest, current)

            self.assertIsNone(cache.load_order_check(review_id, case, digest, answer))
            self.assertEqual(load(), {"firstMain": "A", "reversedMain": "C", "sameActions": True, "sameMain": False})
            self.assertIsNone(load({"reviewId": "e" * 24}))
            self.assertIsNone(load({"case": "extra-06"}))
            self.assertIsNone(load({"pcmSha256": "e" * 64}))
            self.assertIsNone(load({"focus": [14.01, 16]}))
            self.assertIsNone(load({"model": SUPPLEMENTAL_FLASH}))
            self.assertIsNone(load({"firstOrder": case["tracks"][::-1]}))
            self.assertIsNone(load({"reversedOrder": case["tracks"]}))
            self.assertIsNone(load({"reversedAnswer": {**reversed_answer, "listeningModel": SUPPLEMENTAL_FLASH}}))
            self.assertIsNone(load({"reversedAnswer": {**reversed_answer, "mainTrack": "unknown"}}))
            self.assertIsNone(load({"reversedAnswer": {**reversed_answer, "tracks": {}}}))
            self.assertIsNone(load(active_case={**case, "pcmSha256": "e" * 64}))
            self.assertIsNone(load(active_case={**case, "case": "extra-06"}))
            updated = deepcopy(answer)
            updated["tracks"]["A"]["why"] += " 새 판정"
            self.assertIsNone(load(current=updated))

            different_actions = deepcopy(reversed_answer)
            different_actions["tracks"]["A"].update(classification="no_voice", contribution="none", action="disable")
            self.assertFalse(load({"reversedAnswer": different_actions})["sameActions"])
            self.assertTrue(load({"reversedAnswer": answer})["sameMain"])
            path.write_text("{")
            self.assertIsNone(cache.load_order_check(review_id, case, digest, answer))
            path.write_text(" " * cache.ORDER_CHECK_MAX_BYTES + json.dumps(record))
            self.assertIsNone(cache.load_order_check(review_id, case, digest, answer))
