import asyncio
from datetime import datetime, timezone

import httpx

from plc_bridge.config import InfluxConfig
from plc_bridge.influx import InfluxWriter, encode_line
from plc_bridge.opcua_client import Sample

TS = datetime(2026, 1, 1, tzinfo=timezone.utc)
TS_NS = 1767225600000000000


def s(value, tag="GVL.x", good=True):
    return Sample(tag, value, TS, good)


def test_float_line():
    assert encode_line("plc", "ipc1", s(1.5)) == f"plc,machine=ipc1,tag=GVL.x value=1.5,good=true {TS_NS}"


def test_bool_and_int_become_float():
    assert " value=1.0," in encode_line("plc", "m", s(True))
    assert " value=42.0," in encode_line("plc", "m", s(42))


def test_string_and_escaping():
    line = encode_line("plc", "line 1", s('say "hi"', tag="a,b=c", good=False))
    assert line == f'plc,machine=line\\ 1,tag=a\\,b\\=c text="say \\"hi\\"",good=false {TS_NS}'


def test_unsupported_values_skipped():
    assert encode_line("plc", "m", s([1, 2])) is None
    assert encode_line("plc", "m", s(float("nan"))) is None
    assert encode_line("plc", "m", s(None)) is None


def _cfg(**kw):
    return InfluxConfig(url="http://influx:8086", token="tok", org="o", bucket="b", **kw)


async def test_writer_posts_batches():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(204)

    w = InfluxWriter(_cfg(), "m", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    for i in range(3):
        w.add(s(float(i)))
    assert await w.flush()
    assert w.written == 3
    req = seen[0]
    assert req.headers["Authorization"] == "Token tok"
    assert req.url.params["bucket"] == "b" and req.url.params["precision"] == "ns"
    assert req.content.decode().count("\n") == 2


async def test_writer_keeps_data_while_influx_down():
    up = {"ok": False}

    def handler(req):
        if not up["ok"]:
            raise httpx.ConnectError("down")
        return httpx.Response(204)

    w = InfluxWriter(_cfg(), "m", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    w.add(s(1.0))
    w.add(s(2.0))
    assert not await w.flush()
    assert len(w._buf) == 2  # nothing lost
    up["ok"] = True
    assert await w.flush()
    assert w.written == 2


async def test_buffer_limit_drops_oldest():
    transport = httpx.MockTransport(lambda r: httpx.Response(204))
    w = InfluxWriter(_cfg(max_buffer=2), "m", httpx.AsyncClient(transport=transport))
    for v in (1.0, 2.0, 3.0):
        w.add(s(v))
    assert w.dropped == 1
    assert "value=2.0" in w._buf[0]


async def test_run_flushes_on_stop():
    got = []
    w = InfluxWriter(
        _cfg(flush_interval_s=10), "m",
        httpx.AsyncClient(transport=httpx.MockTransport(lambda r: got.append(r) or httpx.Response(204))),
    )
    stop = asyncio.Event()
    task = asyncio.ensure_future(w.run(stop))
    w.add(s(1.0))
    stop.set()
    w._wake.set()
    await asyncio.wait_for(task, 5)
    assert w.written == 1
