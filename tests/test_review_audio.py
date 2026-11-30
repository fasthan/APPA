import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from functools import partial
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import appa_review as review
import appa_review_audio as audio
import serve_web


FFMPEG = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"


@contextmanager
def request_server(handler):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()

        def request(path, method="GET"):
            with closing(HTTPConnection(*server.server_address, timeout=8)) as connection:
                connection.request(method, path)
                response = connection.getresponse()
                return response.status, response.headers, response.read()

        try:
            yield request
        finally:
            server.shutdown()
            worker.join()


@unittest.skipUnless(Path(FFMPEG).is_file(), "ffmpeg is required for the aligned proxy fixture")
class ReviewAudioTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(review, "CACHE", self.root))
        self.cache = self.enterContext(patch.object(serve_web, "pcm_chunks", audio.PCMChunkCache()))
        self.base_id, self.variant_id = "1" * 24, "2" * 24
        self.frames = audio.SAMPLE_RATE * 9 + 6_000
        self.track_ids = ("f" * 16, "a" * 16)
        self.paths = []
        base_dir = self.root / self.base_id
        base_dir.mkdir()
        for frequency, track in zip((743, 321), self.track_ids):
            path = base_dir / f"track{track}.mp3"
            subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i",
                            f"sine=f={frequency}:r=48000:d=9.125", "-c:a", "libmp3lame", "-b:a", "64k", str(path)],
                           check=True)
            self.paths.append(path)
        tracks = [{"id": track_id, "name": f"Mic {index}", "enabledIntervals": [], "waveform": {},
                   "audioUrl": f"/api/review/audio?id={self.base_id}&track={track_id}"}
                  for index, track_id in enumerate(self.track_ids)]
        settings = review.gate_settings()
        base = {"id": self.base_id, "status": "ready", "duration": 9.125, "start": 0, "tracks": tracks,
                "gateSettings": settings, "gateBaselineVersion": 2}
        variant = {"id": self.variant_id, "baseId": self.base_id, "analysisEnd": 9.125,
                   "enabledByTrack": {track_id: [] for track_id in self.track_ids}, "gateSettings": settings}
        variant_dir = self.root / self.variant_id
        variant_dir.mkdir()
        for folder, packet in ((base_dir, base), (variant_dir, variant)):
            (folder / "session.json").write_text(json.dumps(packet))
        (variant_dir / "transcript.json").write_text(json.dumps({"status": "ready", "segments": []}))

    def chunk_path(self, session_id, chunk):
        return f"/api/review/pcm?id={session_id}&chunk={chunk}"

    def test_local_and_shared_endpoints_use_ordered_gapless_pcm(self):
        with request_server(serve_web.RangeRequestHandler) as request:
            status, _, body = request(f"/api/review/session?id={self.variant_id}")
            self.assertEqual(status, 200)
            manifest = json.loads(body)["pcm"]
            self.assertEqual(manifest, {"sampleRate": 48_000, "chunkFrames": 384_000, "frames": self.frames, "channels": 2})
            status, headers, first = request(self.chunk_path(self.variant_id, 0))
            self.assertEqual(status, 200)
            self.assertEqual(headers["Content-Type"], "application/octet-stream")
            self.assertEqual(int(headers["Content-Length"]), 384_000 * 4)
            status, _, tail = request(self.chunk_path(self.base_id, 1))
            self.assertEqual(status, 200)
            self.assertEqual(len(tail), (self.frames - 384_000) * 4)
            pcm = np.frombuffer(first + tail, dtype="<i2").reshape(-1, 2)
            for index, proxy in enumerate(self.paths):
                expected = subprocess.check_output([FFMPEG, "-v", "error", "-i", str(proxy), "-f", "s16le", "-"])
                np.testing.assert_array_equal(pcm[:, index], np.frombuffer(expected, dtype="<i2"))
            self.assertEqual(request(self.chunk_path(self.base_id, 0))[2], first)
            self.assertEqual(len(self.cache.chunks), 2)
            self.assertEqual(request(self.chunk_path(self.base_id, -1))[0], 400)
            self.assertEqual(request(self.chunk_path(self.base_id, "1&chunk=0"))[0], 400)
            self.assertEqual(request(self.chunk_path(self.base_id, 2))[0], 404)

        shared = review.load_shared_review(self.variant_id)
        shared["pcmSource"] = audio.shared_pcm_source(shared["session"], shared["media"])
        shared["session"] = serve_web.with_pcm_manifest(shared["session"])
        with request_server(partial(serve_web.SharedReviewRequestHandler, shared=shared)) as request:
            self.assertEqual(json.loads(request(f"/api/review/session?id={self.variant_id}")[2])["pcm"], manifest)
            self.assertEqual(request(self.chunk_path(self.base_id, 0))[0], 404)
            self.assertEqual(request(self.chunk_path(self.variant_id, 0))[2], first)
            status, headers, body = request(self.chunk_path(self.variant_id, 1), method="HEAD")
            self.assertEqual((status, int(headers["Content-Length"]), body), (200, len(tail), b""))

    def test_decode_only_pads_negligible_trim_rounding_at_actual_tail(self):
        cache = audio.PCMChunkCache()
        padded = cache.get(audio.ReviewPCM(self.frames + 2, tuple(self.paths)), 1)
        self.assertEqual(padded[-8:], bytes(8))
        self.assertEqual(len(padded), (self.frames + 2 - audio.CHUNK_FRAMES) * 4)
        with self.assertRaises(RuntimeError):
            cache.get(audio.ReviewPCM(self.frames + 100, tuple(self.paths)), 1)
        with self.assertRaises(RuntimeError):
            cache.get(audio.ReviewPCM(self.frames + audio.CHUNK_FRAMES, tuple(self.paths)), 1)


class PCMCacheTest(unittest.TestCase):
    def test_reuses_duplicate_requests_and_bounds_decoders_and_memory(self):
        with tempfile.TemporaryDirectory() as folder, ThreadPoolExecutor(max_workers=2) as pool:
            proxy = Path(folder) / "track.mp3"
            proxy.write_bytes(b"proxy")
            source = audio.ReviewPCM(audio.CHUNK_FRAMES * 2, (proxy,))
            cache = audio.PCMChunkCache(byte_limit=8, in_flight_limit=1)
            entered, release = threading.Event(), threading.Event()

            def decode(*_):
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("fixture decoder timed out")
                return b"12345678"

            with patch.object(audio, "_decode_chunk", side_effect=decode) as mock_decode:
                first = pool.submit(cache.get, source, 0)
                self.assertTrue(entered.wait(5))
                duplicate = pool.submit(cache.get, source, 0)
                with self.assertRaises(audio.PCMBusyError):
                    cache.get(source, 1)
                release.set()
                self.assertEqual(first.result(5), duplicate.result(5))
                self.assertEqual(mock_decode.call_count, 1)
                self.assertEqual(cache.get(source, 1), b"12345678")
                self.assertEqual(cache.bytes_used, 8)
                self.assertEqual(len(cache.chunks), 1)
                self.assertEqual(cache.get(source, 0), b"12345678")
                proxy.write_bytes(b"different proxy")
                self.assertEqual(cache.get(source, 0), b"12345678")
                self.assertEqual(mock_decode.call_count, 4)


if __name__ == "__main__":
    unittest.main()
