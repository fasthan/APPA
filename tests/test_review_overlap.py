import sys
import unittest
from pathlib import Path
from unittest.mock import call, patch

import numpy as np


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import appa_review_overlap as overlap


def cue(track, text, start=1.0, end=3.0):
    return {"trackId": track, "start": start, "end": end, "text": text}


class ReviewOverlapTest(unittest.TestCase):
    def test_every_direct_candidate_remains_and_connected_cues_share_one_group(self):
        tracks = [{"id": track} for track in ("a", "b", "c", "d")]
        cues = [
            cue("b", "abcdefghijuvwxyz0123"),
            cue("c", "uvwxyz0123"),
            cue("a", "abcdefghij"),
            cue("d", "별도로 말한 관련 없는 구절입니다"),
        ]
        rms = np.repeat(np.array([-25.0, -26.0, -24.0, -6.0])[:, None], 50, axis=1)
        with patch.object(overlap, "_read_pcm") as read:
            groups = overlap.compute_transcript_groups(cues, tracks, {}, rms)
        read.assert_not_called()
        self.assertEqual(len(groups), 1)
        group = groups[0]
        self.assertEqual(group["primary"], 1)
        self.assertEqual(group["rmsDbfs"], -24.0)
        self.assertEqual(group["rmsSource"], "cached-rms")
        self.assertEqual(
            [(link["first"], link["second"]) for link in group["links"]],
            [(0, 1), (0, 2)],
        )
        self.assertEqual(
            [(item["index"], item["kind"], item["rmsDbfs"]) for item in group["related"]],
            [(2, "candidate", -25.0), (0, "candidate", -26.0)],
        )
        self.assertEqual(group["links"][0]["evidence"]["matchedChars"], 10)

    def test_cached_rms_weights_a_union_in_linear_power(self):
        intervals = overlap._merge_intervals([(0.05, 0.25), (0.15, 0.45)])
        self.assertEqual(intervals, [(0.05, 0.45)])
        self.assertAlmostEqual(overlap._cached_power(np.array([0.01, 0.09, 0.25, 0.81]), intervals), 0.29)

    def test_pcm_fallback_reads_only_merged_direct_intervals(self):
        tracks = [{"id": "a"}, {"id": "b"}]
        cues = [
            cue("a", "abcdefghijklmnop", 0.5, 3.5),
            cue("b", "abcdefghijklmnop", 1.0, 2.0),
            cue("b", "abcdefghijklmnop", 1.5, 2.5),
        ]

        def read(_ffmpeg, track, start, end):
            level = 0.02 if track == "a" else 0.1
            return np.full(round((end - start) * overlap.ACTIVITY_SAMPLE_RATE), level)

        with patch.object(overlap.shutil, "which", return_value=sys.executable), patch.object(
            overlap, "_read_pcm", side_effect=read
        ) as reader:
            groups = overlap.compute_transcript_groups(cues, tracks, {"a": "a", "b": "b"})
        self.assertCountEqual(reader.call_args_list, [
            call(sys.executable, "a", 1.0, 2.5),
            call(sys.executable, "b", 1.0, 2.0),
            call(sys.executable, "b", 1.5, 2.5),
        ])
        group = groups[0]
        self.assertEqual(group["primary"], 1)
        self.assertEqual(group["rmsDbfs"], -20.0)
        self.assertEqual(group["rmsSource"], "decoded-pcm")
        self.assertIn((0, 2), [(link["first"], link["second"]) for link in group["links"]])
        self.assertNotIn((1, 2), [(link["first"], link["second"]) for link in group["links"]])

    def test_unmeasured_candidates_and_exact_ties_keep_stable_indices(self):
        tracks = [{"id": "a"}, {"id": "b"}]
        cues = [cue("b", "오늘 준비한 사진을 보시겠습니다"), cue("a", "오늘 준비한 사진을 보시겠습니다")]
        for rms, expected in ((None, None), (np.full((2, 50), -120.0), -120.0)):
            with self.subTest(measured=rms is not None):
                groups = overlap.compute_transcript_groups(cues, tracks, {}, rms)
                self.assertEqual(groups[0]["primary"], 0)
                self.assertEqual(groups[0]["rmsDbfs"], expected)
                self.assertEqual(groups[0]["related"][0]["index"], 1)

    def test_equal_displayed_dbfs_does_not_replace_exact_power_ranking(self):
        tracks = [{"id": "a"}, {"id": "b"}]
        cues = [cue("a", "오늘 준비한 사진을 보시겠습니다"), cue("b", "오늘 준비한 사진을 보시겠습니다")]
        rms = np.repeat(np.array([-30.0004, -30.0003])[:, None], 50, axis=1)
        group = overlap.compute_transcript_groups(cues, tracks, {}, rms)[0]
        self.assertEqual(group["primary"], 1)
        self.assertEqual(group["rmsDbfs"], -30.0)
        self.assertEqual(group["related"][0]["rmsDbfs"], -30.0)
