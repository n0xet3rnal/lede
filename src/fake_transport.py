"""Scripted fault-injecting Transport. script: {call_number(1-based): 200|429|500|"timeout"}; default 200."""
from .config import REQUEST_TIMEOUT


class FakeTransport:
    def __init__(self, clock, script=None, latency=0.5, body="{}"):
        self.clock, self.script, self.latency, self.body = clock, script or {}, latency, body
        self.log = []  # (virtual_time_at_call, url, params, outcome)

    def __call__(self, url, params):
        outcome = self.script.get(len(self.log) + 1, 200)
        self.log.append((self.clock.now(), url, dict(params), outcome))
        if outcome == "timeout":
            self.clock.sleep(REQUEST_TIMEOUT)
            raise TimeoutError("scripted timeout")
        self.clock.sleep(self.latency)
        body = self.body(url, params) if callable(self.body) else self.body
        return outcome, (body if outcome == 200 else "")
