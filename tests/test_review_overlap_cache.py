import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import appa_review as review


class TranscriptOverlapCacheTest(unittest.TestCase):
    def test_shared_and_local_group_indices_track_the_current_transcript_order(self):
        with tempfile.TemporaryDirectory() as root, patch.object(review, "CACHE", Path(root)):
            review_id = "a" * 24
            directory = Path(root) / review_id
            directory.mkdir()
            tracks = [{"id": key, "name": key} for key in ("main", "bleed")]
            session = {
                "id": review_id, "status": "ready", "sourceId": "source",
                "revision": "test", "start": 0, "end": 6, "duration": 6, "tracks": tracks,
            }
            review.save_json(directory / "session.json", session)
            for track in tracks:
                (directory / f"track{track['id']}.mp3").write_bytes(b"test proxy")
            segments = [
                {"trackId": track["id"], "start": index, "end": 4, "text": "동일한 내용입니다"}
                for index, track in enumerate(tracks)
            ]
            packet = {"status": "ready", "inputPolicy": review.TRANSCRIPT_INPUT_POLICY, "segments": segments}
            path = directory / "transcript.json"
            review.save_json(path, packet)
            groups = [{
                "primary": 0, "rmsDbfs": -20,
                "related": [{"index": 1, "kind": "candidate", "rmsDbfs": -25}],
                "links": [{"first": 0, "second": 1}],
            }]
            key = review.transcript_group_key(segments, session)
            previous_cache = directory / f"transcript-groups-v1-{key}.json"
            review.save_json(previous_cache, {"status": "ready", "groups": []})
            pending = []
            with patch("appa_review_overlap.compute_transcript_groups", return_value=groups) as compute:
                with patch.object(review.OVERLAP_POOL, "submit", side_effect=pending.append):
                    for _ in range(2):
                        self.assertEqual(review.transcripts(review_id)["overlapStatus"], "running")
                    self.assertEqual(len(pending), 1)
                    self.assertNotIn("groups", review.load_shared_review(review_id)["transcripts"])
                    compute.assert_not_called()
                    pending.pop()()
                    self.assertEqual(review.transcripts(review_id)["groups"], groups)
                    self.assertEqual(review.load_shared_review(review_id)["transcripts"]["groups"], groups)
                    compute.assert_called_once()
                    self.assertEqual(review.read_json(path), packet)

                    changed = {**packet, "segments": segments[::-1]}
                    review.save_json(path, changed)
                    self.assertNotIn("groups", review.load_shared_review(review_id)["transcripts"])
                    self.assertEqual(review.transcripts(review_id)["overlapStatus"], "running")
                    self.assertEqual(len(pending), 1)
                    compute.return_value = [{
                        "primary": 1, "rmsDbfs": -20,
                        "related": [{"index": 0, "kind": "candidate", "rmsDbfs": -25}],
                        "links": [{"first": 1, "second": 0}],
                    }]
                    pending.pop()()
                    shared = review.load_shared_review(review_id)["transcripts"]
                    self.assertEqual(shared["segments"], changed["segments"])
                    self.assertEqual(shared["groups"][0]["primary"], 1)
