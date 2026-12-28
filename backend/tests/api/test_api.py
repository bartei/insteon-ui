import pytest
from fastapi.testclient import TestClient

from insteon_ui.api.app import create_app
from insteon_ui.config import AppConfig, DeviceConfig, HubConfig
from insteon_ui.protocol.address import InsteonAddress
from insteon_ui.services.manager import InsteonManager
from insteon_ui.transport.simhub import SimDevice, SimulatedHub


@pytest.fixture
def client(tmp_path):
    sim = SimulatedHub("11.11.11")
    sim.add_device(SimDevice(InsteonAddress("22.33.44")))
    config = AppConfig(
        hub=HubConfig(kind="sim"),
        modem_address="11.11.11",
        data_dir=str(tmp_path),  # never the repo's ./data
        devices=[
            DeviceConfig(name="lamp", address="22.33.44", model="2477D"),
            DeviceConfig(name="modem", address="11.11.11", model="2413U"),
        ],
    )
    mgr = InsteonManager(config, stream_factory=lambda: sim)
    app = create_app(mgr)
    with TestClient(app) as c:
        c.sim = sim
        yield c


def test_status_and_devices(client):
    r = client.get("/api/system/status")
    assert r.status_code == 200 and r.json()["connected"] is True
    assert r.json()["devices"] == 2
    devs = client.get("/api/devices").json()
    assert {d["name"] for d in devs} == {"lamp", "modem"}


def test_device_on_off(client):
    assert client.post("/api/devices/lamp/on", json={"level": 50}).json()["ok"]
    assert client.sim.devices["22.33.44"].level == 50
    assert client.post("/api/devices/lamp/off").json()["ok"]
    assert client.sim.devices["22.33.44"].level == 0


def test_unknown_device_404(client):
    assert client.post("/api/devices/nope/off").status_code == 404
    assert client.get("/api/devices/nope/aldb").status_code == 404


def test_read_aldb(client):
    r = client.get("/api/devices/lamp/aldb")
    assert r.status_code == 200
    body = r.json()
    assert body["device"] == "lamp" and len(body["records"]) == 1


def test_link_discover_unlink(client):
    r = client.post("/api/links", json={"controller": "lamp", "responder": "modem", "group": 5})
    assert r.json()["ok"]
    found = client.get("/api/discover").json()
    assert any(x["address"] == "22.33.44" for x in found)
    r2 = client.request("DELETE", "/api/links",
                        json={"controller": "lamp", "responder": "modem", "group": 5})
    assert r2.json()["ok"]


def test_writing_with_an_outdated_list_is_a_conflict(client):
    client.post("/api/aldb/read/device/lamp")
    client.sim.devices["22.33.44"].set_record(0x0FFF, 0xE2, 7, "11.11.11", [3, 28, 7])
    slot = {"offset": "0x0fff", "addr": "11.11.11", "group": 9, "type": 0xE2, "data": [3, 28, 9]}
    for message in ("nothing written to lamp", "outdated"):  # the second time it is known
        r = client.post("/api/devices/lamp/aldb/slots", json={"slots": [slot]})
        assert r.status_code == 409 and message in r.json()["detail"]
        assert "make the change again" in r.json()["detail"]


def test_safe_mode_blocks_link(client):
    client.app.state.manager.read_only = True
    r = client.post("/api/links", json={"controller": "lamp", "responder": "modem", "group": 5})
    assert r.status_code == 423
    # turning safe mode off lets the write through
    assert client.put("/api/system/safe-mode", json={"enabled": False}).json()["ok"]
    r2 = client.post("/api/links", json={"controller": "lamp", "responder": "modem", "group": 5})
    assert r2.json()["ok"]


def test_scenes_and_events(client):
    assert client.post("/api/scenes/on", json={"group": 5}).json()["ok"]
    assert client.post("/api/scenes/off", json={"group": 5}).json()["ok"]
    events = client.get("/api/events?limit=50").json()
    assert isinstance(events, list) and len(events) > 0


def test_websocket_command(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"action": "device_on", "name": "lamp", "level": 99})
        ack = None
        for _ in range(20):
            msg = ws.receive_json()
            if msg.get("type") == "ack":
                ack = msg
                break
        assert ack is not None and ack["ok"] is True
    assert client.sim.devices["22.33.44"].level == 99


def test_websocket_unknown_action(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"action": "bogus"})
        for _ in range(20):
            msg = ws.receive_json()
            if msg.get("type") == "error":
                assert "unknown action" in msg["detail"]
                return
        raise AssertionError("no error response received")
