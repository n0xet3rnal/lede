"""Only HTTP caller. Track B owns this file.
submit(request, priority) -> Future. One worker, MIN_SPACING between calls, backoff on 429/5xx/timeout,
dedupe identical queued/in-flight requests, promote priority on re-submit (S1-15). Inject Clock + Transport.

request = (url, tuple(sorted(params.items()))) -- use make_request(url, params).
Future result = response body text (status 200). Retries: MAX_RETRIES retries after the first attempt.
Drive with run_until_idle() (synchronous, deterministic) or start()/stop() (background thread).
"""
import heapq
import itertools
import random
import threading
from concurrent.futures import Future

from src import config
from src.types import SourceError


def make_request(url, params=None):
    return (url, tuple(sorted((params or {}).items())))


class Client:
    def __init__(self, transport, clock, cache=None, rng=None):
        self.transport, self.clock, self.cache = transport, clock, cache
        self.rng = rng or random.Random(config.SEED)
        self.call_log = []        # clock.now() at each HTTP call
        self.backoff_log = []     # each backoff delay actually slept
        self._heap, self._seq = [], itertools.count()
        self._pending = {}        # request -> [future, priority, queued?]; queued ones live in heap
        self._last = None         # time of last HTTP call
        self._cv = threading.Condition()
        self._thread, self._stop = None, False

    def submit(self, request, priority=config.P1):
        with self._cv:
            ent = self._pending.get(request)
            if ent:                                   # dedupe (+ promote if still queued)
                if ent[2] and priority < ent[1]:
                    ent[1] = priority
                    heapq.heappush(self._heap, (priority, next(self._seq), request))
                    self._cv.notify()
                return ent[0]
            fut = Future()
            if self.cache is not None:
                hit = self.cache(request)
                if hit is not None:
                    fut.set_result(hit)
                    return fut
            self._pending[request] = [fut, priority, True]
            heapq.heappush(self._heap, (priority, next(self._seq), request))
            self._cv.notify()
            return fut

    def _pop(self):
        """Next live request (skips stale heap entries left by promotion). Caller holds lock."""
        while self._heap:
            prio, _, req = heapq.heappop(self._heap)
            ent = self._pending.get(req)
            if ent and ent[2] and ent[1] == prio:
                ent[2] = False
                return req, ent[0]
        return None

    def _call(self, request):
        """One spaced HTTP call -> (status, body); timeout -> (None, '')."""
        if self._last is not None:
            wait = self._last + config.MIN_SPACING - self.clock.now()
            if wait > 0:
                self.clock.sleep(wait)
        self._last = self.clock.now()
        self.call_log.append(self._last)
        url, items = request
        try:
            return self.transport(url, dict(items))
        except TimeoutError:
            return None, ""

    def _run(self, request, fut):
        params = dict(request[1])
        status = None
        try:
            for attempt in range(config.MAX_RETRIES + 1):
                status, body = self._call(request)
                if status == 200:
                    fut.set_result(body)
                    return
                if not (status is None or status == 429 or status >= 500):
                    break                              # permanent error: no retry
                if attempt < config.MAX_RETRIES:       # pauses ALL dispatching (single worker)
                    d = config.BACKOFF_BASE * 2 ** attempt
                    d *= 1 + self.rng.uniform(-config.BACKOFF_JITTER, config.BACKOFF_JITTER)
                    d = min(d, config.BACKOFF_CAP)
                    self.backoff_log.append(d)
                    self.clock.sleep(d)
            fut.set_exception(SourceError(f"request failed, status={status}",
                                          query=params.get("query"), country=params.get("country"),
                                          status=status))
        except Exception as e:                         # transport bug etc: never hang the future
            if not fut.done():
                fut.set_exception(e)
        finally:
            with self._cv:
                self._pending.pop(request, None)

    def _step(self):
        with self._cv:
            nxt = self._pop()
        if not nxt:
            return False
        self._run(*nxt)
        return True

    def run_until_idle(self):
        while self._step():
            pass

    def start(self):
        self._stop = False
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self):
        while True:
            with self._cv:
                while not self._stop and not any(e[2] for e in self._pending.values()):
                    self._cv.wait()
                if self._stop:
                    return
            self._step()

    def stop(self):
        with self._cv:
            self._stop = True
            self._cv.notify_all()
        if self._thread:
            self._thread.join()
