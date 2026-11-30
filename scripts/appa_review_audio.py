"""Bounded, sample-aligned chunks of the cached APPA review proxies."""

from collections import OrderedDict
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
import shutil
import stat
import subprocess
from threading import Lock


SAMPLE_RATE = 48_000
CHUNK_FRAMES = 8 * SAMPLE_RATE
SAMPLE_BYTES = 2
MAX_CHANNELS = 32
MAX_CACHE_BYTES = 32 * 1024 * 1024
MAX_IN_FLIGHT = 4
# The proxy filter and session duration can round their final sample differently.
MAX_TAIL_PAD_FRAMES = 2


class PCMBusyError(RuntimeError):
    pass


def pcm_manifest(session):
    channels = len(session.get("tracks", ()))
    if session.get("status") != "ready" or not 1 <= channels <= MAX_CHANNELS:
        return None
    frames = round(session["duration"] * SAMPLE_RATE)
    if frames <= 0:
        return None
    return {"sampleRate": SAMPLE_RATE, "chunkFrames": CHUNK_FRAMES, "frames": frames, "channels": channels}


@dataclass(frozen=True)
class ReviewPCM:
    frames: int
    paths: tuple[Path, ...]


def shared_pcm_source(session, media):
    manifest = pcm_manifest(session)
    if manifest is None:
        return None
    return ReviewPCM(manifest["frames"], tuple(media[track["id"]] for track in session["tracks"]))


def local_pcm_source(session_id):
    from appa_review import read_json, session_dir

    try:
        directory = session_dir(session_id).resolve()
    except ValueError:
        raise FileNotFoundError from None
    session = read_json(directory / "session.json")
    if "baseId" in session:
        if "enabledByTrack" not in session:
            raise FileNotFoundError
        directory = session_dir(session["baseId"]).resolve()
        session = read_json(directory / "session.json")

    manifest = pcm_manifest(session)
    if manifest is None:
        raise FileNotFoundError
    paths = tuple((directory / f"track{track['id']}.mp3").resolve() for track in session["tracks"])
    if any(path.parent != directory for path in paths):
        raise FileNotFoundError
    return ReviewPCM(manifest["frames"], paths)


def _media_fingerprint(paths):
    signature = []
    for path in paths:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size == 0:
            raise FileNotFoundError
        signature.append((path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return tuple(signature)


def _decode_track(ffmpeg, path, start, frames, is_tail):
    preroll = min(SAMPLE_RATE, start)
    seek = (start - preroll) / SAMPLE_RATE
    filters = (f"aresample={SAMPLE_RATE},atrim=start_sample={preroll}:end_sample={preroll + frames},"
               "asetpts=PTS-STARTPTS")
    try:
        result = subprocess.run(
            [ffmpeg, "-nostdin", "-v", "error", "-xerror", "-err_detect", "explode", "-ss", f"{seek:.9f}",
             "-i", str(path), "-map", "0:a:0", "-af", filters, "-ac", "1", "-ar", str(SAMPLE_RATE),
             "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("Could not decode the review audio proxy") from exc
    expected = frames * SAMPLE_BYTES
    missing = expected - len(result.stdout)
    if is_tail and 0 < missing <= MAX_TAIL_PAD_FRAMES * SAMPLE_BYTES and missing % SAMPLE_BYTES == 0:
        return result.stdout + bytes(missing)
    if missing != 0:
        raise RuntimeError("Review audio proxy ended outside its declared sample range")
    return result.stdout


def _decode_chunk(source, start, frames):
    ffmpeg = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    stride = SAMPLE_BYTES * len(source.paths)
    is_tail = start + frames == source.frames
    packed = bytearray(frames * stride)
    for channel, path in enumerate(source.paths):
        mono = _decode_track(ffmpeg, path, start, frames, is_tail)
        offset = channel * SAMPLE_BYTES
        packed[offset::stride] = mono[::SAMPLE_BYTES]
        packed[offset + 1::stride] = mono[1::SAMPLE_BYTES]
    return bytes(packed)


class PCMChunkCache:
    def __init__(self, byte_limit=MAX_CACHE_BYTES, in_flight_limit=MAX_IN_FLIGHT):
        self.byte_limit = byte_limit
        self.in_flight_limit = in_flight_limit
        self.chunks = OrderedDict()
        self.bytes_used = 0
        self.in_flight = {}
        self.lock = Lock()

    def get(self, source, chunk):
        start = chunk * CHUNK_FRAMES
        if not 0 <= start < source.frames:
            raise FileNotFoundError
        frames = min(CHUNK_FRAMES, source.frames - start)
        signature = _media_fingerprint(source.paths)
        key = (signature, start, frames)
        with self.lock:
            cached = self.chunks.get(key)
            if cached is not None:
                self.chunks.move_to_end(key)
                return cached
            pending = self.in_flight.get(key)
            owner = pending is None
            if owner:
                if len(self.in_flight) >= self.in_flight_limit:
                    raise PCMBusyError("PCM decoder is busy")
                pending = self.in_flight[key] = Future()
        if not owner:
            return pending.result()

        try:
            payload = _decode_chunk(source, start, frames)
            if _media_fingerprint(source.paths) != signature:
                raise RuntimeError("Review audio changed during decoding")
            with self.lock:
                if len(payload) <= self.byte_limit:
                    self.chunks[key] = payload
                    self.bytes_used += len(payload)
                    while self.bytes_used > self.byte_limit:
                        self.bytes_used -= len(self.chunks.popitem(last=False)[1])
            pending.set_result(payload)
            return payload
        except BaseException as exc:
            pending.set_exception(exc)
            raise
        finally:
            with self.lock:
                del self.in_flight[key]


pcm_chunks = PCMChunkCache()
