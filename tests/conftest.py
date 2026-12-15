import asyncio
import socket

import pytest

from plc_bridge.simulator import build_server, run_simulation

GVL_ROOT = "ns=4;s=|var|CODESYS Control for Linux SL.Application.GVL_Bridge"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _start(cert_dir=None):
    endpoint = f"opc.tcp://127.0.0.1:{free_port()}"
    server, nodes, _ = await build_server(endpoint, cert_dir)
    stop = asyncio.Event()
    task = asyncio.ensure_future(run_simulation(server, nodes, stop, period=0.05))
    await asyncio.sleep(0.5)
    return endpoint, stop, task


@pytest.fixture
async def sim_endpoint():
    endpoint, stop, task = await _start()
    yield endpoint
    stop.set()
    await task


@pytest.fixture
async def secure_sim_endpoint(tmp_path):
    endpoint, stop, task = await _start(str(tmp_path / "server_certs"))
    yield endpoint
    stop.set()
    await task
