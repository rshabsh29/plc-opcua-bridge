"""OPC UA side: connect (optionally secured), discover tags, subscribe, reconnect."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Set

from asyncua import Client, Node, ua
from asyncua.crypto import security_policies

from .certs import ensure_client_certificate
from .config import Config, OpcUaConfig, TagConfig

log = logging.getLogger(__name__)

POLICIES = {
    "Basic256Sha256": security_policies.SecurityPolicyBasic256Sha256,
    "Aes128Sha256RsaOaep": security_policies.SecurityPolicyAes128Sha256RsaOaep,
    "Aes256Sha256RsaPss": security_policies.SecurityPolicyAes256Sha256RsaPss,
}
MODES = {
    "Sign": ua.MessageSecurityMode.Sign,
    "SignAndEncrypt": ua.MessageSecurityMode.SignAndEncrypt,
}


@dataclass(frozen=True)
class Sample:
    tag: str
    value: Any
    timestamp: datetime  # timezone-aware UTC
    good: bool


SampleCallback = Callable[[Sample], None]


def _utc(ts: Optional[datetime]) -> datetime:
    if ts is None:
        return datetime.now(timezone.utc)
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


async def build_client(cfg: OpcUaConfig) -> Client:
    client = Client(cfg.endpoint, timeout=cfg.timeout_s)
    client.application_uri = cfg.security.application_uri
    client.name = "plc-opcua-bridge"
    if cfg.username:
        client.set_user(cfg.username)
        client.set_password(cfg.password or "")
    if cfg.security.enabled:
        cert, key = await ensure_client_certificate(cfg.security.cert_dir, cfg.security.application_uri)
        await client.set_security(
            POLICIES[cfg.security.policy],
            certificate=str(cert),
            private_key=str(key),
            mode=MODES[cfg.security.mode],
        )
    return client


async def discover_variables(client: Client, root_node_id: str, max_depth: int = 8) -> List[TagConfig]:
    """Return every leaf variable below root. Struct and array members become separate tags.

    Tag names are dotted browse paths that start at the root, e.g. ``GVL.stTank.rLevel``.
    """
    root = client.get_node(root_node_id)
    root_name = (await root.read_browse_name()).Name
    found: List[TagConfig] = []
    seen: Set[ua.NodeId] = {root.nodeid}
    has_property = ua.NodeId(ua.ObjectIds.HasProperty)

    async def walk(node: Node, path: str, depth: int) -> int:
        """Return how many variables were found below ``node``."""
        if depth > max_depth:
            return 0
        count = 0
        for d in await node.get_children_descriptions():
            if d.ReferenceTypeId == has_property or d.NodeId in seen:
                continue
            if d.NodeClass not in (ua.NodeClass.Variable, ua.NodeClass.Object):
                continue
            seen.add(d.NodeId)
            child = client.get_node(d.NodeId)
            name = f"{path}.{d.BrowseName.Name}"
            below = await walk(child, name, depth + 1)
            if d.NodeClass == ua.NodeClass.Variable and below == 0:
                found.append(TagConfig(name=name, node_id=child.nodeid.to_string()))
                below = 1
            count += below
        return count

    await walk(root, root_name, 0)
    return found


async def print_tree(client: Client, node_id: str, max_depth: int = 4) -> None:
    """Print the address space for the ``browse`` CLI command."""

    server_obj = ua.NodeId(ua.ObjectIds.Server)

    async def walk(node: Node, depth: int) -> None:
        for d in await node.get_children_descriptions():
            if d.NodeClass not in (ua.NodeClass.Variable, ua.NodeClass.Object):
                continue
            if d.NodeId == server_obj:  # standard diagnostics node, just noise here
                continue
            kind = "VAR" if d.NodeClass == ua.NodeClass.Variable else "OBJ"
            print(f"{'  ' * depth}{kind} {d.BrowseName.Name:<32} {d.NodeId.to_string()}")
            if depth + 1 < max_depth:
                await walk(client.get_node(d.NodeId), depth + 1)

    await walk(client.get_node(node_id), 0)


class _SubHandler:
    def __init__(self, names: Dict[ua.NodeId, str], callback: SampleCallback) -> None:
        self._names = names
        self._cb = callback

    def datachange_notification(self, node: Node, val: Any, data: Any) -> None:
        dv = data.monitored_item.Value
        status = dv.StatusCode
        good = status is None or status.is_good()
        name = self._names.get(node.nodeid, node.nodeid.to_string())
        self._cb(Sample(name, val, _utc(dv.SourceTimestamp or dv.ServerTimestamp), good))

    def status_change_notification(self, status: Any) -> None:
        log.warning("subscription status changed: %s", status)


class OpcUaCollector:
    """Keeps a subscription alive and calls ``callback`` for every value change."""

    def __init__(self, cfg: Config, callback: SampleCallback) -> None:
        self.cfg = cfg
        self.callback = callback
        self.connected = asyncio.Event()
        self.subscribed = 0

    async def resolve_tags(self, client: Client) -> List[TagConfig]:
        tags = list(self.cfg.tags)
        known = {t.name for t in tags}
        for root in self.cfg.browse_roots:
            for t in await discover_variables(client, root):
                if t.name not in known:
                    tags.append(t)
                    known.add(t.name)
        return tags

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self._session(stop)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - keep the service alive
                log.warning("OPC UA session ended: %s: %s", type(exc).__name__, exc)
            finally:
                self.connected.clear()
                self.subscribed = 0
            if stop.is_set():
                break
            log.info("reconnecting in %.1fs", self.cfg.opcua.reconnect_delay_s)
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.cfg.opcua.reconnect_delay_s)
            except asyncio.TimeoutError:
                pass

    async def _session(self, stop: asyncio.Event) -> None:
        op = self.cfg.opcua
        client = await build_client(op)
        log.info("connecting to %s (security=%s/%s)", op.endpoint, op.security.policy, op.security.mode)
        await client.connect()
        try:
            tags = await self.resolve_tags(client)
            if not tags:
                raise RuntimeError("no tags found: check 'tags' / 'browse_roots' and the PLC symbol configuration")

            nodes = [client.get_node(t.node_id) for t in tags]
            names = {n.nodeid: t.name for n, t in zip(nodes, tags)}
            sub = await client.create_subscription(op.publishing_interval_ms, _SubHandler(names, self.callback))
            results = await sub.subscribe_data_change(nodes, sampling_interval=op.sampling_interval_ms)
            ok = 0
            for tag, res in zip(tags, results):
                if isinstance(res, ua.StatusCode):
                    log.error("cannot subscribe %s (%s): %s", tag.name, tag.node_id, res)
                else:
                    ok += 1
            if ok == 0:
                raise RuntimeError("all monitored items failed")
            log.info("subscribed to %d/%d tags", ok, len(tags))
            self.subscribed = ok
            self.connected.set()

            while not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    await client.check_connection()  # raises if a background task (watchdog, publish) died
                    # A closed socket (PLC reboot, runtime restart) is seen here at once.
                    # The watchdog would wait for a full request timeout first.
                    protocol = client.uaclient.protocol
                    if protocol is None or protocol.state == "closed":
                        raise ConnectionError("socket closed by server") from None
        finally:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001 - connection may already be gone
                pass
