"""Periodic bridge health independent of OPC UA value changes."""

import asyncio
import json
import time

from .influx import _escape_tag


class Diagnostics:
    def __init__(self, path, writer):
        self.path = path
        self.writer = writer
        self.started = time.monotonic()
        self.samples = 0
        self.bad_quality = 0
        self.last_sample = None

    def observe(self, sample):
        self.samples += 1
        self.bad_quality += int(not sample.good)
        self.last_sample = time.time()

    async def tick(self, collector):
        w = self.writer
        fields = {
            "connected": int(collector.connected.is_set()),
            "subscribed": collector.subscribed,
            "uptime_s": int(time.monotonic() - self.started),
            "samples": self.samples,
            "bad_quality": self.bad_quality,
        }
        if w:
            fields.update(
                queued=w.queue.size,
                capacity=w.cfg.max_buffer,
                dropped=w.dropped,
                written=w.written,
                write_failures=w.failures,
            )
        now = time.time()
        status = dict(
            fields,
            machine=collector.cfg.machine,
            heartbeat=now,
            last_sample=self.last_sample,
            last_write=w.last_write if w else None,
        )
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(status, indent=2) + "\n", encoding="utf-8")
        temp.replace(self.path)
        if w:
            values = ",".join(f"{key}={value}i" for key, value in fields.items())
            line = f"bridge_health,machine={_escape_tag(w.machine)} {values} {int(now * 1e9)}"
            try:
                await asyncio.wait_for(w.post([line]), timeout=4)
            except asyncio.TimeoutError:
                w.failures += 1

    async def run(self, collector, stop):
        while not stop.is_set():
            start = time.monotonic()
            await self.tick(collector)
            try:
                await asyncio.wait_for(stop.wait(), timeout=max(0, 5 - (time.monotonic() - start)))
            except asyncio.TimeoutError:
                pass
