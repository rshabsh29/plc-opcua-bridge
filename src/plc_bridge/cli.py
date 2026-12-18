"""Command line: plc-bridge run | browse | gen-cert."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
from pathlib import Path
from typing import List, Optional

from . import __version__
from .certs import ensure_client_certificate
from .config import ConfigError, load_config
from .diagnostics import Diagnostics
from .influx import InfluxWriter
from .opcua_client import OpcUaCollector, Sample, build_client, discover_variables, print_tree

log = logging.getLogger("plc_bridge")


async def _run(config_path: str) -> int:
    cfg = load_config(config_path)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows
            pass

    state = Path(os.environ.get("PLC_BRIDGE_STATE_DIR", "state"))
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    writer = InfluxWriter(cfg.influx, cfg.machine, path=state / "queue.sqlite3") if cfg.influx else None
    health = Diagnostics(state / "health.json", writer)

    def on_sample(s: Sample) -> None:
        health.observe(s)
        if cfg.console:
            flag = "" if s.good else "  [BAD]"
            print(f"{s.timestamp.isoformat(timespec='milliseconds')}  {s.tag:<40} {s.value!r}{flag}", flush=True)
        if writer:
            writer.add(s)

    collector = OpcUaCollector(cfg, on_sample)
    tasks = [asyncio.create_task(collector.run(stop)), asyncio.create_task(health.run(collector, stop))]
    if writer:
        tasks.append(asyncio.ensure_future(writer.run(stop)))
        log.info("writing to InfluxDB %s bucket=%s", cfg.influx.url, cfg.influx.bucket)
    if not writer and not cfg.console:
        log.warning("no output configured: set 'console: true' or an 'influx' section")

    try:
        await asyncio.gather(*tasks)
    finally:
        stop.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if writer:
            await writer.close()
    if writer:
        log.info("stopped: %d points written, %d dropped", writer.written, writer.dropped)
    return 0


async def _browse(config_path: str, node: Optional[str], depth: int, leaves: bool) -> int:
    cfg = load_config(config_path)
    client = await build_client(cfg.opcua)
    await client.connect()
    try:
        if leaves:
            roots = [node] if node else cfg.browse_roots
            for root in roots:
                for t in await discover_variables(client, root):
                    print(f"- name: {t.name}\n  node_id: \"{t.node_id}\"")
        else:
            await print_tree(client, node or "i=85", depth)  # i=85 = Objects folder
    finally:
        await client.disconnect()
    return 0


async def _gen_cert(config_path: str) -> int:
    cfg = load_config(config_path)
    cert, key = await ensure_client_certificate(cfg.opcua.security.cert_dir, cfg.opcua.security.application_uri)
    print(f"certificate: {cert}\nprivate key: {key}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="plc-bridge", description="Stream OPC UA (CODESYS) tags into InfluxDB.")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="collect tags and write them to the outputs")
    r.add_argument("-c", "--config", default="config.yaml")

    b = sub.add_parser("browse", help="explore the server address space")
    b.add_argument("-c", "--config", default="config.yaml")
    b.add_argument("-n", "--node", help="start node id (default: Objects folder)")
    b.add_argument("-d", "--depth", type=int, default=8)
    b.add_argument("--leaves", action="store_true", help="print leaf variables as YAML 'tags' entries")

    g = sub.add_parser("gen-cert", help="create the client certificate to trust on the PLC")
    g.add_argument("-c", "--config", default="config.yaml")

    a = p.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if a.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    if not a.verbose:
        logging.getLogger("asyncua").setLevel(logging.WARNING)
        logging.getLogger("httpx").setLevel(logging.WARNING)

    try:
        if a.cmd == "run":
            return asyncio.run(_run(a.config))
        if a.cmd == "browse":
            return asyncio.run(_browse(a.config, a.node, a.depth, a.leaves))
        return asyncio.run(_gen_cert(a.config))
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
