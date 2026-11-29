"""dashboard/plugin_api.py's 4-state Singleflight SWR render cache.

The board and card routes are polled every 2-5 s by Hermes Desktop and every dashboard tab, and each
miss rebuilds the whole graph: 64 queries for a board render and 108-118 for one card graph. Those
rebuilds are CPU-bound Python sharing one GIL, so one build must serve a whole wave (12 concurrent
readers cause one build), stale entries within MAX_STALE_S return within the 2.0 s SWR soft deadline
without piling workers (max_concurrent_workers_per_key == 1), unrelated key refreshes never purge
valid stale entries <= MAX_STALE_S, and cold stalls fail closed at 10.0 s with HTTP 504.
"""
import contextlib
import os
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
CREW_ROOT = os.path.dirname(HERE)
for p in (HERE, CREW_ROOT, os.path.join(CREW_ROOT, "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

from dashboard import plugin_api as api  # noqa: E402

BOARD = "/api/plugins/crew/board.json"
CARD = "/api/plugins/crew/card/t_abc.json"
CREW = types.SimpleNamespace(CG=types.SimpleNamespace(read_session=contextlib.nullcontext))   # stands in for crew_graph_serve


class _URL:
    def __init__(self, path, query=""):
        self.path, self.query = path, query


class _Request:
    def __init__(self, path, query="", method="GET", query_params=None):
        self.method = method
        self.url = _URL(path, query)
        self.query_params = query_params or {}


def _payload(status=200, body='{"ok":true}', ctype="application/json"):
    def make(crew):
        assert crew is CREW, "make must receive the loaded crew module"
        return status, body, ctype
    return make


class RenderCacheTests(unittest.TestCase):
    def setUp(self):
        api.reset_render_cache()
        self._crew = patch.object(api, "_crew", return_value=CREW)
        self._crew.start()
        self.addCleanup(self._crew.stop)
        self.addCleanup(api.reset_render_cache)

    def _counting(self, status=200):
        calls = []

        def make(crew):
            calls.append(crew)
            return status, '{"n":%d}' % len(calls), "application/json"
        return make, calls

    def test_repeated_get_builds_once_and_serves_the_same_bytes(self):
        make, calls = self._counting()
        req = _Request(BOARD)
        answers = [api._build(req, make, None) for _ in range(5)]
        self.assertEqual(len(calls), 1, "a cached read must not rebuild")
        self.assertEqual(len({a[1] for a in answers}), 1, "every reader sees one payload")
        self.assertEqual(answers[0][0], 200)

    def test_a_concurrent_wave_builds_once(self):
        make, calls = self._counting()
        req = _Request(CARD)
        out = []
        lock = threading.Lock()

        def reader():
            st, content, _ = api._build(req, make, None)
            with lock:
                out.append((st, content))

        threads = [threading.Thread(target=reader) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(len(out), 12)
        self.assertEqual(len(calls), 1, "12 concurrent readers, one graph build")
        self.assertEqual(len({c for _, c in out}), 1)

    def test_post_is_never_cached(self):
        make, calls = self._counting()
        req = _Request("/api/plugins/crew/ack/all", method="POST")
        for _ in range(3):
            api._build(req, make, None)
        self.assertEqual(len(calls), 3, "a write must always build")

    def test_a_write_drops_the_cached_reads(self):
        get_make, get_calls = self._counting()
        board = _Request(BOARD)
        api._build(board, get_make, None)
        api._build(board, get_make, None)
        self.assertEqual(len(get_calls), 1, "precondition: the read is cached")

        ack_make = lambda crew: (200, "ok", "text/plain")  # noqa: E731 - one-line builder for the write
        api._build(_Request("/api/plugins/crew/ack/all", method="POST"), ack_make, None)
        api._build(board, get_make, None)
        self.assertEqual(len(get_calls), 2, "the board must be rebuilt after a write, not served stale")

    def test_an_action_write_drops_the_cached_reads(self):
        get_make, get_calls = self._counting()
        board = _Request(BOARD)
        api._build(board, get_make, None)
        self.assertEqual(len(get_calls), 1, "precondition: the read is cached")

        with patch.object(api, "_run_action", return_value=(True, "ok")):
            api.post_action("unstuck", {"card": "t_abc"})
        api._build(board, get_make, None)
        self.assertEqual(len(get_calls), 2, "an /action/ write changes the board too: it must drop the reads")

    def test_a_refresh_does_not_publish_across_a_write(self):
        req = _Request(BOARD)
        key = (req.method, req.url.path, req.url.query, "", api._board_identity())
        started, release = threading.Event(), threading.Event()

        def slow_make(crew):
            started.set()
            release.wait(10)
            return 200, '{"stale":true}', "application/json"

        refresher = threading.Thread(target=lambda: api._build(req, slow_make, None))
        refresher.start()
        self.assertTrue(started.wait(10), "the refresh must start building")
        api._invalidate()                      # a write lands while the read is being built
        release.set()
        refresher.join(timeout=10)

        snap = api.inspect_render_cache_entry(key)
        self.assertEqual(snap["state"], "EMPTY", "a value built before a write must not be published after it")
        self.assertFalse(snap["has_value"])

    def test_expired_entries_are_pruned(self):
        for i in range(50):
            api.seed_render_cache_entry_for_test(
                ("GET", "/api/plugins/crew/card/t_%d.json" % i, "", "", ""),
                (200, b"old", "application/json"),
                age_s=35.0,
            )
        make, _ = self._counting()
        api._build(_Request(BOARD), make, None)
        self.assertLessEqual(
            api.render_cache_size(),
            1,
            "entries older than MAX_STALE_S must not accumulate for the life of the process",
        )

    def test_a_failed_build_caches_nothing_and_leaves_the_key_lock_free(self):
        req = _Request(BOARD)
        key = (req.method, req.url.path, req.url.query, "", api._board_identity())

        def boom(crew):
            raise RuntimeError("render failed")

        with self.assertRaises(RuntimeError):
            api._build(req, boom, None)
        snap = api.inspect_render_cache_entry(key)
        self.assertEqual(snap["state"], "EMPTY")
        self.assertFalse(snap["has_value"])
        self.assertIsNone(snap["in_flight"], "a failed build must not wedge the route")

        make, calls = self._counting()
        self.assertEqual(api._build(req, make, None)[1], b'{"n":1}', "the next reader builds normally")
        self.assertEqual(len(calls), 1)

    def test_a_switch_to_another_board_is_not_served_from_the_cache(self):
        make, calls = self._counting()
        req = _Request(BOARD)
        for db in (os.path.join("board-a", "kanban.db"), os.path.join("board-b", "kanban.db")):
            with patch.object(api, "_board_identity", return_value=db):
                api._build(req, make, None)
        self.assertEqual(len(calls), 2, "another board's answer must never be served")

    def test_healthz_always_builds(self):
        api.reset_render_cache()
        counts = []

        def board_data():
            counts.append(1)
            return {"cards": 0, "live": 0}

        def _health(crew):
            board = board_data()
            return 200, "ok crew board cards=%s\n" % board["cards"], "text/plain; charset=utf-8"

        req = _Request("/api/plugins/crew/healthz")
        for _ in range(3):
            api._build(req, _health, None)
        self.assertEqual(len(counts), 3, "a health check must read the board every time, never a cached answer")

    def test_error_answers_are_not_cached(self):
        make, calls = self._counting(status=404)
        req = _Request(CARD)
        for _ in range(3):
            self.assertEqual(api._build(req, make, None)[0], 404)
        self.assertEqual(len(calls), 3, "an error must be retried, not remembered")

    def test_query_and_path_are_separate_keys(self):
        make, calls = self._counting()
        api._build(_Request(BOARD), make, None)
        api._build(_Request(BOARD, query="all=1"), make, None)
        api._build(_Request(CARD), make, None)
        self.assertEqual(len(calls), 3)

    def test_an_expired_entry_is_served_while_one_refresher_rebuilds(self):
        req = _Request(BOARD)
        key = (req.method, req.url.path, req.url.query, "", api._board_identity())
        api.seed_render_cache_entry_for_test(key, (200, b"old", "application/json"), age_s=5.0)
        release = threading.Event()
        started = threading.Event()
        builds = []

        def slow_make(crew):
            builds.append(1)
            started.set()
            release.wait(10)
            return 200, '{"fresh":true}', "application/json"

        refresher = threading.Thread(target=lambda: api._build(req, slow_make, None))
        refresher.start()
        self.assertTrue(started.wait(10), "the refresher must start building")

        t0 = time.monotonic()
        st, content, _ = api._build(req, slow_make, None)
        waited = time.monotonic() - t0
        self.assertLess(waited, 2.35, "a reader must return within the 2.0s SWR soft deadline")
        self.assertEqual((st, content), (200, b"old"), "the stale value is served")
        self.assertEqual(len(builds), 1, "no second build was started")

        fut = api.inspect_render_cache_entry(key)["in_flight"]
        release.set()
        refresher.join(timeout=10)
        if fut is not None:
            fut.result(timeout=10)
        self.assertEqual(api._build(req, slow_make, None)[1], b'{"fresh":true}')

    # --- Task 2.2: 4-state SWR, soft deadline, cold 504, non-2xx/exception retention, MAX_STALE_S, invalidation, shutdown ---

    def test_unrelated_key_refresh_does_not_purge_expired_board_within_max_stale(self):
        board_req = _Request(BOARD)
        card_req = _Request(CARD)
        board_key = (board_req.method, board_req.url.path, board_req.url.query, "", api._board_identity())
        api.seed_render_cache_entry_for_test(board_key, (200, b'{"board":1}', "application/json"), age_s=5.0)

        card_make, card_calls = self._counting()
        st, body, _ = api._build(card_req, card_make, None)
        self.assertEqual((st, body), (200, b'{"n":1}'))
        self.assertEqual(len(card_calls), 1)

        snap = api.inspect_render_cache_entry(board_key)
        self.assertTrue(snap["has_value"], "card refresh must not evict an expired board entry within MAX_STALE_S")
        self.assertEqual(snap["value"], (200, b'{"board":1}', "application/json"))
        self.assertEqual(api.render_cache_size(), 2)

    def test_slow_stale_burst_returns_prior_payload_under_soft_deadline_with_single_worker(self):
        req = _Request(BOARD)
        key = (req.method, req.url.path, req.url.query, "", api._board_identity())
        api.seed_render_cache_entry_for_test(key, (200, b'{"prior":true}', "application/json"), age_s=5.0)

        started = threading.Event()
        release = threading.Event()
        active_lock = threading.Lock()
        active = 0
        max_active = 0
        builds = []

        def slow_make(crew):
            nonlocal active, max_active
            with active_lock:
                active += 1
                max_active = max(max_active, active)
                builds.append(1)
            started.set()
            try:
                release.wait(10)
                return 200, '{"refreshed":true}', "application/json"
            finally:
                with active_lock:
                    active -= 1

        results = []
        latencies = []
        res_lock = threading.Lock()

        def caller():
            t0 = time.perf_counter()
            ans = api._build(req, slow_make, None)
            dt = time.perf_counter() - t0
            with res_lock:
                results.append(ans)
                latencies.append(dt)

        threads = [threading.Thread(target=caller) for _ in range(8)]
        for t in threads:
            t.start()
        self.assertTrue(started.wait(5), "background refresh must start")
        for t in threads:
            t.join(timeout=5)

        self.assertEqual(len(results), 8)
        self.assertTrue(all(r == (200, b'{"prior":true}', "application/json") for r in results))
        self.assertLess(max(latencies), 2.35, f"stale callers must return within < 2.35s, got {max(latencies):.3f}s")
        self.assertEqual(len(builds), 1)
        self.assertEqual(max_active, 1)

        fut = api.inspect_render_cache_entry(key)["in_flight"]
        release.set()
        if fut is not None:
            fut.result(timeout=5)
        self.assertEqual(api._build(req, slow_make, None), (200, b'{"refreshed":true}', "application/json"))
        self.assertEqual(len(builds), 1, "subsequent fresh hit uses the completed background build")

    def test_cold_timeout_returns_504_resets_to_empty_and_preserves_running_slot(self):
        req = _Request(BOARD)
        key = (req.method, req.url.path, req.url.query, "", api._board_identity())
        started = threading.Event()
        release = threading.Event()
        active_lock = threading.Lock()
        active = 0
        max_active = 0
        run_num = 0

        def stalled_then_fast(crew):
            nonlocal active, max_active, run_num
            with active_lock:
                active += 1
                max_active = max(max_active, active)
                run_num += 1
                my_run = run_num
            try:
                if my_run == 1:
                    started.set()
                    release.wait(10)
                    return 200, '{"late_cold":true}', "application/json"
                return 200, '{"recovered":true}', "application/json"
            finally:
                with active_lock:
                    active -= 1

        with patch.object(api, "_CACHE_COLD_TIMEOUT_S", 0.15):
            st, body, ctype = api._build(req, stalled_then_fast, None)
        self.assertEqual(st, 504)
        self.assertEqual(ctype, "application/json")
        self.assertIn(b"crew_board_timeout", body)
        self.assertTrue(started.is_set())

        snap = api.inspect_render_cache_entry(key)
        self.assertEqual(snap["state"], "EMPTY")
        self.assertFalse(snap["has_value"])
        self.assertIsNotNone(snap["in_flight"], "running worker slot must remain occupied until worker exits")

        # Start a recovery caller while worker #1 is still running: it must wait for worker #1 to exit
        # rather than spawning a second concurrent worker for the same key.
        recovered = []
        rec_thread = threading.Thread(target=lambda: recovered.append(api._build(req, stalled_then_fast, None)))
        rec_thread.start()
        time.sleep(0.05)
        self.assertEqual(max_active, 1, "no-replacement-while-running: never 2 workers for the same key")
        release.set()
        rec_thread.join(timeout=5)

        self.assertEqual(recovered, [(200, b'{"recovered":true}', "application/json")])
        self.assertEqual(max_active, 1)

    def test_stale_refresh_non_2xx_and_exception_retain_prior_payload_without_resetting_ts(self):
        req = _Request(BOARD)
        key = (req.method, req.url.path, req.url.query, "", api._board_identity())
        api.seed_render_cache_entry_for_test(key, (200, b'{"clean":1}', "application/json"), age_s=5.0)
        ts_before = api.inspect_render_cache_entry(key)["ts"]

        bad_status = lambda crew: (503, "temporarily unavailable", "text/plain")  # noqa: E731
        ans1 = api._build(req, bad_status, None)
        self.assertEqual(ans1, (200, b'{"clean":1}', "application/json"))
        snap1 = api.inspect_render_cache_entry(key)
        self.assertEqual(snap1["state"], "FRESH")
        self.assertEqual(snap1["ts"], ts_before, "non-2xx stale refresh must not reset entry timestamp")

        def raising_make(crew):
            raise RuntimeError("sqlite busy")

        ans2 = api._build(req, raising_make, None)
        self.assertEqual(ans2, (200, b'{"clean":1}', "application/json"))
        snap2 = api.inspect_render_cache_entry(key)
        self.assertEqual(snap2["state"], "FRESH")
        self.assertEqual(snap2["ts"], ts_before, "raising stale refresh must not reset entry timestamp")

    def test_max_stale_evicts_and_never_serves_stale(self):
        req = _Request(BOARD)
        key = (req.method, req.url.path, req.url.query, "", api._board_identity())
        api.seed_render_cache_entry_for_test(key, (200, b'{"very_old":true}', "application/json"), age_s=31.0)

        def raising_make(crew):
            raise RuntimeError("cold failure after max-stale eviction")

        with self.assertRaises(RuntimeError):
            api._build(req, raising_make, None)
        snap = api.inspect_render_cache_entry(key)
        self.assertEqual(snap["state"], "EMPTY")
        self.assertFalse(snap["has_value"])

    def test_write_invalidation_preserves_running_worker_slot_before_replacement(self):
        req = _Request(BOARD)
        started = threading.Event()
        release = threading.Event()
        active_lock = threading.Lock()
        active = 0
        max_active = 0
        calls = 0

        def versioned_make(crew):
            nonlocal active, max_active, calls
            with active_lock:
                active += 1
                max_active = max(max_active, active)
                calls += 1
                n = calls
            try:
                if n == 1:
                    started.set()
                    release.wait(10)
                return 200, '{"v":%d}' % n, "application/json"
            finally:
                with active_lock:
                    active -= 1

        t1 = threading.Thread(target=lambda: api._build(req, versioned_make, None))
        t1.start()
        self.assertTrue(started.wait(5))

        api._invalidate()

        post_write = []
        t2 = threading.Thread(target=lambda: post_write.append(api._build(req, versioned_make, None)))
        t2.start()
        time.sleep(0.05)
        self.assertEqual(max_active, 1, "post-write caller must wait for running pre-write worker to exit")

        release.set()
        t1.join(timeout=5)
        t2.join(timeout=5)

        self.assertEqual(post_write, [(200, b'{"v":2}', "application/json")])
        self.assertEqual(max_active, 1)

    def test_shutdown_render_cache_joins_running_workers_and_reinitializes_cleanly(self):
        req = _Request(BOARD)
        started = threading.Event()
        release = threading.Event()

        def slow_make(crew):
            started.set()
            release.wait(0.2)
            return 200, '{"before_shutdown":true}', "application/json"

        api.seed_render_cache_entry_for_test(
            (req.method, req.url.path, req.url.query, "", api._board_identity()),
            (200, b'{"seed":true}', "application/json"),
            age_s=5.0,
        )
        t = threading.Thread(target=lambda: api._build(req, slow_make, None))
        t.start()
        self.assertTrue(started.wait(5))

        api.shutdown_render_cache(wait=True, timeout_s=5.0)
        t.join(timeout=5)
        self.assertEqual(api.render_cache_size(), 0)

        make, calls = self._counting()
        self.assertEqual(api._build(req, make, None), (200, b'{"n":1}', "application/json"))
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
