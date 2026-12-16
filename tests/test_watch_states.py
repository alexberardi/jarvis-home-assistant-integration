"""watch_states (SDK 0.32.0): each entity whose shown state changes, from one state_changed subscription."""

import asyncio
import json

import ha_shared.home_assistant_service as svc
from device_managers.home_assistant.manager import HomeAssistantDeviceManager
from ha_shared.home_assistant_service import HomeAssistantService


def changed(entity_id, old, new):
    st = lambda v: None if v is None else {"state": v[0], "attributes": v[1]}
    return {"type": "event", "event": {"event_type": "state_changed",
                                       "data": {"entity_id": entity_id, "old_state": st(old), "new_state": st(new)}}}


class _FakeHA:
    """Home Assistant's handshake and subscription, then the given events, then a drop."""

    def __init__(self, events):
        self._out = [json.dumps({"type": "auth_required"})]
        self._events = events
        self.sent = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def send(self, raw):
        msg = json.loads(raw)
        self.sent.append(msg)
        if msg["type"] == "auth":
            self._out.append(json.dumps({"type": "auth_ok", "ha_version": "2026.12"}))
        elif msg["type"] == "subscribe_events":
            self._out.append(json.dumps({"id": msg["id"], "type": "result", "success": True, "result": None}))
            self._out.extend(json.dumps(e) for e in self._events)

    async def recv(self):
        if not self._out:
            raise ConnectionError("dropped")
        return self._out.pop(0)


def _watch(monkeypatch, connections, want):
    import websockets

    monkeypatch.setattr(HomeAssistantService, "_instance", None)
    HomeAssistantService(base_url="http://ha.test:8123", api_key="token", ws_url="ws://ha.test:8123/api/websocket")
    monkeypatch.setattr(svc, "_WATCH_RETRY_SECONDS", 0)
    fakes = [_FakeHA(events) for events in connections]
    plays = iter(fakes)
    monkeypatch.setattr(websockets, "connect", lambda *a, **k: next(plays))

    async def run():
        got = []
        gen = HomeAssistantDeviceManager().watch_states()
        async for entity_id in gen:
            got.append(entity_id)
            if len(got) == want:
                await gen.aclose()
        return got

    return asyncio.run(asyncio.wait_for(run(), 5)), fakes


def test_only_a_change_get_state_shows_counts(monkeypatch):
    got, fakes = _watch(monkeypatch, [[
        changed("light.kitchen", ("off", {}), ("on", {"brightness": 255})),
        changed("sensor.outside", ("4.1", {"unit_of_measurement": "°C"}), ("4.1", {"unit_of_measurement": "°C", "friendly_name": "Out"})),
        {"type": "result", "id": 99, "success": True},
        changed("sensor.outside", ("4.1", {"unit_of_measurement": "°C"}), ("4.3", {"unit_of_measurement": "°C"})),
        changed("switch.new_plug", None, ("off", {})),
        changed("switch.new_plug", ("off", {}), None),
    ]], want=4)
    assert got == ["light.kitchen", "sensor.outside", "switch.new_plug", "switch.new_plug"]
    assert [m["type"] for m in fakes[0].sent] == ["auth", "subscribe_events"]
    assert fakes[0].sent[1]["event_type"] == "state_changed"


def test_it_reconnects_after_a_drop(monkeypatch):
    got, fakes = _watch(monkeypatch, [
        [changed("light.kitchen", ("off", {}), ("on", {}))],
        [changed("light.kitchen", ("on", {}), ("off", {}))],
    ], want=2)
    assert got == ["light.kitchen", "light.kitchen"]
    assert len(fakes[1].sent) == 2  # signed in and subscribed again
