import asyncio

from conftest import GVL_ROOT

from plc_bridge.config import parse_config
from plc_bridge.opcua_client import OpcUaCollector, build_client, discover_variables

EXPECTED = {
    "GVL_Bridge.rTankLevel",
    "GVL_Bridge.rTankTemp",
    "GVL_Bridge.rFlowIn",
    "GVL_Bridge.bPumpRunning",
    "GVL_Bridge.bHighLevelAlarm",
    "GVL_Bridge.udiCycleCount",
    "GVL_Bridge.sState",
    "GVL_Bridge.stMotor.rSpeed",
    "GVL_Bridge.stMotor.rCurrent",
}


def cfg_for(endpoint, **opcua):
    return parse_config(
        {"opcua": {"endpoint": endpoint, "reconnect_delay_s": 0.2, **opcua}, "browse_roots": [GVL_ROOT]}
    )


async def collect(cfg, seconds=1.5):
    samples = []
    stop = asyncio.Event()
    col = OpcUaCollector(cfg, samples.append)
    task = asyncio.ensure_future(col.run(stop))
    await asyncio.wait_for(col.connected.wait(), 10)
    await asyncio.sleep(seconds)
    stop.set()
    await asyncio.wait_for(task, 10)
    return samples


async def test_discovery_finds_leaf_variables_and_struct_members(sim_endpoint):
    client = await build_client(cfg_for(sim_endpoint).opcua)
    async with client:
        tags = await discover_variables(client, GVL_ROOT)
    assert {t.name for t in tags} == EXPECTED
    assert all(t.node_id.startswith("ns=4;s=|var|CODESYS Control for Linux SL.Application.") for t in tags)


async def test_collector_streams_changes(sim_endpoint):
    samples = await collect(cfg_for(sim_endpoint))
    assert {x.tag for x in samples} == EXPECTED
    levels = [x.value for x in samples if x.tag == "GVL_Bridge.rTankLevel"]
    assert len(levels) >= 3 and len(set(levels)) > 1  # values keep changing
    assert all(x.good and x.timestamp.tzinfo is not None for x in samples)


async def test_explicit_tags_get_friendly_names(sim_endpoint):
    cfg = parse_config(
        {
            "opcua": {"endpoint": sim_endpoint},
            "tags": [{"name": "tank.level", "node_id": f"{GVL_ROOT}.rTankLevel"}],
        }
    )
    samples = await collect(cfg, 0.5)
    assert {x.tag for x in samples} == {"tank.level"}


async def test_signed_and_encrypted_connection(secure_sim_endpoint, tmp_path):
    cfg = cfg_for(
        secure_sim_endpoint,
        security={"policy": "Basic256Sha256", "mode": "SignAndEncrypt", "cert_dir": str(tmp_path / "client")},
    )
    samples = await collect(cfg, 0.5)
    assert "GVL_Bridge.rTankLevel" in {x.tag for x in samples}
    assert (tmp_path / "client" / "client_cert.der").exists()


async def test_insecure_client_is_rejected_by_secure_server(secure_sim_endpoint):
    stop = asyncio.Event()
    col = OpcUaCollector(cfg_for(secure_sim_endpoint), lambda s: None)
    task = asyncio.ensure_future(col.run(stop))
    await asyncio.sleep(1.5)
    assert not col.connected.is_set()
    stop.set()
    await asyncio.wait_for(task, 10)


async def test_reconnects_after_server_restart():
    from conftest import _start

    endpoint, stop_srv, srv_task = await _start()
    samples = []
    stop = asyncio.Event()
    col = OpcUaCollector(cfg_for(endpoint), samples.append)
    task = asyncio.ensure_future(col.run(stop))
    await asyncio.wait_for(col.connected.wait(), 10)

    stop_srv.set()
    await srv_task  # PLC goes away
    await asyncio.sleep(3)
    assert not col.connected.is_set()

    # Same port again, like a PLC reboot.
    from plc_bridge.simulator import build_server, run_simulation

    server, nodes, _ = await build_server(endpoint)
    stop_srv2 = asyncio.Event()
    srv_task2 = asyncio.ensure_future(run_simulation(server, nodes, stop_srv2, period=0.05))
    await asyncio.wait_for(col.connected.wait(), 15)
    n = len(samples)
    await asyncio.sleep(0.5)
    assert len(samples) > n

    stop.set()
    await asyncio.wait_for(task, 10)
    stop_srv2.set()
    await srv_task2


async def test_live_diagnostics_with_simulator(sim_endpoint, tmp_path):
    import json

    from plc_bridge.diagnostics import Diagnostics

    path = tmp_path / "health.json"
    health = Diagnostics(path, None)
    collector = OpcUaCollector(cfg_for(sim_endpoint), health.observe)
    stop = asyncio.Event()
    task = asyncio.create_task(collector.run(stop))
    try:
        await asyncio.wait_for(collector.connected.wait(), 10)
        await asyncio.sleep(1)
        await health.tick(collector)
        status = json.loads(path.read_text())
        assert status["connected"] and status["subscribed"] == len(EXPECTED)
        assert status["samples"] > 0 and status["last_sample"] is not None
    finally:
        stop.set()
        await asyncio.wait_for(task, 10)
    await health.tick(collector)
    assert json.loads(path.read_text())["connected"] == 0
