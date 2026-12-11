import time


class RealClock:
    def now(self): return time.monotonic()
    def sleep(self, s): time.sleep(s)


class FakeClock:
    """Virtual time: sleep() advances now() instantly. Thread-safe enough for single-worker tests."""
    def __init__(self, start=0.0): self.t = start
    def now(self): return self.t
    def sleep(self, s): self.t += max(0.0, s)
