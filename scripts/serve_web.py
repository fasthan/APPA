#!/usr/bin/env python3
"""Serve the APPA web UI with byte-range support for audio seeking."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from appa_review_audio import PCMBusyError, local_pcm_source, pcm_chunks, pcm_manifest, shared_pcm_source


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def with_pcm_manifest(session):
    manifest = pcm_manifest(session)
    return {**session, "pcm": manifest} if manifest is not None else session


def with_overlap_demo(session, loopback=False):
    from appa_review_overlap_demo import PILOT_ID, audit_pilot, live_available

    pilot = audit_pilot(session["id"]) if session["id"] == PILOT_ID else None
    if pilot is None:
        return session
    return {**session, "overlapDemo": True, "overlapDemoLive": loopback and live_available(),
            "overlapDemoSupplemental": any(case.get("supplemental") for case in pilot.cases)}


def loopback_host(host):
    try:
        parsed = urlsplit("//" + host)
        if parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password:
            return False
        return parsed.hostname == "localhost" or ip_address(parsed.hostname or "").is_loopback
    except ValueError:
        return False


def review_search(snapshot, params):
    allowed = {"id", "q", "track", "mode", "minRms", "offset", "limit"}
    if params.keys() - allowed or any(len(values) != 1 for values in params.values()):
        raise ValueError("대사 검색 조건을 확인해 주세요.")
    query = params.get("q", [""])[0].strip()
    track = params.get("track", [""])[0] or None
    mode = params.get("mode", ["cue"])[0]
    if len(query) > 256 or (track and len(track) > 64) or mode not in ("cue", "detail"):
        raise ValueError("대사 검색 조건을 확인해 주세요.")
    try:
        offset = int(params.get("offset", ["0"])[0])
        limit = int(params.get("limit", ["100"])[0])
        floor = params.get("minRms", [""])[0]
        min_rms = float(floor) if floor else None
    except ValueError:
        raise ValueError("검색 범위나 최소 RMS를 숫자로 입력해 주세요.") from None
    if not 0 <= offset <= 1_000_000 or not 1 <= limit <= 100:
        raise ValueError("검색 페이지 범위를 확인해 주세요.")
    if min_rms is not None and (not math.isfinite(min_rms) or not -120 <= min_rms <= 0):
        raise ValueError("최소 RMS는 -120~0 dBFS로 입력해 주세요.")
    return snapshot.search(query, mode, track, min_rms, offset, limit)


class RangeRequestHandler(SimpleHTTPRequestHandler):
    """Static file handler that supports HTTP Range requests.

    Browser media elements need `206 Partial Content` responses to seek inside
    long MP3 previews without downloading the whole file from the start.
    """

    range: tuple[int, int] | None = None
    project_root = PROJECT_ROOT

    def python_executable(self) -> str:
        venv_python = self.project_root / ".venv" / "bin" / "python"
        return str(venv_python) if venv_python.exists() else sys.executable

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path.startswith("/api/review/") and url.path not in ("/api/review/audio", "/api/review/pcm"):
            self.handle_review(url, write=False)
        else:
            super().do_GET()

    def do_POST(self):
        clean_path = self.path.split("?", 1)[0]
        if clean_path == "/api/review/overlap-demo":
            self.handle_overlap_demo_post()
            return
        if clean_path.startswith("/api/review/"):
            self.handle_review(urlsplit(self.path), write=True)
            return
        if clean_path == "/api/session/prepare":
            self.handle_prepare_session()
            return
        if clean_path == "/api/bss/analyze":
            self.handle_bss_analyze()
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Unknown API endpoint")

    def handle_review(self, url, write):
        try:
            import appa_review as review
            action = url.path.removeprefix("/api/review/")
            if write:
                origin = self.headers.get("Origin")
                if origin and urlsplit(origin).netloc != self.headers.get("Host"):
                    self.send_json_response({"error": "다른 사이트에서 요청할 수 없습니다."}, HTTPStatus.FORBIDDEN)
                    return
                if self.headers.get_content_type() != "application/json":
                    raise ValueError("JSON 요청이 필요합니다.")
                if not 0 < int(self.headers.get("Content-Length", 0)) <= 16384:
                    raise ValueError("요청 크기를 확인해 주세요.")
                body = self.read_json_body()
                if not isinstance(body, dict):
                    raise ValueError("JSON 객체가 필요합니다.")
                if action == "analyze":
                    result = review.start_analysis(body.get("sourceId"), body.get("start"), body.get("end"))
                elif action == "gate":
                    result = review.apply_gate(body.get("id"), body.get("settings"))
                elif action == "transcribe":
                    result = review.start_transcription(body.get("id"))
                else:
                    raise FileNotFoundError("알 수 없는 요청입니다.")
            else:
                params = parse_qs(url.query, keep_blank_values=True)
                session_id = params.get("id", [""])[0]
                if action == "sources":
                    result = {**review.list_sources(), "gateDefaults": review.gate_settings({})}
                elif action == "session":
                    result = with_overlap_demo(with_pcm_manifest(review.session_info(session_id)), self.is_loopback_request())
                elif action == "transcripts":
                    result = review.transcripts(session_id, include_search=True)
                elif action == "search":
                    result = review_search(review.local_review_search(session_id), params)
                elif action == "overlap-demo":
                    from appa_review_overlap_demo import audit_pilot, local_audition, shared_audition

                    if params != {"id": [session_id]} or not session_id:
                        raise ValueError("리뷰 ID를 확인해 주세요.")
                    audition = local_audition if self.is_loopback_request() else shared_audition
                    result = audition.get(audit_pilot(session_id))
                else:
                    raise FileNotFoundError("알 수 없는 요청입니다.")
            self.send_json_response(result)
        except FileNotFoundError as exc:
            self.send_json_response({"error": str(exc)}, HTTPStatus.NOT_FOUND)
        except (TypeError, ValueError) as exc:
            self.send_json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self.send_json_response({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def is_loopback_request(self):
        return ip_address(self.client_address[0]).is_loopback and loopback_host(self.headers.get("Host", ""))

    def handle_overlap_demo_post(self, shared=None):
        from appa_review_overlap_demo import (
            CASE_TITLES, SUPPLEMENTAL_IDS, AuditionBusy, RetryUnavailable, audit_pilot,
            live_available, local_audition, shared_audition,
        )

        origin = self.headers.get("Origin")
        if origin and origin != "http://" + self.headers.get("Host", ""):
            self.send_json_response({"error": "다른 사이트에서 요청할 수 없습니다."}, HTTPStatus.FORBIDDEN)
            return
        try:
            if (urlsplit(self.path).query or self.headers.get_content_type() != "application/json"
                    or not 0 < int(self.headers.get("Content-Length", 0)) <= 256):
                raise ValueError
            body = self.read_json_body()
            if not isinstance(body, dict) or body.keys() - {"id", "listen", "retryFailed", "caseId", "missingOnly"}:
                raise ValueError
            session_id = body.get("id")
            listen = body.get("listen", "historical")
            retry_failed = body.get("retryFailed", False)
            case_id = body.get("caseId")
            missing_only = body.get("missingOnly", False)
            if (not isinstance(session_id, str) or not session_id or listen not in ("historical", "live")
                    or not isinstance(retry_failed, bool) or not isinstance(missing_only, bool)):
                raise ValueError
            if "caseId" in body and (not isinstance(case_id, str) or case_id not in (*CASE_TITLES, *SUPPLEMENTAL_IDS)
                                     or retry_failed or missing_only):
                raise ValueError
            if retry_failed and missing_only:
                raise ValueError
        except (TypeError, ValueError):
            self.send_json_response({"error": "리뷰 ID와 듣기 방식을 확인해 주세요."}, HTTPStatus.BAD_REQUEST)
            return
        if shared is not None and session_id != shared["id"]:
            self.send_json_response({"error": "공유 리뷰를 찾을 수 없습니다."}, HTTPStatus.NOT_FOUND)
            return
        local = shared is None and self.is_loopback_request()
        if listen == "live" and (not local or not live_available()):
            self.send_json_response({"error": "실시간 Gemini 청취는 설정된 로컬 편집기에서만 사용할 수 있습니다."},
                                    HTTPStatus.FORBIDDEN)
            return
        if (case_id is not None or missing_only) and listen != "live":
            self.send_json_response({"error": "이 구간 선택은 로컬 실시간 청취에서 사용할 수 있습니다."}, HTTPStatus.FORBIDDEN)
            return
        audition = local_audition if local else shared_audition
        pilot = audit_pilot(session_id)
        try:
            if retry_failed:
                if listen != "live":
                    raise RetryUnavailable
                packet = audition.retry_failed(pilot)
            else:
                packet = audition.start(pilot, listen, case_id, missing_only)
        except ValueError as exc:
            self.send_json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        except RetryUnavailable:
            self.send_json_response({"error": "이 리뷰에서 다시 청취할 실패 구간이 없습니다."}, HTTPStatus.CONFLICT)
            return
        except AuditionBusy:
            self.send_json_response({"error": "다른 시연 구간을 준비하고 있습니다."}, HTTPStatus.CONFLICT)
            return
        self.send_json_response(packet)

    def read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else b"{}"
        return json.loads(body.decode("utf-8"))

    def send_json_response(self, payload: str | dict, status: HTTPStatus = HTTPStatus.OK):
        if isinstance(payload, str):
            response = payload.encode("utf-8")
        else:
            response = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def run_json_command(self, command: list[str]) -> str:
        try:
            result = subprocess.run(
                command,
                cwd=self.project_root,
                check=True,
                capture_output=True,
                text=True,
            )
        except subprocess.CalledProcessError as error:
            detail = (error.stderr or error.stdout or str(error)).strip()
            raise RuntimeError(detail) from error
        return result.stdout

    def handle_prepare_session(self):
        try:
            payload = self.read_json_body()
            file_names = payload.get("fileNames") or []
            command = [
                self.python_executable(),
                str(self.project_root / "scripts" / "prepare_session_assets.py"),
            ]
            for file_name in file_names:
                command.extend(["--file-name", str(file_name)])

            self.send_json_response(self.run_json_command(command))
        except Exception as error:
            self.send_json_response({"error": str(error)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def handle_bss_analyze(self):
        try:
            payload = self.read_json_body()
            session_id = str(payload.get("sessionId") or "miuse-full")
            start = float(payload.get("start") or 0)
            duration = float(payload.get("duration") or 360)
            algorithms = payload.get("algorithms") or ["auxiva"]
            if not isinstance(algorithms, list):
                algorithms = ["auxiva"]

            command = [
                self.python_executable(),
                str(self.project_root / "scripts" / "run_bss_cache.py"),
                "--session-id",
                session_id,
                "--start",
                str(start),
                "--duration",
                str(duration),
                "--algorithms",
                *[str(algorithm) for algorithm in algorithms],
            ]

            self.send_json_response(self.run_json_command(command))
        except Exception as error:
            self.send_json_response({"error": str(error)}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return

    def send_head(self):
        url = urlsplit(self.path)
        if url.path == "/api/review/pcm":
            return self.send_pcm_chunk(parse_qs(url.query, keep_blank_values=True))
        if url.path == "/api/review/audio":
            from appa_review import media_path
            query = parse_qs(url.query)
            try:
                path = str(media_path(query.get("id", [""])[0], query.get("track", [""])[0]))
            except (ValueError, FileNotFoundError):
                self.send_error(HTTPStatus.NOT_FOUND, "Unknown review track")
                return None
        else:
            path = self.translate_path(self.path)
        if os.path.isdir(path):
            parts = self.path.split("?")
            clean_path = parts[0]
            if not clean_path.endswith("/"):
                self.send_response(HTTPStatus.MOVED_PERMANENTLY)
                self.send_header("Location", clean_path + "/" + ("?" + parts[1] if len(parts) > 1 else ""))
                self.end_headers()
                return None
            for index in ("index.html", "index.htm"):
                index_path = os.path.join(path, index)
                if os.path.isfile(index_path):
                    path = index_path
                    break
            else:
                return self.list_directory(path)

        return self.send_path(path)

    def send_pcm_chunk(self, query, shared=None):
        if (query.keys() != {"id", "chunk"} or any(len(values) != 1 for values in query.values())
                or not re.fullmatch(r"[0-9]{1,12}", query["chunk"][0])):
            self.send_error(HTTPStatus.BAD_REQUEST, "Invalid review audio chunk query")
            return None
        session_id = query["id"][0]
        try:
            if shared is None:
                source = local_pcm_source(session_id)
            else:
                source = shared.get("pcmSource") if session_id == shared["id"] else None
            if source is None:
                raise FileNotFoundError
            payload = pcm_chunks.get(source, int(query["chunk"][0]))
        except FileNotFoundError:
            self.send_error(HTTPStatus.NOT_FOUND, "Unknown review audio chunk")
            return None
        except PCMBusyError:
            self.send_error(HTTPStatus.SERVICE_UNAVAILABLE, "Review audio decoder is busy; retry the chunk")
            return None
        except (OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
            self.log_error("Could not decode review audio: %s", exc)
            self.send_error(HTTPStatus.INTERNAL_SERVER_ERROR, "Could not decode review audio")
            return None

        self.range = None
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        return BytesIO(payload)

    def send_path(self, path):
        ctype = self.guess_type(path)
        try:
            file = open(path, "rb")
        except OSError:
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return None

        size = os.fstat(file.fileno()).st_size
        start = 0
        end = size - 1
        status = HTTPStatus.OK
        range_header = self.headers.get("Range")

        if range_header:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
            if not match:
                file.close()
                self.send_error(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                return None

            first, last = match.groups()
            if first == "" and last == "":
                file.close()
                self.send_error(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                return None

            if first == "":
                length = int(last)
                start = max(size - length, 0)
            else:
                start = int(first)
                if last:
                    end = min(int(last), size - 1)

            if start >= size or start > end:
                file.close()
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return None

            status = HTTPStatus.PARTIAL_CONTENT

        self.range = (start, end)
        self.send_response(status)
        self.send_header("Content-type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Last-Modified", self.date_time_string(os.fstat(file.fileno()).st_mtime))
        self.end_headers()
        return file

    def copyfile(self, source, outputfile):
        if not self.range:
            try:
                return super().copyfile(source, outputfile)
            except (BrokenPipeError, ConnectionResetError):
                return None

        start, end = self.range
        source.seek(start)
        remaining = end - start + 1
        while remaining > 0:
            chunk = source.read(min(1024 * 1024, remaining))
            if not chunk:
                break
            try:
                outputfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                break
            remaining -= len(chunk)


class SharedReviewRequestHandler(RangeRequestHandler):
    """Serve only one completed review and its playback files."""

    static_files = {
        "/review/": "index.html",
        "/review/app.js": "app.js",
        "/review/playback.js": "playback.js",
        "/review/styles.css": "styles.css",
    }

    def __init__(self, *args, shared, **kwargs):
        self.shared = shared
        super().__init__(*args, **kwargs)

    def do_GET(self):
        SimpleHTTPRequestHandler.do_GET(self)

    def do_POST(self):
        if urlsplit(self.path).path == "/api/review/overlap-demo":
            self.handle_overlap_demo_post(self.shared)
            return
        self.send_error(HTTPStatus.METHOD_NOT_ALLOWED, "Shared review is read only")

    def send_head(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query, keep_blank_values=True)
        selected = {"id": [self.shared["id"]]}
        if url.path in ("/", "/review") or (url.path == "/review/" and not url.query):
            self.send_response(HTTPStatus.FOUND)
            self.send_header("Location", f"/review/?id={self.shared['id']}")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None

        asset = self.static_files.get(url.path)
        if asset and (url.path != "/review/" or query == selected):
            return self.send_path(str(PROJECT_ROOT / "web" / "review" / asset))

        if url.path == "/api/review/sources" and not url.query:
            return self.send_shared_json(self.shared["sources"])
        if url.path in ("/api/review/session", "/api/review/transcripts") and query == selected:
            return self.send_shared_json(self.shared[url.path.rsplit("/", 1)[-1]])
        if url.path == "/api/review/overlap-demo" and query == selected:
            from appa_review_overlap_demo import audit_pilot, shared_audition

            return self.send_shared_json(shared_audition.get(audit_pilot(self.shared["id"])))
        if url.path == "/api/review/search" and query.get("id") == selected["id"]:
            try:
                result = review_search(self.shared["search"], query)
            except ValueError as exc:
                return self.send_shared_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception:
                self.log_error("Could not search the shared transcript")
                return self.send_shared_json({"error": "대사를 검색하지 못했습니다."}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return self.send_shared_json(result)
        if url.path == "/api/review/audio":
            track = query.get("track", [""])[0]
            path = self.shared["media"].get(track)
            if path and query == {**selected, "track": [track]}:
                return self.send_path(str(path))
        if url.path == "/api/review/pcm":
            return self.send_pcm_chunk(query, self.shared)

        self.send_error(HTTPStatus.NOT_FOUND, "Unknown shared review resource")
        return None

    def send_shared_json(self, payload, status=HTTPStatus.OK):
        if not isinstance(payload, bytes):
            payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.range = None
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        return BytesIO(payload)


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve APPA web assets with HTTP range support.")
    parser.add_argument("--port", type=int, default=5177)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--directory", default=None)
    parser.add_argument("--share-review", metavar="ID", help="Share one completed review and transcript read only.")
    args = parser.parse_args()

    if args.share_review is not None and args.directory is not None:
        parser.error("--share-review uses the built-in review assets and cannot be combined with --directory.")

    directory = Path(args.directory).expanduser() if args.directory else PROJECT_ROOT / "web"
    if not directory.is_absolute():
        directory = PROJECT_ROOT / directory
    directory = directory.resolve()
    if not directory.is_dir():
        parser.error(f"Web directory does not exist: {directory}")

    if args.share_review is None:
        handler = partial(RangeRequestHandler, directory=directory)
    else:
        from appa_review import load_shared_review

        try:
            shared = load_shared_review(args.share_review)
            shared["pcmSource"] = shared_pcm_source(shared["session"], shared["media"])
            shared["session"] = with_overlap_demo(with_pcm_manifest(shared["session"]))
            for action in ("sources", "session", "transcripts"):
                shared[action] = json.dumps(shared[action], ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            parser.error(str(exc))
        handler = partial(SharedReviewRequestHandler, directory=directory, shared=shared)
    server = ThreadingHTTPServer((args.host, args.port), handler)
    content = f"read-only review {args.share_review}" if args.share_review is not None else directory
    print(f"Serving {content} at http://{args.host}:{args.port}/ with byte-range support", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nAPPA web server stopped.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    # The review worker also uses the project dependencies inside this process.
    venv = PROJECT_ROOT / ".venv" / "bin"
    if importlib.util.find_spec("numpy") is None and (venv / "python").exists() and Path(sys.prefix) != venv.parent:
        os.execv(str(venv / "python"), [str(venv / "python"), __file__, *sys.argv[1:]])
    main()
