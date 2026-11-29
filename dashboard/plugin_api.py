"""Hermes.Crew dashboard plugin - the board and card JSON, the app script and the acks, served in-process.

Mounted at /api/plugins/crew/ by the dashboard plugin system
(hermes_cli.web_server._mount_plugin_api_routes), behind Hermes's own auth
middleware: every route here needs the dashboard session token (header) or the
OAuth session cookie, exactly like any other /api/ route. There is no HTML page
here: the web dashboard tab (dist/index.js) fetches /app.js with the SDK's
authedFetch and runs it, and the app (the same one the standalone server serves
and Hermes Desktop loads) polls the JSON routes below through the same authedFetch.
Desktop's ctx.rest reaches the same JSON routes; it answers JSON only, so the
/embed/ routes wrap an ack's text and a face's bytes in JSON.

Every JSON document, face and ack is built here, in the Hermes web server
process, by crew's own builders in <plugin>/scripts/crew_graph_serve.py (the same
functions the standalone daemon calls): no daemon has to run, so this works where
there is no systemd (Windows) and is the base a remote backend builds on. Routes
are plain `def`, so FastAPI runs them in its threadpool: board_data and the graph
build read sqlite and session stores and never block the event loop.

What replaces the daemon's own request checks (crew_graph_serve.Handler):
  - Host allowlist (421) and the tailnet-login check: the Hermes server's host-header
    middleware and its auth middleware (session token / OAuth gate) run before any
    route here; there is no second listener to protect.
  - _same_origin on POST /ack: the daemon needs it because a browser sends its ambient
    cookies to any origin. Here a write must carry the dashboard session token header
    (the tab's authedFetch, Desktop's ctx.rest) or the OAuth session, which Hermes's auth
    middleware checks first; a cross-site page cannot set that header. The route also
    takes POST only (GET answers 405), validates the action name, and a refused write
    never reaches the ack file.
"""

from __future__ import annotations

import atexit
import base64
import concurrent.futures
import importlib
import importlib.util
import json
import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
from typing import Any, Callable, Hashable, Literal
from fastapi import APIRouter, Body, HTTPException, Request, Response
from fastapi.responses import JSONResponse

_log = logging.getLogger(__name__)

router = APIRouter()

# crew's scripts sit next to this folder, in the dev tree and in an installed plugins/crew/.
SCRIPTS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")

# A card id, optionally with the .json suffix the card page polls (card/<id>.json).
_CARD_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+(?:\.json)?$")
_ACK_PATH_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
_AVATAR_PATH_RE = re.compile(r"^[a-zA-Z0-9_/-]+\.(?:svg|png)$")

# Headers every response carries (the daemon sent the same three).
_RESPONSE_HEADERS = {
    "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
}

DAEMON_READY_TIMEOUT = 2.5          # seconds to wait for a freshly spawned daemon to accept connections
DAEMON_SPAWN_COOLDOWN = 10.0        # never spawn more than once per this window (a crashing daemon must not fork-bomb)
_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
_spawn_lock = threading.Lock()
_last_spawn = {"at": 0.0, "pid": None}


def _upstream_host_port() -> tuple[str, int]:
    upstream = (globals().get("UPSTREAM") or os.environ.get("CREW_LOCAL_UPSTREAM", "http://127.0.0.1:8799")).rstrip("/")
    parsed = urllib.parse.urlsplit(upstream)
    return (parsed.hostname or "127.0.0.1"), (parsed.port or 8799)


def _daemon_reachable(timeout: float = 0.5) -> bool:
    host, port = _upstream_host_port()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _hermes_home() -> str:
    env = (os.environ.get("HERMES_HOME") or "").strip()
    if env:
        return env
    try:
        from hermes_constants import get_hermes_home
        return str(get_hermes_home())
    except Exception:
        return os.path.expanduser("~/.hermes")


def _serve_script() -> str | None:
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "scripts", "crew_graph_serve.py")
    return path if os.path.isfile(path) else None


def _spawn_daemon(script: str, host: str, port: int) -> int | None:
    home = _hermes_home()
    env = dict(os.environ)
    env["HERMES_HOME"] = home
    env["CREW_GRAPH_BIND"] = host if host != "localhost" else "127.0.0.1"
    env["CREW_GRAPH_PORT"] = str(port)
    log_dir = os.path.join(home, "logs")
    log_fh = None
    try:
        os.makedirs(log_dir, exist_ok=True)
        log_fh = open(os.path.join(log_dir, "crew_graph_serve.log"), "ab")
    except OSError:
        log_fh = None
    sink = log_fh if log_fh is not None else subprocess.DEVNULL
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": sink, "stderr": sink, "env": env,
              "cwd": os.path.dirname(script), "close_fds": True}
    if os.name == "nt":
        kwargs["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0x8)
                                   | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
                                   | getattr(subprocess, "CREATE_NO_WINDOW", 0x8000000))
    else:
        kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen([sys.executable, script], **kwargs)
    finally:
        if log_fh is not None:
            log_fh.close()
    return proc.pid


def _ensure_daemon_running() -> bool:
    """True when the crew_graph_serve daemon answers on UPSTREAM; spawn it first when it does not.

    Only a loopback UPSTREAM is spawned (a remote one is not ours to start). Spawns are serialized
    and rate-limited; after a spawn it waits up to DAEMON_READY_TIMEOUT seconds for the port.
    """
    if _daemon_reachable():
        return True
    host, port = _upstream_host_port()
    if host.lower() not in _LOOPBACK_HOSTS or os.environ.get("CREW_DAEMON_AUTOSPAWN", "1") == "0":
        return False
    with _spawn_lock:
        if _daemon_reachable():
            return True
        now = time.monotonic()
        if now - _last_spawn["at"] >= DAEMON_SPAWN_COOLDOWN:
            script = _serve_script()
            if not script:
                return False
            try:
                _last_spawn["pid"] = _spawn_daemon(script, host, port)
            except OSError:
                return False
            _last_spawn["at"] = now
        deadline = time.monotonic() + DAEMON_READY_TIMEOUT
        while time.monotonic() < deadline:
            if _daemon_reachable(timeout=0.25):
                return True
            time.sleep(0.1)
        return _daemon_reachable()


_crew_lock = threading.Lock()
_crew_mod = None
_crew_stamp = ()                 # _script_mtimes() when _crew_mod was loaded
_crew_loaded_before = []         # the module a failed reload falls back to

# Repeated identical reads (the board and the card being watched, polled by Desktop and every dashboard
# tab) are served from a 4-state Singleflight SWR cache (EMPTY, COMPUTING_COLD, FRESH, STALE_REFRESHING)
# backed by a bounded 2-worker ThreadPoolExecutor. One build serves a concurrent wave, stale reads within
# _CACHE_MAX_STALE_S return within the 2.0 s soft deadline without piling workers (no-replacement-while-running),
# unrelated key refreshes prune only entries older than _CACHE_MAX_STALE_S, and cold stalls fail closed at 10.0 s (504).
_CACHE_TTL_SECONDS = 3.0
_CACHE_SWR_SOFT_DEADLINE_S = 2.0
_CACHE_COLD_TIMEOUT_S = 10.0
_CACHE_MAX_STALE_S = 30.0
# /healthz answers for the board it just read: a cached one could report health the plugin no longer has,
# so it is the one GET that always builds.
_UNCACHED_PATHS = ("/healthz",)
_COLD_TIMEOUT_RESPONSE = (504, b'{"error":"crew_board_timeout"}', "application/json")
_cache_monotonic = time.monotonic

CacheState = Literal["EMPTY", "COMPUTING_COLD", "FRESH", "STALE_REFRESHING"]
BuiltAnswer = tuple[int, bytes, str]


def _copy_built(built: tuple[int, bytes | str, str]) -> BuiltAnswer:
    status, content, content_type = built
    raw = content.encode("utf-8") if isinstance(content, str) else bytes(content)
    return int(status), raw, str(content_type)


def _render_answer(make) -> BuiltAnswer:
    """(status, content bytes, content type) from one builder call."""
    crew = _crew()
    with crew.CG.read_session():   # handles live for this render only
        status, body, content_type = make(crew)
    return _copy_built((status, body, content_type))


class _RenderCacheEntry:
    def __init__(self, key: Hashable) -> None:
        self.key = key
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.state: CacheState = "EMPTY"
        self.gen: int = 0
        self.ts: float = 0.0
        self.value: BuiltAnswer | None = None
        self.in_flight: concurrent.futures.Future | None = None
        self.cancel_event: threading.Event = threading.Event()
        self.outcome_gen: int = 0
        self.outcome_result: BuiltAnswer | None = None
        self.outcome_error: BaseException | None = None


class CrewRenderSWRCache:
    """4-state Singleflight SWR cache with bounded 2-worker executor and no-replacement-while-running."""

    def __init__(self, max_workers: int = 2) -> None:
        self._max_workers = max_workers
        self._guard = threading.Lock()
        self._entries: dict[Hashable, _RenderCacheEntry] = {}
        self._executor: concurrent.futures.ThreadPoolExecutor | None = concurrent.futures.ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="crew-render-cache",
        )

    def _get_executor(self) -> concurrent.futures.ThreadPoolExecutor:
        with self._guard:
            if self._executor is None or getattr(self._executor, "_shutdown", False):
                self._executor = concurrent.futures.ThreadPoolExecutor(
                    max_workers=self._max_workers,
                    thread_name_prefix="crew-render-cache",
                )
            return self._executor

    def _get_entry(self, key: Hashable) -> _RenderCacheEntry:
        with self._guard:
            entry = self._entries.get(key)
            if entry is None:
                entry = _RenderCacheEntry(key)
                self._entries[key] = entry
            return entry

    def _prune_expired(self, now: float, keep_key: Hashable) -> None:
        max_stale = float(_CACHE_MAX_STALE_S)
        with self._guard:
            candidates = [(k, e) for k, e in self._entries.items() if k != keep_key]
        stale_keys: list[Hashable] = []
        for k, entry in candidates:
            if entry.in_flight is not None:
                continue
            if entry.lock.acquire(blocking=False):
                try:
                    if entry.in_flight is None and entry.state != "COMPUTING_COLD":
                        if entry.value is None or (now - entry.ts) > max_stale:
                            entry.state = "EMPTY"
                            entry.value = None
                            entry.ts = 0.0
                            stale_keys.append(k)
                finally:
                    entry.lock.release()
        if stale_keys:
            with self._guard:
                for k in stale_keys:
                    cur = self._entries.get(k)
                    if cur is not None and cur.in_flight is None and cur.value is None and cur.state == "EMPTY":
                        self._entries.pop(k, None)

    def _run_worker(
        self,
        entry: _RenderCacheEntry,
        run_gen: int,
        cancel_event: threading.Event,
        make: Callable,
    ) -> None:
        try:
            if cancel_event.is_set():
                return
            built = _render_answer(make)
            now_after = _cache_monotonic()
            prune = False
            with entry.lock:
                entry.outcome_gen = run_gen
                entry.outcome_result = built
                entry.outcome_error = None
                if entry.gen == run_gen and not cancel_event.is_set():
                    if 200 <= built[0] < 300:
                        entry.value = built
                        entry.ts = now_after
                        entry.state = "FRESH"
                        prune = True
                    elif entry.value is not None:
                        # Non-2xx on stale refresh: retain prior clean value without resetting ts.
                        entry.state = "FRESH"
                    else:
                        entry.state = "EMPTY"
                        entry.value = None
                        entry.ts = 0.0
            if prune:
                self._prune_expired(now_after, entry.key)
        except Exception as exc:  # noqa: BLE001 - captured onto entry outcome for cold callers or retained stale
            with entry.lock:
                entry.outcome_gen = run_gen
                entry.outcome_error = exc
                entry.outcome_result = None
                if entry.gen == run_gen and not cancel_event.is_set():
                    if entry.value is not None:
                        # Exception on stale refresh: retain prior clean value without resetting ts.
                        entry.state = "FRESH"
                    else:
                        entry.state = "EMPTY"
                        entry.value = None
                        entry.ts = 0.0
        finally:
            with entry.lock:
                entry.in_flight = None
                entry.cond.notify_all()

    def get_or_compute(self, key: Hashable, make: Callable, *, ttl_s: float) -> BuiltAnswer:
        entry = self._get_entry(key)
        cold_deadline = _cache_monotonic() + float(_CACHE_COLD_TIMEOUT_S)
        max_stale = float(_CACHE_MAX_STALE_S)
        soft_deadline = float(_CACHE_SWR_SOFT_DEADLINE_S)

        while True:
            with entry.lock:
                now = _cache_monotonic()
                age = (now - entry.ts) if entry.value is not None else float("inf")

                if entry.state == "FRESH" and entry.value is not None and age <= ttl_s:
                    return _copy_built(entry.value)

                if entry.value is not None and age > max_stale:
                    # Evict entries past MAX_STALE_S so they are never served stale.
                    entry.value = None
                    entry.ts = 0.0
                    entry.state = "EMPTY"
                    entry.gen += 1
                    entry.cancel_event.set()
                    if entry.in_flight is not None and entry.in_flight.cancel():
                        entry.in_flight = None

                if entry.value is not None:
                    # Stale hit (ttl_s < age <= max_stale): spawn at most 1 background refresh worker.
                    stale_snapshot = _copy_built(entry.value)
                    if entry.in_flight is None:
                        entry.state = "STALE_REFRESHING"
                        entry.gen += 1
                        run_gen = entry.gen
                        entry.cancel_event = threading.Event()
                        fut = self._get_executor().submit(
                            self._run_worker, entry, run_gen, entry.cancel_event, make
                        )
                        entry.in_flight = fut
                    elif entry.state == "FRESH":
                        entry.state = "STALE_REFRESHING"

                    soft_end = time.monotonic() + soft_deadline
                    while entry.state == "STALE_REFRESHING":
                        rem = soft_end - time.monotonic()
                        if rem <= 0:
                            break
                        entry.cond.wait(timeout=rem)

                    if entry.state == "FRESH" and entry.value is not None:
                        return _copy_built(entry.value)
                    return stale_snapshot

                # Cold miss: enforce strict no-replacement-while-running before spawning.
                while entry.in_flight is not None and entry.state != "COMPUTING_COLD" and entry.value is None:
                    rem = cold_deadline - _cache_monotonic()
                    if rem <= 0:
                        return _copy_built(_COLD_TIMEOUT_RESPONSE)
                    entry.cond.wait(timeout=min(rem, 0.25))

                if entry.value is not None:
                    continue

                if entry.state == "COMPUTING_COLD":
                    wait_gen = entry.gen
                else:
                    entry.state = "COMPUTING_COLD"
                    entry.gen += 1
                    wait_gen = entry.gen
                    entry.cancel_event = threading.Event()
                    fut = self._get_executor().submit(
                        self._run_worker, entry, wait_gen, entry.cancel_event, make
                    )
                    entry.in_flight = fut

                while (
                    entry.outcome_gen != wait_gen
                    and (entry.gen == wait_gen and entry.state == "COMPUTING_COLD" or entry.in_flight is not None)
                ):
                    rem = cold_deadline - _cache_monotonic()
                    if rem <= 0:
                        if entry.gen == wait_gen:
                            entry.gen += 1
                            entry.state = "EMPTY"
                            entry.value = None
                            entry.ts = 0.0
                            entry.cancel_event.set()
                            if entry.in_flight is not None and entry.in_flight.cancel():
                                entry.in_flight = None
                            entry.cond.notify_all()
                        return _copy_built(_COLD_TIMEOUT_RESPONSE)
                    entry.cond.wait(timeout=min(rem, 0.25))

                if entry.outcome_gen == wait_gen:
                    if entry.outcome_error is not None:
                        raise entry.outcome_error
                    if entry.outcome_result is not None:
                        return _copy_built(entry.outcome_result)

                if _cache_monotonic() >= cold_deadline:
                    return _copy_built(_COLD_TIMEOUT_RESPONSE)

    def invalidate(self) -> int:
        with self._guard:
            entries = list(self._entries.values())
        count = 0
        for entry in entries:
            with entry.lock:
                entry.gen += 1
                entry.state = "EMPTY"
                entry.value = None
                entry.ts = 0.0
                entry.cancel_event.set()
                if entry.in_flight is not None and entry.in_flight.cancel():
                    entry.in_flight = None
                entry.cond.notify_all()
                count += 1
        return count

    def reset(self) -> None:
        self.invalidate()
        with self._guard:
            idle = [k for k, e in self._entries.items() if e.in_flight is None]
            for k in idle:
                self._entries.pop(k, None)

    def shutdown(self, wait: bool = True, timeout_s: float = 5.0) -> None:
        with self._guard:
            entries = list(self._entries.values())
            self._entries.clear()
            executor = self._executor
            self._executor = None

        running: list[concurrent.futures.Future] = []
        for entry in entries:
            with entry.lock:
                entry.gen += 1
                entry.state = "EMPTY"
                entry.value = None
                entry.ts = 0.0
                entry.cancel_event.set()
                if entry.in_flight is not None:
                    if not entry.in_flight.cancel():
                        running.append(entry.in_flight)
                    entry.in_flight = None
                entry.cond.notify_all()

        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)
        if wait and running:
            concurrent.futures.wait(running, timeout=timeout_s)

    def inspect_entry(self, key: Hashable) -> dict[str, Any]:
        with self._guard:
            entry = self._entries.get(key)
        if entry is None:
            return {
                "exists": False,
                "state": "EMPTY",
                "gen": 0,
                "ts": 0.0,
                "age_s": None,
                "has_value": False,
                "value": None,
                "in_flight": None,
            }
        with entry.lock:
            now = _cache_monotonic()
            return {
                "exists": True,
                "state": entry.state,
                "gen": entry.gen,
                "ts": entry.ts,
                "age_s": (now - entry.ts) if entry.value is not None else None,
                "has_value": entry.value is not None,
                "value": _copy_built(entry.value) if entry.value is not None else None,
                "in_flight": entry.in_flight,
            }

    def seed_entry(self, key: Hashable, built: tuple[int, bytes | str, str], age_s: float = 0.0) -> None:
        entry = self._get_entry(key)
        with entry.lock:
            entry.gen += 1
            entry.cancel_event.set()
            if entry.in_flight is not None and entry.in_flight.cancel():
                entry.in_flight = None
            entry.value = _copy_built(built)
            entry.ts = _cache_monotonic() - float(age_s)
            entry.state = "FRESH"
            entry.cond.notify_all()

    def size(self) -> int:
        with self._guard:
            entries = list(self._entries.values())
        count = 0
        for entry in entries:
            with entry.lock:
                if entry.value is not None or entry.in_flight is not None or entry.state != "EMPTY":
                    count += 1
        return count


_RENDER_CACHE = CrewRenderSWRCache(max_workers=2)


def _invalidate() -> None:
    """Drop every cached read after a write, and disown builds already in flight: a render that
    started before the write and finishes after it never publishes the pre-write board."""
    _RENDER_CACHE.invalidate()


def shutdown_render_cache(wait: bool = True, timeout_s: float = 5.0) -> None:
    """Cancel queued renders and optionally wait up to timeout_s for running renders to finish."""
    _RENDER_CACHE.shutdown(wait=wait, timeout_s=timeout_s)


def reset_render_cache() -> None:
    """Clear cached render entries for test isolation while keeping the executor usable."""
    _RENDER_CACHE.reset()


def inspect_render_cache_entry(key: Hashable) -> dict[str, Any]:
    """Narrow test seam returning a defensive snapshot of one cache key's state."""
    return _RENDER_CACHE.inspect_entry(key)


def seed_render_cache_entry_for_test(
    key: Hashable,
    built: tuple[int, bytes | str, str],
    age_s: float = 0.0,
) -> None:
    """Narrow test seam seeding a cached response at a controlled monotonic age."""
    _RENDER_CACHE.seed_entry(key, built, age_s=age_s)


def render_cache_size() -> int:
    """Narrow test seam reporting the number of active cached entries."""
    return _RENDER_CACHE.size()


atexit.register(lambda: shutdown_render_cache(wait=False))


def _board_identity() -> str:
    """The board this answer would be built from, so a cached answer can never outlive a switch to another
    one (a second HERMES_HOME in the same process still gets its own keys)."""
    try:
        _crew()                                # loads scripts/ onto sys.path
        return importlib.import_module("crew_card").kanban_db() or ""
    except Exception:
        return ""


def _build(request: Request, make, embed: str | None) -> BuiltAnswer:
    """This GET's answer from the 4-state SWR cache; writes (acks) and /healthz always build fresh."""
    key = (request.method, request.url.path, request.url.query, embed or "", _board_identity())
    cacheable = request.method == "GET" and not request.url.path.rstrip("/").endswith(_UNCACHED_PATHS)
    ttl = float(_CACHE_TTL_SECONDS) if cacheable else 0.0
    if ttl <= 0.0:
        built = _render_answer(make)
        if request.method != "GET":
            # A write (ack, card action) changes the board: drop the reads so the next poll shows it,
            # instead of serving the pre-write answer for the rest of the TTL.
            _invalidate()
        return built
    return _RENDER_CACHE.get_or_compute(key, make, ttl_s=ttl)


def _script_mtimes():
    """The modified-time stamps of the two scripts the in-process render is built from."""
    stamps = []
    for name in ("crew_graph_serve.py", "crew_graph.py"):
        try:
            stamps.append(os.stat(os.path.join(SCRIPTS_DIR, name)).st_mtime_ns)
        except OSError:
            stamps.append(0)
    return tuple(stamps)


def _crew():
    """crew_graph_serve, loaded from this plugin's own scripts/ (never from a path on sys.path), and loaded again when
    crew_graph_serve.py or crew_graph.py changed on disk, so a cutover takes effect in this long-lived process (the
    Hermes dashboard) without restarting it. A reload drops the cached reads: they were built by the old code.

    It resolves HERMES_HOME and the kanban board through crew_card.kanban_db(), the one resolver, in this process's
    environment: where hermes_cli is importable (it is, inside the Hermes web server) that is Hermes's own
    kanban_db_path(), the same file the daemon's bare-interpreter fallback mirrors."""
    global _crew_mod, _crew_stamp
    with _crew_lock:
        stamp = _script_mtimes()
        if _crew_mod is not None and stamp != _crew_stamp:
            previous, _crew_mod = _crew_mod, None
            sys.modules.pop("crew_graph_serve", None)
            _crew_loaded_before.append(previous)
            _invalidate()
        if _crew_mod is None:
            path = os.path.join(SCRIPTS_DIR, "crew_graph_serve.py")
            loaded = sys.modules.get("crew_graph_serve")
            if loaded is not None and os.path.abspath(getattr(loaded, "__file__", "")) == os.path.abspath(path):
                _crew_mod = loaded
            else:
                if SCRIPTS_DIR not in sys.path:
                    sys.path.insert(0, SCRIPTS_DIR)   # crew_graph imports crew_card / crew_result by bare name
                spec = importlib.util.spec_from_file_location("crew_graph_serve", path)
                mod = importlib.util.module_from_spec(spec)
                sys.modules["crew_graph_serve"] = mod
                try:
                    spec.loader.exec_module(mod)
                except BaseException:
                    sys.modules.pop("crew_graph_serve", None)
                    if _crew_loaded_before:   # keep serving the last good module rather than failing every read
                        _crew_mod = _crew_loaded_before.pop()
                        sys.modules["crew_graph_serve"] = _crew_mod
                        _crew_stamp = stamp
                        return _crew_mod
                    raise
                _crew_mod = mod
            _crew_stamp = stamp
            del _crew_loaded_before[:]
        return _crew_mod


def _text_envelope(status: int, content: bytes) -> Response:
    """An ack's plain-text answer as JSON, with its status inside: ctx.rest throws on a non-2xx, and a 409
    ("only a row on the list is cleared") is an answer the page shows, not a transport failure."""
    return Response(content=json.dumps({"ok": 200 <= status < 300, "status": status,
                                        "text": content.decode("utf-8", errors="replace")}),
                    status_code=200, media_type="application/json")


def _render(request: Request, make, embed: str | None = None) -> Response:
    """Build one response in-process. make(crew) -> (status, body, content type) calls crew's builders.

    embed (the /embed/ routes only): "asset" returns {data_url}, "text" {ok, status, text}; a non-200 passes
    through unchanged for both modes but "text". An exception is a 500 with the detail in the server log only
    (for "text", a 500 inside the envelope): there is no second path to fall back to."""
    try:
        status, content, content_type = _build(request, make, embed)
        if status >= 400 and embed != "text":   # an error answer passes through as built (as the daemon's did)
            return Response(content=content, status_code=status, media_type=content_type)
        if embed == "asset" and status == 200:
            mime = content_type.split(";")[0].strip()
            data_url = f"data:{mime};base64," + base64.b64encode(content).decode("ascii")
            return Response(content=json.dumps({"data_url": data_url}), status_code=200,
                            headers={"Cache-Control": "no-store"}, media_type="application/json")
        if embed == "text":
            return _text_envelope(status, content)
        return Response(content=content, status_code=status, headers=dict(_RESPONSE_HEADERS), media_type=content_type)
    except Exception:
        _log.exception("crew dashboard: building %s failed", request.url.path)
        if embed == "text":
            return _text_envelope(500, b"crew could not build this answer; see the Hermes server log\n")
        return Response(content="crew could not build this answer; see the Hermes server log\n", status_code=500,
                        media_type="text/plain")


def _flag(request: Request, name: str) -> bool:
    return request.query_params.get(name) == "1"


def _board_json(request: Request):
    show_all, older = _flag(request, "all"), _flag(request, "older")
    return lambda crew: (200, crew.board_json(show_all, older), "application/json")


def _card(card_id: str):
    return lambda crew: crew.card_response(card_id)


def _app_js(crew):
    js = crew.app_js()
    if js is None:
        return 404, "not found\n", "text/plain; charset=utf-8"
    return 200, js, "text/javascript; charset=utf-8"


def _avatar(avatar_path: str):
    def make(crew):
        m = crew.FACE_RX.match("/avatars/" + avatar_path)
        svg = crew.face_svg(m.group(1)) if m else None
        if svg is None:
            return 404, "not found\n", "text/plain; charset=utf-8"
        return 200, svg, "image/svg+xml"
    return make


def _ack(action: str, undo: bool):
    def make(crew):
        code, text = crew.ack_all(undo=undo) if action == "all" else crew.ack_card(action, undo=undo)
        return code, text, "text/plain; charset=utf-8"
    return make


def _health(crew):
    try:
        board = crew.board_data()
        body = "ok crew board cards=%s live=%s\n" % (board.get("cards"), board.get("live"))
    except Exception:
        _log.exception("crew dashboard: health could not read the board")
        body = "ok crew board (no data; see the Hermes server log)\n"
    return 200, body, "text/plain; charset=utf-8"


# The app: the one script the web dashboard tab (dist/index.js) fetches with authedFetch and runs. The same file the
# standalone server serves at /app.js; it draws the board and the card page and polls the JSON routes below.
@router.get("/app.js")
def get_app_js(request: Request):
    return _render(request, _app_js)


@router.get("/board.json")
def get_board_json(request: Request):
    return _render(request, _board_json(request))


@router.get("/card/{card_id}")
def get_card(card_id: str, request: Request):
    if not _CARD_ID_RE.match(card_id):
        raise HTTPException(status_code=400, detail="Invalid card ID format")
    return _render(request, _card(card_id))


@router.post("/ack/{action}")
def post_ack(action: str, request: Request):
    if not _ACK_PATH_RE.match(action):
        raise HTTPException(status_code=400, detail="Invalid ack target format")
    return _render(request, _ack(action, _flag(request, "undo")))


@router.get("/avatars/{avatar_path:path}")
def get_avatars(avatar_path: str, request: Request):
    if ".." in avatar_path or not _AVATAR_PATH_RE.match(avatar_path):
        raise HTTPException(status_code=400, detail="Invalid avatar asset path")
    return _render(request, _avatar(avatar_path))


@router.get("/healthz")
def get_healthz(request: Request):
    return _render(request, _health)


# --- Hermes Desktop (desktop/plugin.js): ctx.rest answers JSON only, so a face comes as a data URL and an ack's
# plain-text answer rides in an envelope. Ids and names are validated exactly like the routes above.
@router.get("/embed/avatar/{avatar_path:path}")
def get_embed_avatar(avatar_path: str, request: Request):
    if ".." in avatar_path or not _AVATAR_PATH_RE.match(avatar_path):
        raise HTTPException(status_code=400, detail="Invalid avatar asset path")
    return _render(request, _avatar(avatar_path), embed="asset")


@router.post("/embed/ack/{action}")
def post_embed_ack(action: str, request: Request):
    if not _ACK_PATH_RE.match(action):
        raise HTTPException(status_code=400, detail="Invalid ack target format")
    return _render(request, _ack(action, _flag(request, "undo")), embed="text")


# --- Hermes Desktop buttons: one POST per command, the same function the slash command calls, {ok, text} back.
# The names are allowlisted here and again in the UI (ui/src/components/ActionBar.tsx). A write needs the dashboard
# session header like every route above; Stop also needs {"confirm": true} in the body, so a stray POST cannot park a
# card. The slash commands write no card event of their own (the proof answer writes its own proof_confirm), so
# neither does this route.
_ACTION_NAMES = ("unstuck", "retry", "proof", "stop")


def _action_error(status: int, text: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"ok": False, "text": text}, headers=dict(_RESPONSE_HEADERS))


def _run_action(name: str, card: str, mode: str) -> tuple[bool, str]:
    """(ok, text) of one command, from crew's own scripts (loaded by _crew() onto sys.path)."""
    _crew()
    crew_card = importlib.import_module("crew_card")
    if name == "unstuck":                       # _cmd_unstuck: crew_card.unstuck_card(card)[1]
        return crew_card.unstuck_card(card)
    if name == "proof":                         # _cmd_proof: crew_card.owner_proof_answer(card, brave=...)
        text = crew_card.owner_proof_answer(card, brave=(mode == "brave"))
        return text.startswith("confirmed proof"), text
    if name == "retry":                         # crew_card cmd_retry: retry_card with its defaults, owner profile
        prof = crew_card.owner_profile()
        res = crew_card.retry_card(card, profile=prof if prof != "default" else None)
        return bool(res["ok"]), crew_card.retry_text(res)
    crew_stop = importlib.import_module("crew_stop")   # _cmd_maintenance("stop", card): crew_stop.py <card>
    try:
        code, text = crew_stop.run([card])
    except SystemExit as exc:                    # crew_stop calls sys.exit(main()): the code is not an error message
        _log.warning("crew dashboard: stop refused for %s (exit %s)", card, getattr(exc, "code", None))
        return False, "stop refused - see the dashboard log"
    return code == 0, text


@router.post("/action/{name}")
def post_action(name: str, body: dict | None = Body(default=None)):
    body = body if isinstance(body, dict) else {}
    if name not in _ACTION_NAMES:
        return _action_error(400, "unknown action")
    card = body.get("card")
    if not isinstance(card, str) or not _ACK_PATH_RE.match(card):
        return _action_error(400, "Invalid card ID format")
    mode = body.get("mode", "yes")
    if name == "proof" and mode not in ("yes", "brave"):
        return _action_error(400, "proof mode is yes or brave")
    if name == "stop" and body.get("confirm") is not True:
        return _action_error(400, "stop parks the card and kills its run: send confirm true")
    try:
        ok, text = _run_action(name, card, mode)
    except Exception as exc:  # noqa: BLE001 - a button press must answer, never hang the page
        _log.exception("crew dashboard: action %s on %s failed", name, card)
        return JSONResponse(content={"ok": False, "text": "%s failed - see the dashboard log" % name}, headers=dict(_RESPONSE_HEADERS))
    _invalidate()                   # these actions move or rewrite cards: the next poll must not be cached
    return JSONResponse(content={"ok": bool(ok), "text": str(text)}, headers=dict(_RESPONSE_HEADERS))
