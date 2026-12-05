"""Client HTTP avec réessais, temporisation et User-Agent explicite."""
from __future__ import annotations

import logging
import threading
import time

import requests

log = logging.getLogger(__name__)

USER_AGENT = "job-offers-collector/1.0 (+data pipeline; contact via repository owner)"


class Http:
    def __init__(self, min_interval: float = 0.2, retries: int = 4, timeout: float = 30):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self.session.headers["Accept"] = "application/json"
        self.min_interval = min_interval
        self.retries = retries
        self.timeout = timeout
        self._last = 0.0
        self._lock = threading.Lock()

    def request(self, method: str, url: str, **kwargs) -> requests.Response:
        kwargs.setdefault("timeout", self.timeout)
        for attempt in range(self.retries + 1):
            with self._lock:  # utilisable depuis plusieurs threads
                wait = self.min_interval - (time.monotonic() - self._last)
                if wait > 0:
                    time.sleep(wait)
                self._last = time.monotonic()
            try:
                resp = self.session.request(method, url, **kwargs)
            except requests.RequestException as exc:
                if attempt == self.retries:
                    raise
                log.warning("Erreur réseau %s (%s), nouvel essai", url, exc)
                time.sleep(2 ** attempt)
                continue
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < self.retries:
                delay = float(resp.headers.get("Retry-After", 2 ** attempt))
                log.warning("HTTP %s sur %s, attente %.0fs", resp.status_code, url, delay)
                time.sleep(min(delay, 60))
                continue
            return resp
        raise RuntimeError("unreachable")

    def get(self, url: str, **kwargs) -> requests.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs) -> requests.Response:
        return self.request("POST", url, **kwargs)
