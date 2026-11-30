import math
import os
import sys
import tempfile
import unittest
import wave
from array import array
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import appa_review as review


@contextmanager
def isolated_review(quiet_level=600):
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        root = Path(tmp)
        source_dir = root / "sources" / "show"
        source_dir.mkdir(parents=True)
        samples = array("h")
        for i in range(8 * 8000):
            second = i // 8000
            level = 8000 if 1 <= second < 3 else quiet_level if 5 <= second < 7 else 0
            samples.append(round(level * math.sin(2 * math.pi * 220 * i / 8000)))
        with wave.open(str(source_dir / "mic.wav"), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", ""))
            audio.writeframes(samples.tobytes())

        stack.enter_context(patch.dict(os.environ, APPA_REVIEW_SOURCES_DIR=str(source_dir.parent)))
        stack.enter_context(patch.object(review, "CACHE", root / "cache"))
        for pool in (review.ANALYSIS_POOL, review.SPEECH_POOL):
            stack.enter_context(patch.object(pool, "submit", side_effect=lambda work: work()))
        whisper = stack.enter_context(patch("appa_review_stt.transcribe_track"))
        yield review.list_sources()["sources"][0]["id"], whisper


class ReviewWorkflowTest(unittest.TestCase):
    def test_tuning_reuses_rms_and_transcribes_only_the_selected_intervals(self):
        with isolated_review() as (source_id, whisper):
            base = review.start_analysis(source_id, 0, 8)["id"]
            session = review.session_info(base)
            defaults = session["gateSettings"]
            self.assertEqual(session["gateBaselineVersion"], 2)
            self.assertEqual((defaults["rmsGateMode"], defaults["activityThreshold"],
                              defaults["dominanceMargin"], defaults["rmsGateDbfs"]), ("post", 0.2, 0.05, -48))
            original = session["tracks"][0]
            self.assertEqual(review.transcripts(base)["status"], "idle")
            rms = review.session_dir(base) / "rms.npz"
            original_mtime = rms.stat().st_mtime_ns

            variant = review.apply_gate(base, {"rmsGateDbfs": -25})["id"]
            track = review.session_info(variant)["tracks"][0]
            self.assertNotEqual(track["enabledIntervals"], original["enabledIntervals"])
            self.assertEqual(track["audioUrl"], original["audioUrl"])
            self.assertEqual(rms.stat().st_mtime_ns, original_mtime)
            self.assertEqual(review.apply_gate(variant, {"rmsGateDbfs": -25})["id"], variant)
            self.assertEqual(review.transcripts(variant)["status"], "idle")
            whisper.assert_not_called()

            review.start_transcription(variant)
            whisper.assert_called_once()
            path, intervals, *_ = whisper.call_args.args
            self.assertEqual(path, review.media_path(base, original["id"]))
            cutoff = review.session_info(variant)["analysisEnd"]
            expected = [(r["start"], min(r["end"], cutoff)) for r in track["enabledIntervals"] if r["start"] < cutoff]
            self.assertEqual(intervals, expected)
            self.assertEqual(review.transcripts(variant)["status"], "ready")
            self.assertEqual(review.transcripts(variant)["inputPolicy"], review.TRANSCRIPT_INPUT_POLICY)
            self.assertEqual(review.transcripts(base)["status"], "idle")
            self.assertEqual(review.apply_gate(variant, review.gate_settings({}))["id"], base)

    def test_old_links_keep_their_settings_while_new_requests_reuse_rms(self):
        with isolated_review(quiet_level=100) as (source_id, whisper):
            base_id = review.start_analysis(source_id, 0, 8)["id"]
            folder = review.session_dir(base_id)
            manifest = folder / "session.json"
            transcript = folder / "transcript.json"
            base = review.read_json(manifest)
            old = review.review_gate(folder, base, review.LEGACY_GATE_SETTINGS)
            base.update(old)
            base.pop("gateSettings")
            base.pop("gateBaselineVersion")
            review.save_json(manifest, base)
            track_id = base["tracks"][0]["id"]
            cached_transcript = {"status": "ready", "completed": [track_id], "progress": 1,
                                 "segments": [{"trackId": track_id, "start": 1, "end": 2, "text": "기존 대사"}]}
            legacy_view = {**cached_transcript, "upgradeAvailable": True}
            review.save_json(transcript, cached_transcript)
            old_manifest = manifest.read_bytes()
            rms = folder / "rms.npz"
            rms_mtime = rms.stat().st_mtime_ns

            current = review.start_analysis(source_id, 0, 8)["id"]
            self.assertNotEqual(current, base_id)
            current_session = review.session_info(current)
            self.assertEqual(current_session["baseId"], base_id)
            self.assertEqual(current_session["gateSettings"], review.gate_settings())
            self.assertNotEqual(current_session["tracks"][0]["enabledIntervals"], base["tracks"][0]["enabledIntervals"])
            self.assertEqual(current_session["tracks"][0]["audioUrl"], base["tracks"][0]["audioUrl"])
            self.assertEqual(review.apply_gate(base_id, review.gate_settings())["id"], current)
            self.assertEqual(review.start_analysis(source_id, 0, 8)["id"], current)
            self.assertEqual(rms.stat().st_mtime_ns, rms_mtime)

            self.assertEqual(review.session_info(base_id)["gateSettings"], review.LEGACY_GATE_SETTINGS)
            partial = review.apply_gate(base_id, {"rmsGateMode": "pre"})["id"]
            self.assertEqual(review.session_info(partial)["gateSettings"],
                             {**review.LEGACY_GATE_SETTINGS, "rmsGateMode": "pre"})
            self.assertEqual(manifest.read_bytes(), old_manifest)
            self.assertEqual(review.transcripts(base_id), legacy_view)
            self.assertEqual(review.transcripts(current)["status"], "idle")

            (review.session_dir(current) / "session.json").unlink()
            review.media_path(base_id, track_id).unlink()
            pending = []
            with patch.object(review.ANALYSIS_POOL, "submit", side_effect=pending.append):
                self.assertEqual(review.start_analysis(source_id, 0, 8)["id"], current)
                self.assertEqual(review.session_info(current)["status"], "analyzing")
            self.assertEqual(len(pending), 1)
            pending[0]()
            self.assertEqual(review.session_info(current), current_session)
            repaired = review.session_info(base_id)
            self.assertEqual(repaired["gateSettings"], review.LEGACY_GATE_SETTINGS)
            self.assertEqual(repaired["tracks"], base["tracks"])
            self.assertEqual(review.transcripts(base_id), legacy_view)
            whisper.assert_not_called()

    def test_legacy_ready_upgrade_preserves_the_committed_view_until_success(self):
        with isolated_review() as (source_id, whisper):
            session_id = review.start_analysis(source_id, 0, 8)["id"]
            directory = review.session_dir(session_id)
            path = directory / "transcript.json"
            checkpoint = directory / review.TRANSCRIPT_UPGRADE_FILENAME
            session = review.session_info(session_id)
            track = session["tracks"][0]
            first = track["enabledIntervals"][0]
            cue = {"trackId": track["id"], "start": first["start"], "end": first["end"], "text": "기존 대사"}
            legacy = {"status": "ready", "completed": [track["id"]], "progress": 1, "segments": [cue]}
            review.save_json(path, legacy)
            original = path.read_bytes()
            self.assertTrue(review.transcripts(session_id)["upgradeAvailable"])
            whisper.assert_not_called()

            pending = []
            with patch.object(review.SPEECH_POOL, "submit", side_effect=pending.append):
                self.assertEqual(review.start_transcription(session_id), {"status": "running"})
                self.assertEqual(review.start_transcription(session_id), {"status": "running"})
                result = review.transcripts(session_id)
            self.assertEqual(len(pending), 1)
            self.assertEqual(result["status"], "running")
            self.assertTrue(result["showingPrevious"])
            self.assertEqual(result["segments"], [cue])
            self.assertNotIn("inputPolicy", result)
            self.assertEqual(review.read_json(checkpoint)["inputPolicy"], review.TRANSCRIPT_INPUT_POLICY)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(review.load_shared_review(session_id)["transcripts"]["segments"], [cue])

            whisper.side_effect = RuntimeError("test interruption")
            with self.assertLogs(level="ERROR"):
                pending[0]()
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(review.transcripts(session_id), {
                **legacy, "upgradeAvailable": True, "upgradeError": "test interruption",
            })
            whisper.assert_called_once()

            def recognize(_, ranges, add, progress, **kwargs):
                begin, end = ranges[0]
                add({"start": begin, "end": end, "text": "새 대사", "rmsDbfs": -22,
                     "details": [{"start": begin, "end": begin + 0.2, "text": "새", "rmsDbfs": -18},
                                 {"start": end - 0.1, "end": end + 0.2, "text": "게이트 밖", "rmsDbfs": -15}]})
                add({"start": 0, "end": 8, "text": "게이트 바깥 입력"})

            whisper.side_effect = recognize
            self.assertEqual(review.start_transcription(session_id), {"status": "ready"})
            self.assertFalse(checkpoint.exists())
            new = review.read_json(path)
            expected = {**cue, "text": "새 대사"}
            detail = {"start": cue["start"], "end": cue["start"] + 0.2, "text": "새", "rmsDbfs": -18}
            self.assertEqual(new["segments"], [{**expected, "rmsDbfs": -22, "details": [detail]}])
            self.assertEqual(new["inputPolicy"], review.TRANSCRIPT_INPUT_POLICY)
            self.assertEqual(new["detailPolicy"], review.TRANSCRIPT_DETAIL_POLICY)
            review.save_json(directory / "speech-activity-v1.json", {
                "version": 1, "baseId": session_id, "revision": session.get("revision"), "tracks": {track["id"]: []},
            })
            self.assertEqual(review.transcripts(session_id), new)
            shared = review.load_shared_review(session_id)["transcripts"]
            self.assertEqual(shared["segments"], [{**expected, "rmsDbfs": -22}])
            self.assertEqual(shared["search"]["detail"], "ready")
            self.assertEqual(shared["inputPolicy"], review.TRANSCRIPT_INPUT_POLICY)
            self.assertEqual(review.start_transcription(session_id), {"status": "ready"})
            self.assertEqual(whisper.call_count, 2)

    def test_resuming_an_old_partial_does_not_label_its_completed_tracks_strict(self):
        with isolated_review() as (source_id, whisper):
            session_id = review.start_analysis(source_id, 0, 8)["id"]
            track_id = review.session_info(session_id)["tracks"][0]["id"]
            path = review.session_dir(session_id) / "transcript.json"
            review.save_json(path, {
                "status": "running", "completed": [track_id], "progress": 1,
                "segments": [{"trackId": track_id, "start": 1, "end": 2, "text": "중단된 대사"}],
            })
            result = review.transcripts(session_id)
            whisper.assert_called_once()
            self.assertEqual(result["status"], "ready")
            self.assertEqual(result["inputPolicy"], review.TRANSCRIPT_INPUT_POLICY)
            self.assertEqual(result["segments"], [])

    def test_interrupted_strict_upgrade_reuses_its_own_completed_tracks(self):
        with isolated_review() as (source_id, whisper):
            session_id = review.start_analysis(source_id, 0, 8)["id"]
            directory = review.session_dir(session_id)
            track = review.session_info(session_id)["tracks"][0]
            gate = track["enabledIntervals"][0]
            cue = {"trackId": track["id"], "start": gate["start"], "end": gate["end"], "text": "새 대사"}
            review.save_json(directory / "transcript.json", {
                "status": "ready", "completed": [track["id"]], "progress": 1,
                "segments": [{**cue, "text": "기존 대사"}],
            })
            stage = directory / review.TRANSCRIPT_UPGRADE_FILENAME
            review.save_json(stage, {
                "status": "running", "inputPolicy": review.TRANSCRIPT_INPUT_POLICY,
                "detailPolicy": review.TRANSCRIPT_DETAIL_POLICY,
                "completed": [track["id"]], "progress": 1, "segments": [cue],
            })
            self.assertEqual(review.transcripts(session_id), {
                "status": "ready", "inputPolicy": review.TRANSCRIPT_INPUT_POLICY, "completed": [track["id"]],
                "detailPolicy": review.TRANSCRIPT_DETAIL_POLICY,
                "activeTrack": None, "progress": 1, "segments": [cue],
            })
            self.assertFalse(stage.exists())
            whisper.assert_not_called()
