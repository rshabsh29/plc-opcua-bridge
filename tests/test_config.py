import pytest

from plc_bridge.config import ConfigError, load_config, parse_config


def base(**over):
    d = {"opcua": {"endpoint": "opc.tcp://localhost:4840"}, "browse_roots": ["ns=4;s=x"]}
    d.update(over)
    return d


def test_minimal_defaults():
    cfg = parse_config(base())
    assert cfg.opcua.security.enabled is False
    assert cfg.influx is None
    assert cfg.machine == "plc1"


def test_requires_tags_or_roots():
    with pytest.raises(ConfigError, match="at least one"):
        parse_config({"opcua": {"endpoint": "opc.tcp://x:4840"}})


def test_security_must_be_consistent():
    with pytest.raises(ConfigError, match="both"):
        parse_config(base(opcua={"endpoint": "e", "security": {"policy": "Basic256Sha256", "mode": "None"}}))


def test_unknown_policy():
    with pytest.raises(ConfigError, match="policy"):
        parse_config(base(opcua={"endpoint": "e", "security": {"policy": "Basic128", "mode": "Sign"}}))


def test_duplicate_tag_names():
    tags = [{"name": "a", "node_id": "ns=1;i=1"}, {"name": "a", "node_id": "ns=1;i=2"}]
    with pytest.raises(ConfigError, match="unique"):
        parse_config(base(tags=tags))


def test_env_expansion(tmp_path, monkeypatch):
    monkeypatch.setenv("INFLUX_TOKEN", "s3cret")
    monkeypatch.delenv("MACHINE_NAME", raising=False)
    p = tmp_path / "c.yaml"
    p.write_text(
        "machine: ${MACHINE_NAME:-ipc7}\n"
        "opcua: {endpoint: 'opc.tcp://h:4840'}\n"
        "browse_roots: ['ns=4;s=x']\n"
        "influx: {url: 'http://i:8086', token: '${INFLUX_TOKEN}', org: o, bucket: b}\n"
    )
    cfg = load_config(p)
    assert cfg.machine == "ipc7"
    assert cfg.influx.token == "s3cret"


def test_example_configs_parse(monkeypatch):
    monkeypatch.setenv("INFLUX_TOKEN", "t")
    load_config("config.example.yaml")
    load_config("config.sim.yaml")
