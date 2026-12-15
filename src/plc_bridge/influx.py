"""Buffered InfluxDB v2 writer using line protocol over HTTP."""

from __future__ import annotations

import asyncio
import logging
import math
from collections import deque
from typing import Deque, List, Optional

import httpx

from .config import InfluxConfig
from .opcua_client import Sample

log = logging.getLogger(__name__)


def _escape_tag(s: str) -> str:
    return s.replace("\\", "\\\\").replace(",", "\\,").replace("=", "\\=").replace(" ", "\\ ")


def _escape_str(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def encode_line(measurement: str, machine: str, sample: Sample) -> Optional[str]:
    """Encode one sample, or return None if the value type is not storable.

    Numbers and booleans go to the float field ``value``; strings go to ``text``.
    One field type per field key avoids InfluxDB type conflicts between tags.
    """
    v = sample.value
    if isinstance(v, bool):
        field = f"value={1.0 if v else 0.0}"
    elif isinstance(v, (int, float)):
        if isinstance(v, float) and not math.isfinite(v):  # InfluxDB rejects NaN / inf
            return None
        field = f"value={float(v)!r}"
    elif isinstance(v, str):
        field = f'text="{_escape_str(v)}"'
    else:
        return None
    field += f",good={'true' if sample.good else 'false'}"
    ts_ns = int(sample.timestamp.timestamp() * 1_000_000) * 1000
    return f"{_escape_tag(measurement)},machine={_escape_tag(machine)},tag={_escape_tag(sample.tag)} {field} {ts_ns}"


class InfluxWriter:
    def __init__(self, cfg: InfluxConfig, machine: str, client: Optional[httpx.AsyncClient] = None) -> None:
        self.cfg = cfg
        self.machine = machine
        self._buf: Deque[str] = deque(maxlen=cfg.max_buffer)
        self._client = client or httpx.AsyncClient(timeout=10.0)
        self._wake = asyncio.Event()
        self.dropped = 0
        self.written = 0
        self._skipped_types: set = set()

    def add(self, sample: Sample) -> None:
        line = encode_line(self.cfg.measurement, self.machine, sample)
        if line is None:
            t = type(sample.value).__name__
            if t not in self._skipped_types:
                self._skipped_types.add(t)
                log.warning("skipping values of type %s (tag %s)", t, sample.tag)
            return
        if len(self._buf) == self._buf.maxlen:
            self.dropped += 1  # deque drops the oldest line
        self._buf.append(line)
        if len(self._buf) >= self.cfg.batch_size:
            self._wake.set()

    async def flush(self) -> bool:
        if not self._buf:
            return True
        batch: List[str] = [self._buf.popleft() for _ in range(min(self.cfg.batch_size, len(self._buf)))]
        try:
            r = await self._client.post(
                f"{self.cfg.url.rstrip('/')}/api/v2/write",
                params={"org": self.cfg.org, "bucket": self.cfg.bucket, "precision": "ns"},
                headers={"Authorization": f"Token {self.cfg.token}", "Content-Type": "text/plain; charset=utf-8"},
                content="\n".join(batch).encode(),
            )
            if r.status_code == 204:
                self.written += len(batch)
                return True
            if 400 <= r.status_code < 500 and r.status_code != 429:
                # Bad data or auth: retrying the same lines will not help.
                log.error("influx rejected %d lines: %s %s", len(batch), r.status_code, r.text[:300])
                return False
            log.warning("influx write failed (%s), will retry", r.status_code)
        except httpx.HTTPError as exc:
            log.warning("influx unreachable (%s), buffering %d lines", exc, len(self._buf) + len(batch))
        self._buf.extendleft(reversed(batch))  # put back for retry
        return False

    async def run(self, stop: asyncio.Event) -> None:
        backoff = self.cfg.flush_interval_s
        while not stop.is_set():
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                pass
            ok = await self.flush()
            while ok and len(self._buf) >= self.cfg.batch_size:
                ok = await self.flush()
            backoff = self.cfg.flush_interval_s if ok else min(backoff * 2, 30.0)
        await self.flush()  # best effort on shutdown
        await self._client.aclose()
