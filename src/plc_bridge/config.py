"""YAML configuration with ${ENV_VAR} expansion for secrets."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")

SECURITY_POLICIES = ("None", "Basic256Sha256", "Aes128Sha256RsaOaep", "Aes256Sha256RsaPss")
SECURITY_MODES = ("None", "Sign", "SignAndEncrypt")


class ConfigError(ValueError):
    pass


def _expand_env(text: str) -> str:
    """Replace ${VAR} or ${VAR:-default}. Unset vars without default become ''."""

    def repl(m: "re.Match[str]") -> str:
        return os.environ.get(m.group(1), m.group(2) if m.group(2) is not None else "")

    return _ENV_PATTERN.sub(repl, text)


@dataclass
class SecurityConfig:
    policy: str = "None"
    mode: str = "None"
    cert_dir: str = "certs"
    application_uri: str = "urn:plc-opcua-bridge:client"

    @property
    def enabled(self) -> bool:
        return self.policy != "None" and self.mode != "None"


@dataclass
class OpcUaConfig:
    endpoint: str
    username: Optional[str] = None
    password: Optional[str] = None
    security: SecurityConfig = field(default_factory=SecurityConfig)
    publishing_interval_ms: int = 500
    sampling_interval_ms: int = 250
    reconnect_delay_s: float = 5.0
    timeout_s: float = 10.0


@dataclass
class TagConfig:
    name: str
    node_id: str


@dataclass
class InfluxConfig:
    url: str
    token: str
    org: str
    bucket: str
    measurement: str = "plc"
    batch_size: int = 500
    flush_interval_s: float = 1.0
    max_buffer: int = 100_000


@dataclass
class Config:
    opcua: OpcUaConfig
    machine: str = "plc1"
    tags: List[TagConfig] = field(default_factory=list)
    browse_roots: List[str] = field(default_factory=list)
    influx: Optional[InfluxConfig] = None
    console: bool = False


def _require(d: Dict[str, Any], key: str, where: str) -> Any:
    if key not in d or d[key] in (None, ""):
        raise ConfigError(f"missing required key '{key}' in {where}")
    return d[key]


def parse_config(data: Dict[str, Any]) -> Config:
    if not isinstance(data, dict):
        raise ConfigError("config root must be a mapping")

    op = _require(data, "opcua", "root")
    sec_raw = op.get("security") or {}
    security = SecurityConfig(**sec_raw)
    if security.policy not in SECURITY_POLICIES:
        raise ConfigError(f"opcua.security.policy must be one of {SECURITY_POLICIES}")
    if security.mode not in SECURITY_MODES:
        raise ConfigError(f"opcua.security.mode must be one of {SECURITY_MODES}")
    if (security.policy == "None") != (security.mode == "None"):
        raise ConfigError("opcua.security.policy and mode must both be None or both be set")

    opcua = OpcUaConfig(
        endpoint=_require(op, "endpoint", "opcua"),
        username=op.get("username") or None,
        password=op.get("password") or None,
        security=security,
        publishing_interval_ms=int(op.get("publishing_interval_ms", 500)),
        sampling_interval_ms=int(op.get("sampling_interval_ms", 250)),
        reconnect_delay_s=float(op.get("reconnect_delay_s", 5.0)),
        timeout_s=float(op.get("timeout_s", 10.0)),
    )

    tags = []
    for i, t in enumerate(data.get("tags") or []):
        tags.append(TagConfig(name=_require(t, "name", f"tags[{i}]"), node_id=_require(t, "node_id", f"tags[{i}]")))
    names = [t.name for t in tags]
    if len(names) != len(set(names)):
        raise ConfigError("tag names must be unique")

    browse_roots = list(data.get("browse_roots") or [])
    if not tags and not browse_roots:
        raise ConfigError("configure at least one entry in 'tags' or 'browse_roots'")

    influx = None
    if data.get("influx"):
        i = data["influx"]
        influx = InfluxConfig(
            url=_require(i, "url", "influx"),
            token=_require(i, "token", "influx"),
            org=_require(i, "org", "influx"),
            bucket=_require(i, "bucket", "influx"),
            measurement=i.get("measurement", "plc"),
            batch_size=int(i.get("batch_size", 500)),
            flush_interval_s=float(i.get("flush_interval_s", 1.0)),
            max_buffer=int(i.get("max_buffer", 100_000)),
        )

        if influx.batch_size < 1 or influx.max_buffer < 1 or not 0 < influx.flush_interval_s < float("inf"):
            raise ConfigError("influx batch_size, max_buffer and flush_interval_s must be positive")

    return Config(
        opcua=opcua,
        machine=str(data.get("machine", "plc1")),
        tags=tags,
        browse_roots=browse_roots,
        influx=influx,
        console=bool(data.get("console", False)),
    )


def load_config(path: "str | Path") -> Config:
    text = Path(path).read_text(encoding="utf-8")
    return parse_config(yaml.safe_load(_expand_env(text)) or {})
