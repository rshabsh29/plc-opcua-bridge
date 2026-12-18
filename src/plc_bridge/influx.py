"""Buffered InfluxDB v2 writer using line protocol over HTTP."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from typing import Optional

import httpx

from .config import InfluxConfig
from .opcua_client import Sample
from .spool import Spool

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
    def __init__(
        self, cfg: InfluxConfig, machine: str, client: Optional[httpx.AsyncClient] = None, *, path=":memory:"
    ) -> None:
        self.cfg = cfg
        self.machine = machine
        self.queue = Spool(path, cfg, machine)
        self._client = client or httpx.AsyncClient(timeout=10.0)
        self._wake = asyncio.Event()
        self.failures = 0
        self.last_write = None
        self.rejected = 0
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
        self.queue.append(line)
        if self.queue.size >= self.cfg.batch_size:
            self._wake.set()

    @property
    def dropped(self):
        return self.queue.dropped + self.rejected

    async def post(self, lines):
        try:
            r = await self._client.post(
                f"{self.cfg.url.rstrip('/')}/api/v2/write",
                params={"org": self.cfg.org, "bucket": self.cfg.bucket, "precision": "ns"},
                headers={"Authorization": f"Token {self.cfg.token}", "Content-Type": "text/plain; charset=utf-8"},
                content="\n".join(lines).encode(),
            )
            if r.status_code == 204:
                self.last_write = time.time()
            else:
                log.warning("InfluxDB returned HTTP %d", r.status_code)
                self.failures += 1
            return r.status_code
        except httpx.HTTPError as exc:
            self.failures += 1
            log.warning("InfluxDB unreachable (%s)", exc)
            return None

    async def flush(self) -> bool:
        batch = self.queue.peek(self.cfg.batch_size)
        if not batch:
            return True
        status = await self.post([line for _, line in batch])
        if status == 204:
            self.queue.acknowledge(batch[-1][0])
            self.written += len(batch)
            return True
        if status in (400, 422):
            self.rejected += self.queue.acknowledge(batch[-1][0])
            log.error("discarding rejected batch of %d points", len(batch))
        return False

    async def run(self, stop: asyncio.Event) -> None:
        delay = self.cfg.flush_interval_s
        retry = False
        while not stop.is_set():
            self._wake.clear()
            if retry or self.queue.size < self.cfg.batch_size:
                waits = [asyncio.create_task(stop.wait())]
                if not retry:
                    waits.append(asyncio.create_task(self._wake.wait()))
                try:
                    await asyncio.wait(waits, timeout=delay, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in waits:
                        task.cancel()
                    await asyncio.gather(*waits, return_exceptions=True)
            if stop.is_set():
                break
            retry = not await self.flush()
            delay = min(delay * 2, 30.0) if retry else self.cfg.flush_interval_s

        await self.flush()

    async def close(self):
        self.queue.close()
        await self._client.aclose()
