"""Request guards for the single-process M1 API behind Nginx."""

import math
import os
from collections import deque
from ipaddress import ip_address
from threading import Lock
from time import monotonic

from fastapi import Request


def secure_transport(request: Request) -> bool:
    return request.scope["scheme"] == "https" or os.getenv("XINGXV_COOKIE_SECURE", "").casefold() in {
        "1", "true", "yes",
    }


def same_origin_write(request: Request) -> bool:
    headers = request.headers
    if headers.getlist("x-xingxv-request") != ["1"]:
        return False
    if headers.get("sec-fetch-site", "same-origin") != "same-origin":
        return False
    hosts = headers.getlist("host")
    origins = headers.getlist("origin")
    if len(hosts) != 1 or len(origins) != 1 or not hosts[0]:
        return False
    # Compare the serialized browser origin, including any non-default port.
    scheme, default_port = ("https", ":443") if secure_transport(request) else ("http", ":80")
    host = hosts[0].lower()
    origin = origins[0].lower()
    return origin in {f"{scheme}://{host}", f"{scheme}://{host.removesuffix(default_port)}"}


def source_address(request: Request) -> str:
    # Only the internal reverse proxy should reach this port. It overwrites X-Real-IP.
    addresses = request.headers.getlist("x-real-ip")
    if len(addresses) == 1 and "%" not in addresses[0]:
        try:
            return str(ip_address(addresses[0]))
        except ValueError:
            pass
    return request.client.host if request.client else "unknown"


class AuthRateLimiter:
    """Sliding window per source and action. Never evict active entries to admit new ones."""

    def __init__(self, limit: int = 10, window: int = 60, capacity: int = 4096):
        self.limit = limit
        self.window = window
        self.capacity = capacity
        self._attempts: dict[tuple[str, str], deque[float]] = {}
        self._lock = Lock()

    def retry_after(self, source: str, action: str) -> int:
        key = (source, action)
        with self._lock:
            now = monotonic()
            cutoff = now - self.window
            if key not in self._attempts and len(self._attempts) >= self.capacity:
                self._attempts = {k: times for k, times in self._attempts.items() if times[-1] > cutoff}
                if len(self._attempts) >= self.capacity:
                    return self.window
            attempts = self._attempts.setdefault(key, deque())
            while attempts and attempts[0] <= cutoff:
                attempts.popleft()
            if len(attempts) >= self.limit:
                return math.ceil(attempts[0] + self.window - now)
            attempts.append(now)
            return 0
