"""Small in-memory sliding-window rate limiter for the public AI endpoints (classify, geocode, route).

It is per server process and resets on restart. That is enough to stop a script from hammering the routing engine or the
online geocoder through this server; behind several workers each keeps its own count, so put a proxy-level limit in front
for a real deployment.
"""
import os, threading, time
from collections import defaultdict, deque
from fastapi import HTTPException, Request


class SlidingWindow:
    def __init__(self, per_minute_env: str, default: int):
        self.env, self.default = per_minute_env, default
        self.hits = defaultdict(deque)
        self.lock = threading.Lock()

    def limit(self) -> int:
        return int(os.getenv(self.env, self.default))

    def check(self, request: Request, name=""):
        who = request.client.host if request.client else "unknown"
        now = time.monotonic(); lim = self.limit()
        with self.lock:
            q = self.hits[(name, who)]
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= lim:
                raise HTTPException(429, f"Too many requests. Please wait a minute and try again ({lim} per minute).")
            q.append(now)

    def reset(self):
        with self.lock:
            self.hits.clear()


classify_limiter = SlidingWindow("CLASSIFY_RATE_PER_MINUTE", 30)
route_limiter = SlidingWindow("ROUTE_RATE_PER_MINUTE", 20)
geocode_limiter = SlidingWindow("GEOCODE_RATE_PER_MINUTE", 40)
dashcam_upload_limiter = SlidingWindow("DASHCAM_UPLOAD_RATE_PER_MIN", 3)
