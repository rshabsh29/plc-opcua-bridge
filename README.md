# plc-opcua-bridge

[![CI](https://github.com/rshabsh29/plc-opcua-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/rshabsh29/plc-opcua-bridge/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.8%E2%80%933.12-blue)
![License](https://img.shields.io/badge/license-MIT-green)

Stream live tags from a **CODESYS PLC** (or any OPC UA server) into **InfluxDB** and view them in **Grafana**.
It runs on the same industrial PC as the PLC runtime and needs no extra gateway hardware.

```mermaid
flowchart LR
    subgraph IPC["Industrial PC (Linux)"]
        PLC["CODESYS Control<br/>for Linux SL"] -- "OPC UA<br/>Basic256Sha256<br/>SignAndEncrypt" --> B["plc-bridge<br/>(Python, asyncio)"]
    end
    B -- "line protocol<br/>batched, buffered" --> I[("InfluxDB 2")]
    I --> G["Grafana dashboard"]
```

## Features

- **Secure by default.** Supports OPC UA `Sign` / `SignAndEncrypt` (Basic256Sha256, Aes128/256), creates the client certificate itself, and supports user login.
- **Subscriptions instead of polling.** The PLC sends only changed values, so the runtime does very little extra work.
- **Automatic tag discovery.** Point it at a GVL and every variable, including struct members, becomes a tag. No hand-written node lists.
- **Survives restarts.** It reconnects when the PLC reboots or the runtime restarts, and queues up to 100,000 points in SQLite by default, including across bridge restarts.
- **Doesn't disturb the PLC.** The systemd unit runs it at low CPU and IO priority, with a memory limit and sandboxing.
- **CODESYS simulator included.** Copies the CODESYS address space, so you can develop, test and demo without hardware.
- **Ready-made Grafana dashboard.** Latest values, trends, state timeline, and live bridge diagnostics.
- **Tested.** Real end-to-end tests against the simulator, including the encrypted connection and PLC restarts.

## Quick start (no PLC needed)

```bash
git clone https://github.com/rshabsh29/plc-opcua-bridge && cd plc-opcua-bridge
python3 -m venv .venv && .venv/bin/pip install -e .

.venv/bin/plc-bridge-sim &                      # simulated CODESYS on :4840
.venv/bin/plc-bridge run -c config.sim.yaml     # prints live values
```

```
2026-12-14T19:28:40.314+00:00  GVL_Bridge.rTankLevel                    55.698
2026-12-14T19:28:40.314+00:00  GVL_Bridge.bPumpRunning                  True
2026-12-14T19:28:40.315+00:00  GVL_Bridge.sState                        'FILLING'
2026-12-14T19:28:40.315+00:00  GVL_Bridge.stMotor.rSpeed                1449.85
```

Full stack with dashboards (Docker):

```bash
cp .env.example .env        # set the passwords and token
docker compose --profile sim --profile bridge up -d
# Use config.sim.yaml as config.yaml with the influx section enabled
# Grafana: http://localhost:3000  (admin / GRAFANA_ADMIN_PASSWORD)
```

## Connect a real CODESYS PLC

### 1. PLC project

1. Add the demo code in [`plc/`](plc/) (`GVL_Bridge`, `ST_Motor`, `PRG_TankSim` in a 100 ms task), or use your own GVLs.
2. **Application → Add Object → Symbol Configuration**. Tick **Support OPC UA features** and select the variables to publish.
3. Download and start the application. The OPC UA server only serves symbols once an application with a symbol configuration is running.

### 2. Runtime OPC UA settings

These live in `/etc/codesyscontrol/CODESYSControl_User.cfg`:

```ini
[CmpOPCUAServer]
NetworkPort=4843
SECURITY.CommunicationMode=SIGNED_AND_ENCRYPTED
SECURITY.Activation=ACTIVATED
```

Set `opcua.endpoint` and `opcua.security` in `config.yaml` to match: `SIGNED_AND_ENCRYPTED` means `Basic256Sha256` + `SignAndEncrypt`.

### 3. Trust the bridge's certificate

```bash
cp config.example.yaml config.yaml && cp .env.example .env   # edit both
plc-bridge gen-cert -c config.yaml      # creates certs/client_cert.der
plc-bridge browse -c config.yaml        # first try is rejected: cert goes to quarantine
```

In CODESYS: **Device → Security Screen → Devices**, connect to the PLC and find the `plc-opcua-bridge` certificate under **Quarantined**. Move it to **Trusted**. If user management is on, create an OPC UA user and put it in `OPCUA_USER` / `OPCUA_PASSWORD`.

### 4. Find tags and run

```bash
plc-bridge browse -c config.yaml                  # tree with node ids
plc-bridge browse -c config.yaml --leaves         # every leaf as ready-to-paste YAML
plc-bridge run -c config.yaml
```

CODESYS node ids look like this: `ns=4;s=|var|CODESYS Control for Linux SL.Application.GVL_Bridge.rTankLevel`.

## Run as a service on the IPC

```bash
sudo useradd --system --home /opt/plc-opcua-bridge plcbridge
sudo mkdir -p /opt/plc-opcua-bridge && sudo cp -r . /opt/plc-opcua-bridge
cd /opt/plc-opcua-bridge && sudo python3 -m venv .venv && sudo .venv/bin/pip install .
sudo mkdir -p certs && sudo chown -R plcbridge: certs config.yaml .env
sudo cp deploy/plc-bridge.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now plc-bridge
journalctl -u plc-bridge -f
```

## Configuration

See [`config.example.yaml`](config.example.yaml); every key is documented there. Secrets are read from the environment with `${VAR}` or `${VAR:-default}`.

| Key | Purpose |
|---|---|
| `opcua.endpoint` | `opc.tcp://host:port` of the PLC |
| `opcua.security.policy` / `mode` | `None`, or `Basic256Sha256` with `Sign` / `SignAndEncrypt` |
| `browse_roots` | Nodes to subscribe recursively (e.g. a GVL) |
| `tags` | Single node ids with friendly names |
| `influx` | InfluxDB v2 URL, token, org, bucket, batching |
| `console` | Print every change to stdout |

## v1.1 monitoring and outage recovery

Run the bridge as usual. In a second terminal, follow the local snapshot even when
InfluxDB is unavailable or the simulator is running in console-only mode.

```bash
watch -n 2 cat state/health.json
```

The snapshot refreshes every five seconds. Check the age of `heartbeat` before
trusting a saved snapshot. A stopped process leaves its last file behind.
Times are Unix seconds. `last_sample` records local receipt time and `last_write`
records the latest successful InfluxDB request, including heartbeats. Counters
reset at startup. `bad_quality` counts samples with a non-good OPC UA status.

With InfluxDB enabled, the bridge also writes a separate `bridge_health`
measurement tagged by machine. Heartbeats bypass the sample queue so a backlog
cannot replay old health reports. The top row of **PLC overview** uses the last
20 seconds regardless of the trend time range. A connected session with zero
tag updates can be normal. Missing heartbeats indicate a gap anywhere between
the bridge and Grafana. Check local status for the session, queue depth, write
failures and uptime. The bundled dashboard assumes bucket `plc`.

### Storage and limits

Use one private, writable directory per running instance. Set
`PLC_BRIDGE_STATE_DIR` to override the default `./state`. The systemd unit uses
`/var/lib/plc-bridge` and Compose mounts the named volume `bridge-state` at
`/app/state`. Update the unit or recreate the container when upgrading.
The SQLite files contain plaintext sample values. Keep the volume across upgrades.

The bridge commits each encoded sample to `queue.sqlite3` before sending it.
After a restart it resumes in insertion order with original timestamps. A crash
after delivery but before acknowledgement can replay points. SQLite uses WAL
with NORMAL synchronization, so sudden power loss can lose recent commits.
Pending data prevents switching machines, URLs, organizations, buckets or
measurements in the same directory. Drain the queue first or use a new directory.

- `influx.max_buffer` limits pending points. Overflow and lowering the limit
  evict the oldest entries. Size it for peak updates per second times outage seconds.
- HTTP 400 and 422 discard the rejected batch and count it as dropped.
  Other failures retain the batch for retry. Check credentials on 401 or 403.
- `dropped` counts queue evictions and rejected entries. An evicted point
  may still arrive if its request was already in flight.

## Data model in InfluxDB

```
plc,machine=ipc1,tag=GVL_Bridge.rTankLevel value=55.7,good=true 1765740520314000000
plc,machine=ipc1,tag=GVL_Bridge.sState     text="FILLING",good=true 1765740520315000000
```

- Numbers and BOOLs go to the float field `value` and strings to `text`. That way no two tags ever cause a field type conflict.
- Timestamps are the PLC's **source timestamps**, not the time the bridge received the value.
- `good` holds the OPC UA status quality.

## Development

```bash
pip install -e ".[dev]"
pytest -q          # starts simulators on free ports; no PLC or Docker needed
ruff check .
```

```
src/plc_bridge/
  opcua_client.py   connect, security, discovery, subscription, reconnect
  influx.py         line protocol encoding, batching and retries
  spool.py          persistent SQLite queue
  diagnostics.py    local status and InfluxDB heartbeat
  simulator.py      CODESYS-style OPC UA server with a tank process
  config.py         YAML + env var config, validation
  cli.py            run / browse / gen-cert
plc/                matching IEC 61131-3 Structured Text
grafana/            provisioned datasource and dashboard
deploy/             hardened systemd unit
```

## Roadmap

- [ ] Write-back of setpoints (with an allow-list)
- [ ] MQTT / Sparkplug B output
- [ ] Deadband filtering per tag
- [ ] OPC UA alarms & conditions → Grafana annotations
- [ ] MCP server so an AI assistant can query machine state

## License

MIT
