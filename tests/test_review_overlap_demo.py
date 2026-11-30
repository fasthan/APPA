import hashlib
import json
import sys
import threading
import time
import unittest
from contextlib import closing, contextmanager
from dataclasses import replace
from functools import partial
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import appa_review_overlap_demo as demo
from appa_review_listen import MODEL, RMS_POLICY, SUPPLEMENTAL_FLASH, SUPPLEMENTAL_MODEL_ENV
import serve_web


@contextmanager
def request_server(handler):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()

        def request(method, path, body=None, headers=None):
            with closing(HTTPConnection(*server.server_address, timeout=5)) as connection:
                data = json.dumps(body) if body is not None else None
                connection.request(method, path, data, {"Content-Type": "application/json", **(headers or {})})
                response = connection.getresponse()
                packet = response.read()
                return response.status, json.loads(packet) if response.headers.get_content_type() == "application/json" else None

        try:
            yield request
        finally:
            server.shutdown()
            worker.join()


def case_fixture():
    duration = 6
    frames = duration * demo.SAMPLE_RATE
    source = np.random.default_rng(10).normal(0, .04, frames)
    delay = 198
    delayed = np.r_[np.zeros(delay), source[:-delay]]
    clip = np.vstack((source, delayed * .24))
    tracks = {name: {"id": name.lower(), "name": name, "enabledIntervals": [{"start": 0, "end": duration}]}
              for name in ("Main", "Spill")}
    case = {"case": "49m", "clip": [0, duration], "focus": [2, 3.5], "tracks": list(tracks), "geminiMainTrack": "Main",
            "comparisons": [{"track": "Main", "gemini": {"label": "A", "classification": "own_voice", "action": "keep",
                                                         "why": "direct", "spill_from": "none"}, "originalWavHeldOutFit": None},
                            {"track": "Spill", "gemini": {"label": "B", "classification": "spill_only", "action": "disable",
                                                          "why": "leakage", "spill_from": "A"},
                             "originalWavHeldOutFit": {"explainedBandPowerPercent": 95}}]}
    pilot = demo.Pilot({"tracks": list(tracks.values())}, None, (case,))
    return pilot, case, tracks, clip


class OverlapDemoTest(unittest.TestCase):
    def settled(self, request, url):
        for _ in range(100):
            status, packet = request("GET", url)
            self.assertEqual(status, 200)
            if packet["status"] != "running":
                return packet
            time.sleep(.02)
        self.fail("Audition did not settle")

    def test_approved_supplement_manifest_checks_identity_participants_and_geometry(self):
        session = {"id": demo.PILOT_ID, "duration": 60, "tracks": [{"name": "Main"}, {"name": "Spill"}]}
        digest = "a" * 64
        case = {"case": "extra-01", "title": "추가 검수", "clip": [1, 7], "focus": [2, 3],
                "tracks": ["Main", "Spill"], "pcmSha256": digest, "groupId": "overlap-17", "excerpt": "대사",
                "comparisons": [{"fabricated": True}]}
        with TemporaryDirectory() as directory:
            filename = Path(directory) / "manifest.json"

            def inspect(entries, approved=digest):
                filename.write_text(json.dumps({"reviewId": session["id"], "originalSessionSha256": approved,
                                                "cases": entries}))
                return demo._approved_supplements(demo._identity(filename), session, digest)

            cases, status = inspect([case])
            self.assertEqual(status, "ready")
            self.assertEqual(cases[0]["groupId"], "overlap-17")
            self.assertNotIn("comparisons", cases[0])
            self.assertEqual(inspect([case], "b" * 64), ((), "error"))
            self.assertEqual(inspect([{**case, "tracks": ["Main", "third"]}]), ((), "error"))
            self.assertEqual(inspect([{**case, "clip": [1, 8]}]), ((), "error"))
            self.assertEqual(inspect([{**case, "focus": [2.00001, 3]}]), ((), "error"))
            self.assertEqual(inspect([case, case]), ((), "error"))
            key = demo._listening_cache_digest(cases[0], digest)
            self.assertNotEqual(key, demo._listening_cache_digest({**cases[0], "focus": [2, 3.1]}, digest))
            self.assertNotEqual(key, demo._listening_cache_digest({**cases[0], "tracks": ["Spill", "Main"]}, digest))

    def test_supplemental_missing_only_resumes_saved_work_after_quota(self):
        pilot, baseline, _, clip = case_fixture()
        digest = demo._clip_digest(clip)
        new_cases = tuple({"case": name, "title": name, "clip": baseline["clip"], "focus": baseline["focus"],
                           "tracks": baseline["tracks"], "pcmSha256": digest, "supplemental": True}
                          for name in demo.SUPPLEMENTAL_IDS[:4])
        pilot = replace(pilot, cases=(baseline, *new_cases), supplemental_status="ready")
        contribution = demo._historical(baseline)
        for name, row in contribution["tracks"].items():
            row["contribution"] = "meaningful" if name == "Main" else "none"
        contribution.update(listeningModel=MODEL, rmsInPrompt=True, promptPolicy=RMS_POLICY,
                            mainReason="Main 마이크에 직접 발화가 들립니다.", focusRmsDbfs={"Main": -28.01, "Spill": -40.29})
        one, stale = new_cases[:2]
        saved = {(one["case"], demo._listening_cache_digest(one, digest)): contribution,
                 (stale["case"], demo._listening_cache_digest(stale, digest)):
                     {**contribution, "listeningModel": SUPPLEMENTAL_FLASH}}
        calls = []

        def listen(case, _, *, model):
            self.assertEqual(model, MODEL)
            calls.append(case["case"])
            if case["case"] == "extra-03" and calls.count("extra-03") == 1:
                raise demo.ListeningQuotaFailure("Gemini HTTP 429", 45, False)
            return contribution

        self.enterContext(patch.object(demo, "audit_pilot", side_effect=lambda key: pilot if key == demo.PILOT_ID else None))
        self.enterContext(patch.dict("os.environ", {SUPPLEMENTAL_MODEL_ENV: SUPPLEMENTAL_FLASH}))
        self.enterContext(patch.object(demo, "local_audition", demo.Audition()))
        self.enterContext(patch.object(demo, "shared_audition", demo.Audition()))
        self.enterContext(patch.object(demo, "live_available", return_value=True))
        self.enterContext(patch.object(demo, "_fetch_clip", return_value=clip))
        self.enterContext(patch.object(demo, "_live", side_effect=listen))
        def load(name, key, model):
            self.assertEqual(model, MODEL)
            return saved.get((name, key))

        self.enterContext(patch.object(demo, "load_saved_listening", side_effect=load))
        self.enterContext(patch.object(demo, "save_listening", side_effect=lambda name, key, answer: saved.update({(name, key): answer})))
        route = "/api/review/overlap-demo"
        url = f"{route}?id={demo.PILOT_ID}"
        batch = {"id": demo.PILOT_ID, "listen": "live", "missingOnly": True}
        with request_server(serve_web.RangeRequestHandler) as request:
            self.assertEqual(request("POST", route, {**batch, "caseId": "extra-02"})[0], 400)
            self.assertEqual(request("POST", route, {**batch, "caseId": "extra-07", "missingOnly": False})[0], 400)
            self.assertEqual(request("POST", route, batch)[0], 200)
            first = self.settled(request, url)
            self.assertEqual(calls, ["extra-02", "extra-03"])
            self.assertEqual(first["quota"], {"retryAfter": 45, "daily": False})
            self.assertEqual([row["listeningSource"] for row in first["cases"]],
                             ["historical", "saved_contribution", "live", "error", "missing"])
            self.assertEqual([row.get("listeningModel") for row in first["cases"]],
                             [MODEL, MODEL, MODEL, MODEL, None])
            self.assertEqual(first["cases"][-1]["missingReason"], "quota")
            self.assertEqual(first["cases"][-1]["patches"], [])
            self.assertEqual((first["completedCount"], first["settledCount"], first["missingCount"]), (3, 5, 1))
            self.assertEqual(request("POST", route, batch)[0], 200)
            second = self.settled(request, url)
            self.assertEqual(calls, ["extra-02", "extra-03", "extra-03", "extra-04"])
            self.assertEqual(second["status"], "ready")
            self.assertEqual((second["completedCount"], second["liveCount"], second["savedCount"]), (5, 2, 2))
            self.assertNotIn("quota", second)
            self.assertEqual(second["provenance"]["decisionPolicy"], "gemini_only")

        handler = partial(serve_web.SharedReviewRequestHandler, shared={"id": demo.PILOT_ID})
        with patch.dict("os.environ", {SUPPLEMENTAL_MODEL_ENV: MODEL}), request_server(handler) as request:
            self.assertEqual(request("POST", route, batch)[0], 403)
            self.assertEqual(request("POST", route, {"id": demo.PILOT_ID})[0], 200)
            all_saved = self.settled(request, url)
            self.assertEqual((all_saved["completedCount"], all_saved["liveCount"], all_saved["savedCount"]), (5, 0, 4))
            self.assertEqual([row["listeningModel"] for row in all_saved["cases"]],
                             [MODEL] * 5)
            self.assertEqual(all_saved["provenance"]["model"], MODEL)
            self.assertEqual(all_saved["provenance"]["requestedModel"], MODEL)
            for original, replay in zip(second["cases"], all_saved["cases"], strict=True):
                self.assertEqual(original["tracks"], replay["tracks"])
                self.assertEqual(original["patches"], replay["patches"])
                self.assertEqual([ed["trackId"] for ed in replay["patches"]], ["spill"])
            saved.pop((one["case"], demo._listening_cache_digest(one, digest)))
            self.assertEqual(request("POST", route, {"id": demo.PILOT_ID})[0], 200)
            missing = self.settled(request, url)
            self.assertEqual(missing["status"], "ready")
            self.assertEqual(missing["missingCount"], 1)
            self.assertEqual(missing["cases"][1]["listeningSource"], "missing")
            self.assertEqual(missing["cases"][1]["patches"], [])
        self.assertEqual(calls, ["extra-02", "extra-03", "extra-03", "extra-04"])

    def test_unavailable_stops_outbound_preserves_cached_results_and_retries_only_deferred(self):
        import appa_review_listen as provider
        import appa_review_listen_cache as cache

        pilot, baseline, _, clip = case_fixture()
        digest = demo._clip_digest(clip)
        extra = tuple({"case": name, "title": name, "clip": baseline["clip"], "focus": baseline["focus"],
                       "tracks": baseline["tracks"], "pcmSha256": digest, "supplemental": True}
                      for name in demo.SUPPLEMENTAL_IDS[:3])
        pilot = replace(pilot, cases=(baseline, *extra), supplemental_status="ready")
        answer = {**demo._historical(baseline), "listeningModel": MODEL, "rmsInPrompt": True,
                  "promptPolicy": RMS_POLICY, "mainReason": "Main 마이크의 직접 발화",
                  "focusRmsDbfs": {"Main": -28.01, "Spill": -40.29}}
        for name, row in answer["tracks"].items():
            row["contribution"] = "meaningful" if name == "Main" else "none"
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(cache, "CACHE_DIR", Path(directory)))
        cache.save_listening(extra[2]["case"], demo._listening_cache_digest(extra[2], digest), answer)
        self.enterContext(patch.object(demo, "_fetch_clip", return_value=clip))
        self.enterContext(patch.object(demo, "audit_pilot", return_value=pilot))
        self.enterContext(patch.object(demo, "live_available", return_value=True))
        self.enterContext(patch.object(demo, "local_audition", demo.Audition()))
        live = self.enterContext(patch.object(provider, "listen_to_case", side_effect=[
            provider.UnavailableError(MODEL, 30), answer, answer]))
        route = "/api/review/overlap-demo"
        with request_server(serve_web.RangeRequestHandler) as request:
            key = {"id": demo.PILOT_ID, "listen": "live"}
            url = f"{route}?id={demo.PILOT_ID}"
            self.assertEqual(request("POST", route, {**key, "missingOnly": True})[0], 200)
            first = self.settled(request, url)
            self.assertEqual(first["status"], "error")
            self.assertEqual((first["retryReason"], first["retryAfter"]), ("capacity", 30))
            self.assertNotIn("quota", first)
            self.assertEqual([r["status"] for r in first["cases"]], ["ready", "error", "missing", "ready"])
            self.assertEqual(first["cases"][2]["missingReason"], "capacity")
            self.assertEqual(first["cases"][3]["listeningSource"], "saved_contribution")
            self.assertEqual(live.call_count, 1)
            self.assertEqual(request("POST", route, {**key, "retryFailed": True})[0], 200)
            final = self.settled(request, url)
            self.assertEqual(final["completedCount"], 4)
            self.assertEqual(final["status"], "ready")
            self.assertNotIn("retryReason", final)
            self.assertNotIn("retryAfter", final)
            self.assertEqual([call.args[0]["case"] for call in live.call_args_list],
                             ["extra-01", "extra-01", "extra-02"])

    def test_failed_rms_refresh_keeps_previous_playable_and_retries_it(self):
        import appa_review_listen_cache as cache

        pilot, baseline, _, clip = case_fixture()
        digest = demo._clip_digest(clip)
        extra = {"case": "extra-01", "title": "추가", "supplemental": True, "pcmSha256": digest,
                 "tracks": baseline["tracks"], "focus": baseline["focus"], "clip": baseline["clip"]}
        pilot = replace(pilot, cases=(baseline, extra))
        entry_key = demo._listening_cache_digest(extra, digest)
        old = {**demo._historical(baseline), "listeningModel": MODEL}
        for name, row in old["tracks"].items():
            row["contribution"] = "meaningful" if name == "Main" else "none"
        new = {**old, "promptPolicy": RMS_POLICY, "rmsInPrompt": True, "mainReason": "직접 발화와 RMS를 대조했습니다.",
               "focusRmsDbfs": {"Main": -28.01, "Spill": -40.29}}
        self.enterContext(patch.object(cache, "CACHE_DIR", Path(self.enterContext(TemporaryDirectory()))))
        cache.save_listening(extra["case"], entry_key, old)
        self.enterContext(patch.object(demo, "audit_pilot", return_value=pilot))
        self.enterContext(patch.object(demo, "live_available", return_value=True))
        self.enterContext(patch.object(demo, "_fetch_clip", return_value=clip))
        self.enterContext(patch.object(demo, "local_audition", demo.Audition()))
        provider = self.enterContext(patch.object(demo, "_live", side_effect=[
            demo.ListeningCapacityFailure("잠시 후 재시도", 30), new]))
        route = "/api/review/overlap-demo"
        with request_server(serve_web.RangeRequestHandler) as request:
            key = {"id": demo.PILOT_ID, "listen": "live"}
            url = f"{route}?id={demo.PILOT_ID}"
            self.assertEqual(request("POST", route, {**key, "missingOnly": True})[0], 200)
            packet = self.settled(request, url)
            self.assertEqual(packet["status"], "error")
            row = packet["cases"][1]
            self.assertEqual((row["status"], row["refreshError"], row["rmsInPrompt"]), ("ready", "잠시 후 재시도", False))
            self.assertEqual(row["patches"][0]["trackId"], "spill")
            self.assertEqual(cache.load_saved_listening(extra["case"], entry_key), old)
            self.assertEqual(request("POST", route, {**key, "retryFailed": True})[0], 200)
            row = self.settled(request, url)["cases"][1]
            self.assertTrue(row["rmsInPrompt"])
            self.assertNotIn("refreshError", row)
            self.assertEqual(row["mainReason"], new["mainReason"])
            self.assertEqual({r["name"]: r["rmsDbfs"] for r in row["tracks"]}, new["focusRmsDbfs"])
            self.assertEqual(request("POST", route, {**key, "missingOnly": True})[0], 200)
            self.assertEqual(self.settled(request, url)["cases"][1]["listeningSource"], "saved_contribution")
            self.assertEqual(provider.call_count, 2)

    def test_archived_decisions_apply_even_when_signal_disagrees(self):
        _, case, tracks, clip = case_fixture()
        listening = demo._historical(case)
        case.update(clip=[10, 16], focus=[12, 13.5])
        for track in tracks.values():
            track["enabledIntervals"] = [{"start": 10, "end": 16}]
        # Make the proposed muted channel both louder and unrelated to the first.
        clip[1] = .4 * np.sin(2 * np.pi * 207 * np.arange(clip.shape[1]) / demo.SAMPLE_RATE)
        case["comparisons"][1]["originalWavHeldOutFit"]["explainedBandPowerPercent"] = 0
        rendered = demo._apply_listening(case, tracks, clip, listening, "historical")
        self.assertEqual(rendered["decisionPolicy"], "gemini_only")
        self.assertEqual(rendered["mainTrackId"], "main")
        self.assertEqual(rendered["loudestTrackId"], "spill")
        self.assertEqual(rendered["listeningSource"], "historical")
        self.assertEqual([(row["name"], row["action"], row["why"]) for row in rendered["tracks"]],
                         [("Main", "keep", "direct"), ("Spill", "disable", "leakage")])
        self.assertEqual(rendered["patches"], [{"trackId": "spill", "start": 12, "end": 13.5,
                                               "edgeFadeMs": 5, "decisionReason": "gemini_listening"}])
        self.assertEqual(rendered["contributionEvidence"], [])
        self.assertEqual(tracks["Spill"]["enabledIntervals"], [{"start": 10, "end": 16}])

    def test_live_and_saved_no_contribution_mute_despite_voice_like_waveform(self):
        _, case, tracks, clip = case_fixture()
        t = np.arange(clip.shape[1]) / demo.SAMPLE_RATE
        clip[1] = .08 * (np.sin(2 * np.pi * 193 * t) + np.sin(2 * np.pi * 386 * t))
        tracks["Possible reaction"] = {"id": "possible", "name": "Possible reaction",
                                       "enabledIntervals": [{"start": 0, "end": 6}]}
        case["tracks"] = list(tracks)
        clip = np.vstack((clip, np.zeros(clip.shape[1])))
        listening = {"mainTrack": "Main", "tracks": {
            "Main": {"classification": "voice_and_spill", "contribution": "meaningful", "action": "keep"},
            "Spill": {"classification": "no_voice", "contribution": "none", "action": "disable", "spillFrom": None},
            "Possible reaction": {"classification": "unclear", "contribution": "uncertain", "action": "keep"},
        }}
        for source in ("live", "saved_contribution"):
            with self.subTest(source=source):
                rendered = demo._apply_listening(case, tracks, clip, listening, source)
                self.assertEqual(rendered["listeningSource"], source)
                self.assertEqual([row["action"] for row in rendered["tracks"]], ["keep", "disable", "keep"])
                self.assertTrue(all(row["action"] == row["suggestedAction"] for row in rendered["tracks"]))
                self.assertEqual(rendered["patches"], [{"trackId": "spill", "start": 2, "end": 3.5,
                                                       "edgeFadeMs": 5, "decisionReason": "gemini_listening"}])

    def test_multiple_disables_without_a_main_and_all_keep(self):
        _, case, tracks, clip = case_fixture()
        listening = {"mainTrack": None, "tracks": {
            name: {"classification": "no_voice", "contribution": "none", "action": "disable"}
            for name in tracks
        }}
        inactive = demo._apply_listening(case, tracks, clip, listening, "saved_contribution")
        self.assertIsNone(inactive["mainTrackId"])
        self.assertEqual([patch["trackId"] for patch in inactive["patches"]], ["main", "spill"])
        self.assertTrue(all(row["action"] == "disable" for row in inactive["tracks"]))
        for row in listening["tracks"].values():
            row.update(classification="own_voice", contribution="meaningful", action="keep")
        kept = demo._apply_listening(case, tracks, clip, listening, "saved_contribution")
        self.assertEqual(kept["patches"], [])
        self.assertTrue(all(row["action"] == "keep" for row in kept["tracks"]))

    def test_reuses_new_listening_with_matching_pcm_and_persists_live_decision(self):
        pilot, case, _, clip = case_fixture()
        clip[1] = 0
        listening = {"mainTrack": "Main", "listeningModel": MODEL, "tracks": {
            "Main": {"contribution": "meaningful", "classification": "own_voice", "action": "keep"},
            "Spill": {"contribution": "none", "classification": "no_voice", "action": "disable", "spillFrom": None},
        }}
        digest = demo._clip_digest(clip)
        with patch.dict(demo.LIVE_CLIP_DIGESTS, {case["case"]: digest}), \
                patch.object(demo, "load_saved_listening", return_value=listening) as load, \
                patch.object(demo, "save_listening", side_effect=OSError("induced fixture write failure")) as save, \
                patch.object(demo, "_fetch_clip", return_value=clip), patch.object(demo, "_live", return_value=listening) as live:
            def finish(run):
                for _ in range(100):
                    packet = run.get(pilot)
                    if packet["status"] != "running":
                        return packet
                    time.sleep(.02)
                self.fail("Audition did not settle")

            reused = demo.Audition()
            reused.start(pilot, "historical")
            packet = finish(reused)
            self.assertEqual(packet["cases"][0]["listeningSource"], "saved_contribution")
            self.assertEqual(packet["cases"][0]["patches"][0]["decisionReason"], "gemini_listening")
            load.assert_called_once_with(case["case"], digest, MODEL)
            live.assert_not_called()
            save.assert_not_called()

            current = demo.Audition()
            current.start(pilot, "live")
            packet = finish(current)
            self.assertEqual(packet["status"], "ready")
            self.assertEqual(packet["cases"][0]["listeningSource"], "live")
            live.assert_called_once()
            save.assert_called_once_with(case["case"], digest, {**listening, "listeningModel": MODEL})

    def test_live_only_uploads_approved_pcm_and_exposes_safe_error(self):
        _, case, _, clip = case_fixture()
        provider = ModuleType("appa_review_listen")

        class ListenError(RuntimeError):
            pass

        provider.ListenError = ListenError
        with patch.dict(sys.modules, {provider.__name__: provider}), patch.object(provider, "listen_to_case", create=True) as listen:
            with self.assertRaisesRegex(demo.ListeningFailure, "일치하지"):
                demo._live(case, clip)
            listen.assert_not_called()
            digest = hashlib.sha256((clip * 32768).astype("<i2").tobytes()).hexdigest()
            with patch.dict(demo.LIVE_CLIP_DIGESTS, {case["case"]: digest}):
                listen.side_effect = ListenError("Gemini HTTP 429")
                with self.assertRaisesRegex(demo.ListeningFailure, "HTTP 429"):
                    demo._live(case, clip)
            listen.assert_called_once()

    def test_shared_http_access_is_historical_and_limited_to_selected_review(self):
        pilot, _, _, clip = case_fixture()
        local, shared = demo.Audition(), demo.Audition()
        self.enterContext(patch.object(demo, "local_audition", local))
        self.enterContext(patch.object(demo, "shared_audition", shared))
        self.enterContext(patch.object(demo, "audit_pilot", side_effect=lambda key: pilot if key == demo.PILOT_ID else None))
        self.enterContext(patch.object(demo, "_fetch_clip", return_value=clip))
        handler = partial(serve_web.SharedReviewRequestHandler, shared={"id": demo.PILOT_ID})
        with request_server(handler) as request:
            route = "/api/review/overlap-demo"
            url = f"{route}?id={demo.PILOT_ID}"
            self.assertEqual(request("GET", url)[1]["status"], "idle")
            self.assertEqual(request("GET", route + "?id=other")[0], 404)
            self.assertEqual(request("POST", route, {"id": "other"})[0], 404)
            self.assertEqual(request("POST", route, {"id": demo.PILOT_ID, "listen": "live"})[0], 403)
            self.assertEqual(request("POST", route, {"id": demo.PILOT_ID, "listen": "live", "retryFailed": True})[0], 403)
            self.assertEqual(request("POST", route, {"id": demo.PILOT_ID, "listen": "live", "caseId": "49m"})[0], 403)
            self.assertEqual(request("POST", route, {"id": demo.PILOT_ID, "start": 2})[0], 400)
            self.assertEqual(request("POST", route, {"id": demo.PILOT_ID}, {"Origin": "http://example.com"})[0], 403)
            self.assertEqual(request("POST", "/api/review/gate", {"id": demo.PILOT_ID})[0], 405)
            self.assertEqual(request("POST", route, {"id": demo.PILOT_ID})[1]["status"], "running")
            packet = self.settled(request, url)
            self.assertEqual(packet["status"], "ready")
            self.assertEqual(packet["provenance"]["listening"], "historical")
            self.assertEqual(packet["cases"][0]["patches"][0]["trackId"], "spill")
            self.assertEqual(local.get(pilot)["status"], "idle")

    def test_local_live_retry_and_single_case_restrict_provider_calls(self):
        pilot, case, _, clip = case_fixture()
        pilot = replace(pilot, cases=tuple({**case, "case": case_id} for case_id in demo.CASE_TITLES))
        self.enterContext(patch.object(demo, "local_audition", demo.Audition()))
        self.enterContext(patch.object(demo, "audit_pilot", side_effect=lambda key: pilot if key == demo.PILOT_ID else None))
        self.enterContext(patch.object(demo, "_fetch_clip", return_value=clip))
        self.enterContext(patch.object(demo, "live_available", return_value=True))
        entered, release = threading.Event(), threading.Event()
        calls = []

        def listen(item, _, *, model):
            self.assertEqual(model, MODEL)
            case_id = item["case"]
            calls.append(case_id)
            if case_id == "92m" and calls.count(case_id) == 1:
                raise demo.ListeningFailure("Gemini HTTP 503")
            if case_id == "92m" and calls.count(case_id) == 2:
                entered.set()
                if not release.wait(4):
                    raise RuntimeError("Retry was not released")
            return demo._historical(item)

        self.enterContext(patch.object(demo, "_live", side_effect=listen))
        with request_server(serve_web.RangeRequestHandler) as request:
            route = "/api/review/overlap-demo"
            url = f"{route}?id={demo.PILOT_ID}"
            body = {"id": demo.PILOT_ID, "listen": "live"}
            retry = {**body, "retryFailed": True}
            single = {**body, "caseId": "92m"}
            self.assertEqual(request("POST", route, retry)[0], 409)
            self.assertEqual(request("POST", route, {**single, "caseId": "other"})[0], 400)
            self.assertEqual(request("POST", route, {**single, "retryFailed": True})[0], 400)
            self.assertEqual(request("POST", route, single, {"Host": "example.com"})[0], 403)
            self.assertEqual(request("POST", route, body)[1]["status"], "running")
            failed = self.settled(request, url)
            self.assertEqual([c["status"] for c in failed["cases"]], ["ready", "error", "ready"])
            self.assertEqual((failed["selectedCount"], failed["completedCount"], failed["settledCount"]), (3, 2, 3))
            self.assertEqual(failed["cases"][1]["reason"], "Gemini HTTP 503")
            self.assertEqual(request("POST", route, {**retry, "id": "other"})[0], 409)
            try:
                retried = request("POST", route, retry)[1]
                self.assertEqual((retried["status"], retried["settledCount"]), ("running", 2))
                self.assertTrue(entered.wait(2))
                self.assertEqual(request("POST", route, retry)[0], 200)
                self.assertEqual(request("POST", route, single)[0], 409)
            finally:
                release.set()
            ready = self.settled(request, url)
            self.assertEqual([c["status"] for c in ready["cases"]], ["ready", "ready", "ready"])
            self.assertEqual([ready["cases"][i] for i in (0, 2)], [failed["cases"][i] for i in (0, 2)])
            self.assertEqual(calls, ["49m", "92m", "164m", "92m"])
            self.assertEqual(request("POST", route, retry)[0], 409)
            self.assertEqual(request("POST", route, single)[1]["selectedCount"], 1)
            selected = self.settled(request, url)
            self.assertEqual(selected["selectedCaseId"], "92m")
            self.assertEqual((selected["selectedCount"], selected["completedCount"], selected["settledCount"]), (1, 1, 1))
            self.assertEqual([c["status"] for c in selected["cases"]], ["skipped", "ready", "skipped"])
            for index in (0, 2):
                self.assertEqual(selected["cases"][index]["patches"], [])
                self.assertEqual(selected["cases"][index]["evidence"], [])
                self.assertTrue(all(row["classification"] is None for row in selected["cases"][index]["tracks"]))
            self.assertEqual(calls, ["49m", "92m", "164m", "92m", "92m"])


if __name__ == "__main__":
    unittest.main()
