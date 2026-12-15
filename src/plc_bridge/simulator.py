"""OPC UA server that copies the CODESYS address space layout and runs a tank process.

Node ids look like the real runtime's, e.g.
``ns=4;s=|var|CODESYS Control for Linux SL.Application.GVL_Bridge.rTankLevel``,
so the same config works for the simulator and the PLC (apart from endpoint and security).
The process matches ``plc/PRG_TankSim.st``.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import random
from typing import Dict, Optional

from asyncua import Server, ua

log = logging.getLogger("plc_bridge.simulator")

DEVICE = "CODESYS Control for Linux SL"
APP = "Application"
GVL = "GVL_Bridge"
NS_URI = "urn:plc-opcua-bridge:simulated-codesys"


def var_id(path: str) -> str:
    return f"|var|{DEVICE}.{APP}.{path}"


class TankProcess:
    """Tank with on/off pump control and hysteresis, the same as the ST program."""

    def __init__(self, seed: Optional[int] = None) -> None:
        self.rnd = random.Random(seed)
        self.level = 50.0  # %
        self.temp = 22.0  # degC
        self.pump = True
        self.flow_in = 0.0  # l/min
        self.cycles = 0
        self.t = 0.0
        self.speed = 0.0  # rpm
        self.current = 0.0  # A

    def step(self, dt: float) -> None:
        self.t += dt
        self.cycles += 1
        if self.level <= 20.0:
            self.pump = True
        elif self.level >= 80.0:
            self.pump = False
        target_speed = 1450.0 if self.pump else 0.0
        self.speed += (target_speed - self.speed) * min(1.0, dt * 2.0)
        self.flow_in = 120.0 * self.speed / 1450.0
        outflow = 60.0 + 20.0 * math.sin(self.t / 15.0)
        self.level += (self.flow_in - outflow) / 60.0 * dt * 2.0
        self.level = max(0.0, min(100.0, self.level))
        self.current = 0.4 + 7.5 * (self.speed / 1450.0) + self.rnd.uniform(-0.05, 0.05)
        target_temp = 22.0 + 6.0 * (self.speed / 1450.0)
        self.temp += (target_temp - self.temp) * dt * 0.05 + self.rnd.uniform(-0.02, 0.02)

    @property
    def state(self) -> str:
        if self.level >= 95.0:
            return "ALARM_HIGH"
        return "FILLING" if self.pump else "DRAINING"


async def build_server(endpoint: str, cert_dir: Optional[str] = None) -> "tuple[Server, Dict[str, object], int]":
    """With ``cert_dir`` the server accepts only Basic256Sha256 SignAndEncrypt,
    like CODESYS with ``SECURITY.CommunicationMode=SIGNED_AND_ENCRYPTED``."""
    server = Server()
    await server.init()
    server.set_endpoint(endpoint)
    server.set_server_name("Simulated CODESYS Control (plc-opcua-bridge)")
    if cert_dir:
        from pathlib import Path

        from asyncua.crypto.cert_gen import setup_self_signed_certificate
        from cryptography.x509.oid import ExtendedKeyUsageOID

        d = Path(cert_dir)
        d.mkdir(parents=True, exist_ok=True)
        cert, key = d / "server_cert.der", d / "server_key.pem"
        if not cert.exists():
            await setup_self_signed_certificate(
                key, cert, "urn:plc-opcua-bridge:simulator", "localhost",
                [ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH],
                {"commonName": "plc-opcua-bridge simulator"},
            )
        await server.load_certificate(str(cert))
        await server.load_private_key(str(key))
        server.set_security_policy([ua.SecurityPolicyType.Basic256Sha256_SignAndEncrypt])
    else:
        server.set_security_policy([ua.SecurityPolicyType.NoSecurity])

    # Real CODESYS puts its symbols in ns=4; pad so ours land at the same index.
    await server.register_namespace("urn:plc-opcua-bridge:pad2")
    await server.register_namespace("urn:plc-opcua-bridge:pad3")
    ns = await server.register_namespace(NS_URI)

    objects = server.nodes.objects
    device_set = await objects.add_folder(ua.NodeId("DeviceSet", ns), ua.QualifiedName("DeviceSet", ns))
    device = await device_set.add_object(ua.NodeId(DEVICE, ns), ua.QualifiedName(DEVICE, ns))
    resources = await device.add_folder(ua.NodeId(f"{DEVICE}.Resources", ns), ua.QualifiedName("Resources", ns))
    app = await resources.add_object(ua.NodeId(f"|appo|{DEVICE}.{APP}", ns), ua.QualifiedName(APP, ns))
    gvars = await app.add_folder(ua.NodeId(f"|fld|{DEVICE}.{APP}.GlobalVars", ns), ua.QualifiedName("GlobalVars", ns))
    gvl = await gvars.add_object(ua.NodeId(var_id(GVL), ns), ua.QualifiedName(GVL, ns))

    async def add(parent, name: str, value, vtype: ua.VariantType, path: Optional[str] = None):
        path = path or f"{GVL}.{name}"
        node = await parent.add_variable(
            ua.NodeId(var_id(path), ns), ua.QualifiedName(name, ns), ua.Variant(value, vtype)
        )
        return node

    nodes: Dict[str, object] = {
        "rTankLevel": await add(gvl, "rTankLevel", 50.0, ua.VariantType.Float),
        "rTankTemp": await add(gvl, "rTankTemp", 22.0, ua.VariantType.Float),
        "rFlowIn": await add(gvl, "rFlowIn", 0.0, ua.VariantType.Float),
        "bPumpRunning": await add(gvl, "bPumpRunning", False, ua.VariantType.Boolean),
        "bHighLevelAlarm": await add(gvl, "bHighLevelAlarm", False, ua.VariantType.Boolean),
        "udiCycleCount": await add(gvl, "udiCycleCount", 0, ua.VariantType.UInt32),
        "sState": await add(gvl, "sState", "INIT", ua.VariantType.String),
    }
    # A struct, which CODESYS exposes as a variable with member variables below it.
    motor = await gvl.add_variable(
        ua.NodeId(var_id(f"{GVL}.stMotor"), ns), ua.QualifiedName("stMotor", ns), ua.Variant(None, ua.VariantType.Null)
    )
    nodes["stMotor.rSpeed"] = await add(motor, "rSpeed", 0.0, ua.VariantType.Float, f"{GVL}.stMotor.rSpeed")
    nodes["stMotor.rCurrent"] = await add(motor, "rCurrent", 0.0, ua.VariantType.Float, f"{GVL}.stMotor.rCurrent")
    return server, nodes, ns


async def run_simulation(server: Server, nodes: Dict[str, object], stop: asyncio.Event, period: float = 0.2) -> None:
    proc = TankProcess()
    async with server:
        log.info("simulator listening on %s", server.endpoint.geturl())
        while not stop.is_set():
            proc.step(period)
            await nodes["rTankLevel"].write_value(ua.Variant(round(proc.level, 3), ua.VariantType.Float))
            await nodes["rTankTemp"].write_value(ua.Variant(round(proc.temp, 3), ua.VariantType.Float))
            await nodes["rFlowIn"].write_value(ua.Variant(round(proc.flow_in, 3), ua.VariantType.Float))
            await nodes["bPumpRunning"].write_value(ua.Variant(proc.pump, ua.VariantType.Boolean))
            await nodes["bHighLevelAlarm"].write_value(ua.Variant(proc.level >= 95.0, ua.VariantType.Boolean))
            await nodes["udiCycleCount"].write_value(ua.Variant(proc.cycles, ua.VariantType.UInt32))
            await nodes["sState"].write_value(ua.Variant(proc.state, ua.VariantType.String))
            await nodes["stMotor.rSpeed"].write_value(ua.Variant(round(proc.speed, 2), ua.VariantType.Float))
            await nodes["stMotor.rCurrent"].write_value(ua.Variant(round(proc.current, 3), ua.VariantType.Float))
            try:
                await asyncio.wait_for(stop.wait(), timeout=period)
            except asyncio.TimeoutError:
                pass


def main() -> None:
    p = argparse.ArgumentParser(prog="plc-bridge-sim", description="Simulated CODESYS OPC UA server")
    p.add_argument("--endpoint", default="opc.tcp://0.0.0.0:4840", help="listen endpoint")
    p.add_argument(
        "--secure-certs", metavar="DIR", help="require Basic256Sha256 SignAndEncrypt; server cert kept in DIR"
    )
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    logging.getLogger("asyncua").setLevel(logging.WARNING)

    async def _main() -> None:
        import signal

        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        server, nodes, _ = await build_server(a.endpoint, a.secure_certs)
        await run_simulation(server, nodes, stop)

    asyncio.run(_main())


if __name__ == "__main__":
    main()
