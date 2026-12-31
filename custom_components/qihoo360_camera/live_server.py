"""On-demand local MPEG-TS server embedded in Home Assistant.

One lightweight HTTP listener (ephemeral 127.0.0.1 port) serves any number of
registered cameras at ``/live/<sn>.ts``.  Each camera has its own
``LiveSession``; a session only starts its GodSees engine + ffmpeg when an HTTP
viewer connects, and stops 15 seconds after the last viewer disconnects.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from .const import DEFAULT_IDLE_TIMEOUT, FFMPEG_BIN_ENV
from .godsees.engine import LiveEngine

_LOGGER = logging.getLogger(__name__)
_RING_MAX = 800 * 1024  # let a new viewer begin with the latest ~2-3 seconds
_TS_PKT = 188
_STALL_RESTART_S = 10.0  # restart the camera engine if no new video arrives for this long


def _find_ffmpeg() -> str:
    env_bin = os.environ.get(FFMPEG_BIN_ENV)
    if env_bin:
        return env_bin
    return shutil.which("ffmpeg") or "/usr/bin/ffmpeg"


class TsHub:
    """Broadcast MPEG-TS chunks to all current HTTP clients of one camera."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.buf = bytearray()
        self.clients: list[queue.Queue[bytes | None]] = []
        self.total = 0
        self.alive = False

    def begin(self) -> None:
        with self.lock:
            self.buf.clear()
            self.alive = True

    def end(self) -> None:
        """Close current HTTP viewers so a restarted ffmpeg gets a clean timestamp base."""
        with self.lock:
            self.alive = False
            self.buf.clear()
            for q in list(self.clients):
                try:
                    q.put_nowait(None)
                except queue.Full:
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        pass
                    try:
                        q.put_nowait(None)
                    except queue.Full:
                        pass

    def put(self, chunk: bytes) -> None:
        if not chunk:
            return
        with self.lock:
            self.buf += chunk
            self.total += len(chunk)
            if len(self.buf) > _RING_MAX:
                cut = ((len(self.buf) - _RING_MAX) + _TS_PKT - 1) // _TS_PKT * _TS_PKT
                del self.buf[:cut]
            for q in list(self.clients):
                try:
                    q.put_nowait(chunk)
                except queue.Full:
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        pass
                    try:
                        q.put_nowait(chunk)
                    except queue.Full:
                        pass

    def subscribe(self) -> tuple[queue.Queue[bytes | None], bytes]:
        q: queue.Queue[bytes | None] = queue.Queue(maxsize=256)
        with self.lock:
            snap = bytes(self.buf)
            self.clients.append(q)
        return q, snap

    def unsubscribe(self, q: queue.Queue[bytes | None]) -> None:
        with self.lock:
            if q in self.clients:
                self.clients.remove(q)

    def client_count(self) -> int:
        with self.lock:
            return len(self.clients)


class LiveSession:
    """One camera's on-demand GodSees -> ffmpeg -> MPEG-TS pipeline."""

    def __init__(self, config: dict[str, str], idle_timeout: float = DEFAULT_IDLE_TIMEOUT) -> None:
        self.config = dict(config)
        self.idle_timeout = idle_timeout
        self.hub = TsHub()
        self.lock = threading.RLock()
        self.thread: threading.Thread | None = None
        self.engine: LiveEngine | None = None
        self.ff: subprocess.Popen[bytes] | None = None
        self.active = False
        self.stopping = False
        self.closed = False
        self.last_client_at = 0.0
        self.last_error = ""
        self.session_count = 0
        self.video_frames = 0
        self.audio_frames = 0
        self.last_frame_at = 0.0
        self._watchdog = threading.Thread(
            target=self._watchdog_loop, name=f"360-live-watchdog-{self.config.get('sn')}", daemon=True
        )
        self._watchdog.start()

    # ---- lifecycle -----------------------------------------------------
    def ensure_started(self) -> None:
        with self.lock:
            self.last_client_at = time.time()
            if self.closed:
                return
            if self.thread is not None and self.thread.is_alive():
                return
            self.thread = threading.Thread(
                target=self._run_loop, name=f"360-live-{self.config.get('sn')}", daemon=True
            )
            self.thread.start()

    def stop_now(self) -> None:
        """Unregister / reload: stop engine and allow the session thread to exit."""
        self.closed = True
        with self.lock:
            eng = self.engine
            ff = self.ff
        if eng is not None:
            try:
                eng.stop()
            except Exception:  # noqa: BLE001
                pass
        if ff is not None and ff.poll() is None:
            try:
                ff.kill()
            except Exception:  # noqa: BLE001
                pass
        self.hub.end()

    def _watchdog_loop(self) -> None:
        while not self.closed:
            time.sleep(0.5)
            now = time.time()
            eng = None
            with self.lock:
                if self.hub.client_count():
                    self.last_client_at = now
                    continue
                if not self.active or self.stopping:
                    continue
                if now - self.last_client_at > self.idle_timeout and (self.engine or self.ff):
                    self.stopping = True
                    eng = self.engine
            if eng is not None:
                _LOGGER.info("360 camera %s: no viewer for %.0fs, stopping stream", self.config.get("sn"),
                             now - self.last_client_at)
                try:
                    eng.stop()
                except Exception:  # noqa: BLE001
                    pass

    def _run_loop(self) -> None:
        with self.lock:
            self.session_count += 1
            sid = self.session_count
            self.active = True
            self.stopping = False
        _LOGGER.info("360 camera %s: stream session #%d starting", self.config.get("sn"), sid)
        try:
            while not self.closed:
                try:
                    self._run_once(sid)
                except Exception as err:  # noqa: BLE001
                    self.last_error = repr(err)
                    _LOGGER.exception("360 camera %s: stream session #%d error: %s", self.config.get("sn"), sid, err)
                with self.lock:
                    self.engine = None
                    self.ff = None
                    self.stopping = False
                time.sleep(0.2)  # let HTTP handlers process the close sentinel and unsubscribe
                if self.hub.client_count() == 0 or self.closed:
                    break
                _LOGGER.warning("360 camera %s: stream ended with viewers still connected, retrying in 2s",
                                self.config.get("sn"))
                time.sleep(2.0)
        finally:
            with self.lock:
                self.active = False
                self.stopping = False
                self.thread = None
            self.hub.end()
            _LOGGER.info("360 camera %s: stream session #%d finished", self.config.get("sn"), sid)

    def _run_once(self, sid: int) -> None:
        cfg = self.config
        ffmpeg = _find_ffmpeg()
        v_r, v_w = os.pipe()
        a_r, a_w = os.pipe()
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-fflags", "+genpts",
            "-probesize", "32768", "-analyzeduration", "0",
            "-f", "hevc", "-framerate", "15", "-i", f"/dev/fd/{v_r}",
            "-analyzeduration", "0",
            "-f", "aac", "-i", f"/dev/fd/{a_r}",
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
            "-crf", "27", "-pix_fmt", "yuv420p", "-g", "15", "-keyint_min", "15", "-sc_threshold", "0",
            "-c:a", "copy",
            "-flush_packets", "1", "-mpegts_flags", "+resend_headers",
            "-f", "mpegts", "pipe:1",
        ]
        try:
            ff = subprocess.Popen(  # noqa: S603 - fixed argv, ffmpeg binary from PATH/env
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                pass_fds=(v_r, a_r),
                bufsize=0,
                close_fds=True,
            )
        except Exception:
            os.close(v_r)
            os.close(v_w)
            os.close(a_r)
            os.close(a_w)
            raise
        os.close(v_r)
        os.close(a_r)

        broken = {"flag": False}
        vq: queue.Queue[bytes | None] = queue.Queue()
        aq: queue.Queue[bytes | None] = queue.Queue()

        def _writer(fd: int, q: queue.Queue[bytes | None]) -> None:
            try:
                while True:
                    chunk = q.get()
                    if chunk is None:
                        break
                    mv = memoryview(chunk)
                    while mv:
                        try:
                            n = os.write(fd, mv)
                        except OSError:
                            broken["flag"] = True
                            return
                        if n <= 0:
                            broken["flag"] = True
                            return
                        mv = mv[n:]
            finally:
                try:
                    os.close(fd)
                except OSError:
                    pass

        vw = threading.Thread(target=_writer, args=(v_w, vq), daemon=True)
        aw = threading.Thread(target=_writer, args=(a_w, aq), daemon=True)
        vw.start()
        aw.start()

        self.hub.begin()
        reader = threading.Thread(target=self._ffmpeg_reader, args=(ff,), daemon=True)
        reader.start()
        state = {"video_started": False}

        def on_video(annexb: bytes, _ts_ms: int) -> None:
            if not annexb or broken["flag"]:
                return
            state["video_started"] = True
            vq.put(annexb)
            self.video_frames += 1
            self.last_frame_at = time.time()

        def on_audio(adts: bytes) -> None:
            # Wait for the first video frame so both ffmpeg inputs start at t=0.
            if broken["flag"] or not state["video_started"] or not adts:
                return
            aq.put(adts)
            self.audio_frames += 1

        try:
            _LOGGER.info("360 camera %s: starting live session #%d (%s)", cfg["sn"], sid, cfg["product_key"])
            while not self.closed and not self.stopping:
                eng = LiveEngine(
                    auth_b64=cfg["auth_b64"],
                    m2=cfg["m2"],
                    product_key=cfg["product_key"],
                    sn=cfg["sn"],
                    on_h264=on_video,
                    on_audio=on_audio,
                    uid=cfg.get("uid", ""),
                    ffmpeg_bin=None,
                )
                with self.lock:
                    self.engine = eng
                    self.ff = ff
                engine_started = time.time()
                eng_thread = threading.Thread(
                    target=eng.run, name=f"360-live-engine-{cfg['sn']}", daemon=True
                )
                eng_thread.start()
                reason = "engine exited"
                while eng_thread.is_alive():
                    time.sleep(0.5)
                    if self.closed or self.stopping:
                        reason = "stop requested"
                        break
                    if ff.poll() is not None:
                        reason = "ffmpeg exited"
                        break
                    if time.time() - max(engine_started, self.last_frame_at) > _STALL_RESTART_S:
                        reason = "no video frames"
                        _LOGGER.warning(
                            "360 camera %s: no video for %.0fs, restarting source engine",
                            cfg["sn"], time.time() - max(engine_started, self.last_frame_at),
                        )
                        break
                if eng_thread.is_alive():
                    try:
                        eng.stop()
                    except Exception:  # noqa: BLE001
                        pass
                    eng_thread.join(timeout=5.0)
                with self.lock:
                    if self.engine is eng:
                        self.engine = None
                if self.closed or self.stopping or ff.poll() is not None:
                    _LOGGER.info("360 camera %s: stream session #%d ending (%s)", cfg["sn"], sid, reason)
                    break
                if self.hub.client_count() == 0:
                    _LOGGER.info("360 camera %s: no viewers left, stopping session #%d", cfg["sn"], sid)
                    break
                _LOGGER.warning(
                    "360 camera %s: source engine ended (%s), restarting without closing viewer stream",
                    cfg["sn"], reason,
                )
                time.sleep(1.0)
        finally:
            with self.lock:
                eng = self.engine
                self.engine = None
            if eng is not None:
                try:
                    eng.stop()
                except Exception:  # noqa: BLE001
                    pass
            self.hub.end()
            vq.put(None)
            aq.put(None)
            vw.join(timeout=1.0)
            aw.join(timeout=1.0)
            try:
                ff.wait(timeout=3)
            except subprocess.TimeoutExpired:
                ff.kill()
            reader.join(timeout=2)

    def _ffmpeg_reader(self, proc: subprocess.Popen[bytes]) -> None:
        try:
            assert proc.stdout is not None
            while True:
                chunk = proc.stdout.read(188 * 64)
                if not chunk:
                    break
                self.hub.put(chunk)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("360 camera %s: ffmpeg reader stopped: %s", self.config.get("sn"), err)


class LiveServer:
    """Local HTTP server routing /live/<sn>.ts to each camera's LiveSession."""

    def __init__(self, idle_timeout: float = DEFAULT_IDLE_TIMEOUT) -> None:
        self.idle_timeout = idle_timeout
        self.sessions: dict[str, LiveSession] = {}
        self.lock = threading.Lock()
        self.httpd: ThreadingHTTPServer | None = None
        self.port: int | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> int:
        if self.httpd is not None and self.port:
            return self.port
        server = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, fmt: str, *args) -> None:  # noqa: D401
                return

            def do_GET(self) -> None:  # noqa: N802
                path = urlsplit(self.path).path
                if path == "/healthz":
                    body = json.dumps(server.health(), ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if path.startswith("/live/") and path.endswith(".ts"):
                    sn = path[len("/live/"):-len(".ts")]
                    sess = server.get_session(sn)
                    if sess is None:
                        self.send_error(404)
                        return
                    self._serve_stream(sess)
                    return
                self.send_error(404)

            def _serve_stream(self, sess: LiveSession) -> None:
                q, snap = sess.hub.subscribe()
                sess.ensure_started()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp2t")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    if snap:
                        try:
                            self.wfile.write(snap)
                            self.wfile.flush()
                        except (BrokenPipeError, ConnectionResetError, OSError):
                            return
                    while True:
                        try:
                            chunk = q.get(timeout=15)
                        except queue.Empty:
                            continue
                        if chunk is None:
                            break
                        try:
                            self.wfile.write(chunk)
                            self.wfile.flush()
                        except (BrokenPipeError, ConnectionResetError, OSError):
                            break
                finally:
                    sess.hub.unsubscribe(q)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        httpd.daemon_threads = True
        self.httpd = httpd
        self.port = int(httpd.server_address[1])
        self._thread = threading.Thread(target=httpd.serve_forever, name="360-live-http", daemon=True)
        self._thread.start()
        _LOGGER.info("360 live local server listening on http://127.0.0.1:%d", self.port)
        return self.port

    def register(self, sn: str, config: dict[str, str], *, restart: bool = False) -> None:
        with self.lock:
            old = self.sessions.get(sn)
            if old is not None:
                same = all(old.config.get(k) == config.get(k) for k in ("auth_b64", "m2", "product_key", "sn", "uid"))
                if same and not restart:
                    return
                old.stop_now()
            self.sessions[sn] = LiveSession(config, self.idle_timeout)

    def unregister(self, sn: str) -> None:
        with self.lock:
            sess = self.sessions.pop(sn, None)
        if sess is not None:
            sess.stop_now()

    def get_session(self, sn: str) -> LiveSession | None:
        with self.lock:
            return self.sessions.get(sn)

    def url_for(self, sn: str) -> str:
        if not self.port:
            self.start()
        return f"http://127.0.0.1:{self.port}/live/{sn}.ts"

    def health(self) -> dict:
        with self.lock:
            return {
                "ok": True,
                "mode": "on-demand",
                "port": self.port,
                "idle_timeout": self.idle_timeout,
                "sessions": {
                    sn: {
                        "active": s.active,
                        "clients": s.hub.client_count(),
                        "video_frames": s.video_frames,
                        "audio_frames": s.audio_frames,
                        "sessions": s.session_count,
                        "last_error": s.last_error,
                    }
                    for sn, s in self.sessions.items()
                },
            }


# Single process-wide server shared by all config entries.
LIVE_SERVER = LiveServer()


def ensure_server() -> int:
    return LIVE_SERVER.start()
