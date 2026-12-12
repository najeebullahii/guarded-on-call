"""The web side of the hosted agents (Stage 9). Standard library only, so it is tested completely without AWS.

AgentCore Runtime talks to the container over HTTP on port 8080:
- GET /ping answers {"status": "Healthy" or "HealthyBusy", "time_of_last_update": seconds}. HealthyBusy keeps the session
  alive while the pipeline works. The time changes only when the status changes (a time that moves on every ping would
  keep an idle session alive).
- POST /invocations is a WAKE UP and nothing more. The body is read (up to a small limit) and thrown away: it is never
  parsed and never obeyed. The worker then reads the incident itself from the incidents table, as the laptop runner does.
  The answer is immediate; the work runs in the main thread (the deadline of the agents uses SIGALRM, which works only there)."""
import http.server
import json
import threading
import time

PORT = 8080
MAX_BODY = 65536
HEALTHY, BUSY = "Healthy", "HealthyBusy"


class State:
    """What /ping reports, and the one wake up that may wait while the worker is busy."""

    def __init__(self, now=time.time):
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._now = now
        self._pending = False
        self._working = False
        self._status = HEALTHY
        self._changed = int(now())

    def _update(self):
        # The caller holds the lock. The time moves only when the status changes.
        status = BUSY if (self._pending or self._working) else HEALTHY
        if status != self._status:
            self._status = status
            self._changed = int(self._now())

    def request_wake(self):
        """Record a wake up. False when one is already waiting (one is enough: the worker reads the table itself)."""
        with self._lock:
            if self._pending:
                return False
            self._pending = True
            self._update()
        self._wake.set()
        return True

    def begin(self):
        """The worker starts working without a wake up (once, at start)."""
        with self._lock:
            self._working = True
            self._update()

    def take_wake(self, timeout=None):
        """Wait up to `timeout` seconds for a wake up. True when one was taken: the state is then busy until finish()."""
        if not self._wake.wait(timeout):
            return False
        with self._lock:
            self._wake.clear()
            if not self._pending:
                return False
            self._pending = False
            self._working = True
            self._update()
        return True

    def finish(self):
        with self._lock:
            self._working = False
            self._update()

    def ping(self):
        with self._lock:
            return {"status": self._status, "time_of_last_update": self._changed}


def _length(value):
    try:
        return max(int(value), 0)
    except (TypeError, ValueError):
        return 0


def make_handler(state, log=print):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "agents"
        sys_version = ""
        timeout = 30  # an idle connection is dropped

        def _send(self, code, body, close=False):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            if close:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/ping":
                self._send(200, state.ping())
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            length = _length(self.headers.get("Content-Length"))
            if length > MAX_BODY:
                return self._send(413, {"error": "too large"}, close=True)
            if length:
                self.rfile.read(length)  # thrown away on purpose
            if self.path != "/invocations":
                return self._send(404, {"error": "not found"})
            queued = state.request_wake()
            log("wake up received" if queued else "wake up received, one is already waiting")
            self._send(200, {"status": "accepted" if queued else "already waiting"})

        def log_message(self, fmt, *args):
            pass

    return Handler


def start_server(state, port=PORT, host="0.0.0.0", log=print):
    """Serve in a second thread. Returns the server (call shutdown() to stop it)."""
    server = http.server.ThreadingHTTPServer((host, port), make_handler(state, log))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="web", daemon=True).start()
    return server


def run_poller(work, stop, poll_seconds, log=print):
    """Poll mode (ECS): call `work()`, wait `poll_seconds`, repeat until `stop` is set. The wait ends at once on a stop.
    `work()` returns None when nothing waits. A failed round is logged by its type and the next round tries again."""
    while not stop.is_set():
        try:
            outcome = work()
            if outcome is not None:
                log("work done: " + str(outcome))
        except Exception as err:  # noqa: BLE001
            log("poll failed: " + type(err).__name__)
        stop.wait(poll_seconds)


def run_worker(state, work, stop, wait_seconds=5.0, log=print):
    """Run this in the MAIN thread. `work()` takes no argument; it is called once at the start (an incident may already
    wait) and once for each wake up, until `stop` is set. An error in `work` is logged by its type and the loop goes on."""
    state.begin()
    first = True
    while not stop.is_set():
        if not first and not state.take_wake(timeout=wait_seconds):
            continue
        first = False
        try:
            outcome = work()
            log("work done: " + str(outcome))
        except Exception as err:  # noqa: BLE001
            log("work failed: " + type(err).__name__)
        finally:
            state.finish()
