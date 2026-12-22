"""Zertifikat-Pinning mit Reparatur, Ausfälle, Teilabfragen, Speedtest, neue Geräte, Diagnose."""

from __future__ import annotations

import asyncio
import copy
from datetime import timedelta
import hashlib
import json
import ssl
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.repairs import DOMAIN as REPAIRS_DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker, AiohttpClientMockResponse
from yarl import URL

from custom_components.udr7.api import UdrCertificateError, UdrClient, UdrError, format_fingerprint
from custom_components.udr7.const import DOMAIN, FAILED_POLLS_TOLERATED
from custom_components.udr7.diagnostics import async_get_config_entry_diagnostics

from .conftest import API, BASE, ENTRY_DATA, FINGERPRINT, GW, HOST, NOW, SW, V2, calls, fixture, mock_router

NEW_FINGERPRINT = "cd" * 32
# Echte Methode, bevor conftest sie für alle anderen Tests ersetzt
READ_FINGERPRINT = UdrClient.certificate_fingerprint
LATENCY = "sensor.dream_router_7_internet_latency"


async def _tick(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


async def _setup(hass: HomeAssistant, data: dict[str, Any] | None = None) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title="Dream Router 7", unique_id=GW, data=data or ENTRY_DATA)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _mismatch() -> aiohttp.ServerFingerprintMismatch:
    return aiohttp.ServerFingerprintMismatch(bytes.fromhex(FINGERPRINT), bytes.fromhex(NEW_FINGERPRINT), HOST, 443)


# --- Zertifikat ---------------------------------------------------------------------------------------------------


async def test_entry_remembers_certificate(hass: HomeAssistant, router: AiohttpClientMocker) -> None:
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data["fingerprint"] == FINGERPRINT
    assert entry.runtime_data.client.fingerprint == FINGERPRINT


async def test_certificate_unreadable_at_setup_retries(
    hass: HomeAssistant, router: AiohttpClientMocker, read_fingerprint: AsyncMock
) -> None:
    read_fingerprint.side_effect = UdrError("weg")
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_certificate_changed_creates_repair_and_fix_accepts_it(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, read_fingerprint: AsyncMock
) -> None:
    mock_router(aioclient_mock)
    entry = await _setup(hass, {**ENTRY_DATA, "fingerprint": FINGERPRINT})
    issue_id = f"cert_changed_{entry.entry_id}"
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{API}/stat/health", exc=_mismatch())
    mock_router(aioclient_mock, clear=False)
    await _tick(hass, entry)
    assert hass.states.get(LATENCY).state == STATE_UNAVAILABLE
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None and issue.is_fixable
    assert issue.translation_placeholders == {
        "name": "Dream Router 7",
        "old": format_fingerprint(FINGERPRINT),
        "new": format_fingerprint(NEW_FINGERPRINT),
    }
    read_fingerprint.return_value = NEW_FINGERPRINT
    assert await async_setup_component(hass, REPAIRS_DOMAIN, {})
    from custom_components.udr7.repairs import async_create_fix_flow

    flow = await async_create_fix_flow(hass, issue_id, issue.data)
    flow.hass = hass
    result = await flow.async_step_init()
    assert result["description_placeholders"]["new"] == format_fingerprint(NEW_FINGERPRINT)
    mock_router(aioclient_mock)
    result = await flow.async_step_confirm({})
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.data["fingerprint"] == NEW_FINGERPRINT
    # Wieder erreichbar: Reparatur verschwindet
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_certificate_ok_again_removes_repair(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    mock_router(aioclient_mock)
    entry = await _setup(hass, {**ENTRY_DATA, "fingerprint": FINGERPRINT})
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{API}/stat/health", exc=_mismatch())
    mock_router(aioclient_mock, clear=False)
    await _tick(hass, entry)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"cert_changed_{entry.entry_id}") is not None
    mock_router(aioclient_mock)
    await _tick(hass, entry)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"cert_changed_{entry.entry_id}") is None


async def test_certificate_repair_removed_with_the_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{API}/stat/health", exc=_mismatch())
    mock_router(aioclient_mock, clear=False)
    entry = await _setup(hass, {**ENTRY_DATA, "fingerprint": FINGERPRINT})
    issue = (DOMAIN, f"cert_changed_{entry.entry_id}")
    assert issue in ir.async_get(hass).issues
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert issue not in ir.async_get(hass).issues


@pytest.mark.parametrize(("remove_entry", "unreachable"), [(True, False), (False, True)])
async def test_repair_flow_aborts(
    hass: HomeAssistant, router: AiohttpClientMocker, read_fingerprint: AsyncMock, remove_entry: bool, unreachable: bool
) -> None:
    from custom_components.udr7.repairs import async_create_fix_flow

    entry = await _setup(hass, {**ENTRY_DATA, "fingerprint": FINGERPRINT})
    if remove_entry:
        await hass.config_entries.async_remove(entry.entry_id)
    if unreachable:
        read_fingerprint.side_effect = UdrError("weg")
    flow = await async_create_fix_flow(hass, "x", {"entry_id": entry.entry_id})
    flow.hass = hass
    result = await flow.async_step_init()
    assert result["reason"] == ("entry_removed" if remove_entry else "cannot_connect")


async def test_read_fingerprint_from_tls() -> None:
    der = b"zertifikat"
    ssl_object = MagicMock()
    ssl_object.getpeercert.return_value = der
    writer = MagicMock()
    writer.get_extra_info.return_value = ssl_object
    client = UdrClient(MagicMock(), HOST, "", "")
    with patch("asyncio.open_connection", AsyncMock(return_value=(MagicMock(), writer))):
        assert await READ_FINGERPRINT(client, ssl.create_default_context()) == hashlib.sha256(der).hexdigest()
    writer.close.assert_called_once()


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("192.0.2.1", ("192.0.2.1", 443)),
        ("192.0.2.1:8443", ("192.0.2.1", 8443)),
        ("unifi.example:8443", ("unifi.example", 8443)),
        ("[2001:db8::1]:8443", ("2001:db8::1", 8443)),
        ("[2001:db8::1]", ("2001:db8::1", 443)),
        ("2001:db8::1", ("2001:db8::1", 443)),
    ],
)
async def test_read_fingerprint_uses_port_from_host(host: str, expected: tuple[str, int]) -> None:
    """A port in the host field (UniFi OS behind 8443) is also used for the certificate, not a fixed 443."""
    writer = MagicMock()
    writer.get_extra_info.return_value.getpeercert.return_value = b"cert"
    connect = AsyncMock(return_value=(MagicMock(), writer))
    client = UdrClient(MagicMock(), host, "", "")
    with patch("asyncio.open_connection", connect):
        await READ_FINGERPRINT(client, ssl.create_default_context())
    assert connect.call_args.args == expected


@pytest.mark.parametrize("failure", ["connect", "no_cert"])
async def test_read_fingerprint_failures(failure: str) -> None:
    writer = MagicMock()
    writer.get_extra_info.return_value = None
    connect = AsyncMock(side_effect=OSError("weg")) if failure == "connect" else AsyncMock(return_value=(None, writer))
    client = UdrClient(MagicMock(), HOST, "", "")
    with patch("asyncio.open_connection", connect), pytest.raises(UdrError):
        await READ_FINGERPRINT(client, ssl.create_default_context())


# --- Ausfälle -------------------------------------------------------------------------------------------------------


async def _fail(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Poll until the tolerated failed polls are used up (the last one makes the entities unavailable)."""
    for _ in range(FAILED_POLLS_TOLERATED + 1):
        await _tick(hass, entry)


async def test_unreachable_and_back(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{API}/stat/health", status=502)
    await _fail(hass, setup)
    assert hass.states.get(LATENCY).state == STATE_UNAVAILABLE
    mock_router(aioclient_mock)
    await _tick(hass, setup)
    assert hass.states.get(LATENCY).state == "11.0"


async def test_login_rejected_starts_reauth(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{API}/stat/health", status=401)
    mock_router(aioclient_mock, clear=False, login_status=403)
    await _tick(hass, setup)
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]


async def test_session_still_rejected_is_unavailable(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """401 despite a fresh login (Network app still starting): unavailable, no reauth, no login per poll."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{API}/stat/health", status=401)
    mock_router(aioclient_mock, clear=False)
    await _fail(hass, setup)
    assert len(calls(aioclient_mock, "POST", "/api/auth/login")) == 1
    assert hass.states.get(LATENCY).state == STATE_UNAVAILABLE
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_parallel_401_logs_in_once(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """Die Regel-Abfragen laufen parallel in ein 401: genau eine neue Anmeldung."""
    first: set[str] = set()

    def expire_once(name: str) -> Any:
        async def _side_effect(method: str, url: URL, _data: Any) -> AiohttpClientMockResponse:
            if name not in first:
                first.add(name)
                await asyncio.sleep(0)
                return AiohttpClientMockResponse(method, url, status=401)
            return AiohttpClientMockResponse(method, url, json=fixture(name))

        return _side_effect

    aioclient_mock.clear_requests()
    for name, path in (("firewall_policies", "firewall-policies"), ("traffic_routes", "trafficroutes")):
        aioclient_mock.get(f"{V2}/{path}", side_effect=expire_once(name))
    mock_router(aioclient_mock, clear=False)
    setup.runtime_data._full_refresh = True
    await _tick(hass, setup)
    assert len(first) == 2
    assert len(calls(aioclient_mock, "POST", "/api/auth/login")) == 1


@pytest.mark.parametrize(
    ("response", "message"),
    [
        ({"exc": TimeoutError()}, "cannot connect"),
        ({"exc": aiohttp.ClientConnectionError("kaputt")}, "cannot connect"),
        ({"text": "<html>Anmeldeseite</html>"}, "no JSON response"),
        ({"status": 302, "headers": {"Location": "/login"}}, "HTTP 302"),
        ({"json": {"meta": {"rc": "error", "msg": "api.err.Invalid"}}}, "api.err.Invalid"),
    ],
)
async def test_request_failures(
    hass: HomeAssistant,
    setup: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    response: dict[str, Any],
    message: str,
) -> None:
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{API}/stat/health", **response)
    mock_router(aioclient_mock, clear=False)
    await _fail(hass, setup)
    assert hass.states.get(LATENCY).state == STATE_UNAVAILABLE
    assert message in str(setup.runtime_data.last_exception)


@pytest.mark.parametrize("exc", [TimeoutError(), aiohttp.ClientConnectionError("kaputt")])
async def test_login_unreachable(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, exc: Exception) -> None:
    aioclient_mock.post(f"{BASE}/api/auth/login", exc=exc)
    mock_router(aioclient_mock, clear=False)
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_side_endpoints_fail_softly(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Was diese Network-Version nicht kennt oder dem Konto verwehrt ist, lässt den Rest weiterlaufen."""
    mock_router(
        aioclient_mock,
        traffic_routes=404,
        content_filters=500,
        critical_events=403,
        system=403,
        known_clients=500,
        clients=500,
    )
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(LATENCY).state == "11.0"
    assert hass.states.get("switch.dream_router_7_route_example_route") is None
    assert hass.states.get("switch.dream_router_7_firewall_allow_example").state == STATE_ON
    assert hass.states.get("sensor.dream_router_7_critical_events_24_h").state == "unknown"
    app = hass.states.get("update.dream_router_7_unifi_network")
    assert app.state == STATE_OFF and app.attributes["installed_version"] == "10.6.106"


# --- Speedtest ------------------------------------------------------------------------------------------------------


async def test_speedtest_running_until_result(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> None:
    running = "binary_sensor.unifi_speedtest_in_progress"
    await hass.services.async_call("button", "press", {"entity_id": "button.unifi_run_speedtest"}, blocking=True)
    assert hass.states.get(running).state == STATE_ON
    # Neues Ergebnis in stat/health: läuft nicht mehr
    health = copy.deepcopy(fixture("health"))
    health["data"][2]["speedtest_lastrun"] = 1792671100
    mock_router(aioclient_mock, health=health)
    freezer.tick(timedelta(seconds=45))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(running).state == STATE_OFF


async def test_speedtest_gives_up(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> None:
    running = "binary_sensor.unifi_speedtest_in_progress"
    await hass.services.async_call("button", "press", {"entity_id": "button.unifi_run_speedtest"}, blocking=True)
    await _tick(hass, setup)
    assert hass.states.get(running).state == STATE_ON
    freezer.tick(timedelta(minutes=4))
    await _tick(hass, setup)
    assert hass.states.get(running).state == STATE_OFF


def _track_timers(timers: list[tuple[Any, timedelta]]) -> Any:
    def track(_hass: HomeAssistant, action: Any, interval: timedelta) -> Any:
        timers.append((action, interval))
        return lambda: None

    return patch("custom_components.udr7.switch.async_track_time_interval", side_effect=track)


async def test_auto_speedtest(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> None:
    """The switch checks every few minutes whether the router's last speed test is older than the interval. The
    timer is fired directly instead of waiting for the clock (otherwise the test depends on CI timing)."""
    freezer.move_to(dt_util.utc_from_timestamp(NOW))
    timers: list[tuple[Any, timedelta]] = []
    mock_router(aioclient_mock)  # last run in the fixture: almost 20 hours ago, interval 60 minutes
    with _track_timers(timers):
        await _setup(hass)
        assert [interval for _action, interval in timers] == [timedelta(minutes=5)]
        await timers[-1][0](dt_util.utcnow())
        await hass.async_block_till_done()
        assert {"cmd": "speedtest"} in calls(aioclient_mock, "POST", "cmd/devmgr")
        # A speed test is running: the timer starts no second one
        aioclient_mock.mock_calls.clear()
        await timers[-1][0](dt_util.utcnow())
        assert calls(aioclient_mock, "POST", "cmd/devmgr") == []
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": "switch.unifi_wan_auto_speedtest"}, blocking=True
        )
    assert hass.states.get("switch.unifi_wan_auto_speedtest").state == STATE_OFF


async def test_auto_speedtest_counts_from_last_run(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> None:
    """The interval counts from the router's last speed test, not from the start of Home Assistant: frequent
    restarts must not postpone it forever (it did not run for five days with a 12 hour interval)."""
    freezer.move_to(dt_util.utc_from_timestamp(NOW))
    health = copy.deepcopy(fixture("health"))
    health["data"][2]["speedtest_lastrun"] = NOW - 50 * 60
    timers: list[tuple[Any, timedelta]] = []
    mock_router(aioclient_mock, health=health)
    with _track_timers(timers):
        await _setup(hass)
        # Last run 50 minutes ago, interval 60 minutes: not due yet
        await timers[-1][0](dt_util.utcnow())
        await hass.async_block_till_done()
        assert calls(aioclient_mock, "POST", "cmd/devmgr") == []
        # 11 minutes later it is due, although Home Assistant has only been running for 11 minutes
        freezer.tick(timedelta(minutes=11))
        await timers[-1][0](dt_util.utcnow())
        await hass.async_block_till_done()
        assert calls(aioclient_mock, "POST", "cmd/devmgr") == [{"cmd": "speedtest"}]


async def test_speedtest_without_result(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """After a reboot the router has no speed test result (last run 0, rates 0): unknown, not 0 Mbit/s."""
    health = copy.deepcopy(fixture("health"))
    health["data"][2].update({"speedtest_lastrun": 0, "xput_down": 0, "xput_up": 0, "speedtest_ping": 0})
    mock_router(aioclient_mock, health=health)
    await _setup(hass)
    for entity_id in (
        "sensor.unifi_speedtest_download",
        "sensor.unifi_speedtest_upload",
        "sensor.unifi_speedtest_ping",
        "sensor.unifi_speedtest_last_run",
    ):
        assert hass.states.get(entity_id).state == "unknown", entity_id


# --- Geräte -----------------------------------------------------------------------------------------------------------


async def test_new_and_removed_device(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    devices = copy.deepcopy(fixture("devices"))
    new = copy.deepcopy(devices["data"][1])
    new.update({"_id": "ap2", "mac": "aa:bb:cc:00:00:04", "name": "U7 Pro"})
    devices["data"].append(new)
    mock_router(aioclient_mock, devices=devices)
    setup.runtime_data._full_refresh = True
    await _tick(hass, setup)
    assert hass.states.get("sensor.u7_pro_connected_clients").state == "5"

    # Switch abgebaut: seine Entitäten sind nicht verfügbar, sein Gerät darf gelöscht werden
    devices["data"] = [d for d in devices["data"] if d["mac"] != SW]
    mock_router(aioclient_mock, devices=devices)
    setup.runtime_data._full_refresh = True
    await _tick(hass, setup)
    assert hass.states.get("sensor.usw_flex_2_5g_cpu_load").state == STATE_UNAVAILABLE
    registry = dr.async_get(hass)
    from custom_components.udr7 import async_remove_config_entry_device

    switch = registry.async_get_device_by_identifier((DOMAIN, SW), setup.entry_id)
    hub = registry.async_get_device_by_identifier((DOMAIN, GW), setup.entry_id)
    ap = registry.async_get_device_by_identifier((DOMAIN, "aa:bb:cc:00:00:04"), setup.entry_id)
    assert switch and hub and ap
    assert await async_remove_config_entry_device(hass, setup, switch)
    assert not await async_remove_config_entry_device(hass, setup, hub)
    assert not await async_remove_config_entry_device(hass, setup, ap)


async def test_offline_device(hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    devices = copy.deepcopy(fixture("devices"))
    devices["data"][1]["state"] = 0
    mock_router(aioclient_mock, devices=devices)
    setup.runtime_data._full_refresh = True
    await _tick(hass, setup)
    assert hass.states.get("binary_sensor.u7_lite_online").state == STATE_OFF
    assert hass.states.get("sensor.u7_lite_cpu_load").state == STATE_UNAVAILABLE


async def test_started_steady(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> None:
    """Die Laufzeit kommt nicht im Takt der Abfrage: der Start bleibt, bis er sich wirklich ändert (Neustart)."""
    started = "sensor.dream_router_7_started"
    before = hass.states.get(started).state
    freezer.tick(timedelta(seconds=61))
    setup.runtime_data._full_refresh = True
    await _tick(hass, setup)
    assert hass.states.get(started).state == before

    devices = copy.deepcopy(fixture("devices"))
    devices["data"][0]["uptime"] = 60
    mock_router(aioclient_mock, devices=devices)
    setup.runtime_data._full_refresh = True
    await _tick(hass, setup)
    rebooted = (dt_util.utcnow() - timedelta(seconds=60)).replace(second=0, microsecond=0)
    assert hass.states.get(started).state == rebooted.isoformat()


# --- Diagnose -------------------------------------------------------------------------------------------------------


async def test_diagnostics_redacted(hass: HomeAssistant, setup: MockConfigEntry) -> None:
    data = await async_get_config_entry_diagnostics(hass, setup)
    text = json.dumps(data, default=str)
    assert data["entry"]["password"] == "**REDACTED**"
    assert data["data"]["rules"]["firewall_policy"] == 2
    assert data["data"]["devices"][0]["model"] == "UDMA67A"
    for secret in (HOST, "geheim", "aa:bb:cc", "203.0.113.7", "example-pass", "AABBCC", "Example Phone", "2001:db8"):
        assert secret not in text, secret


async def test_diagnostics_hide_network_details(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """stat/health carries more addresses and names than the fixtures; errors can name the resolved address."""
    health = fixture("health")
    wan = next(d for d in health["data"] if d["subsystem"] == "wan")
    wan |= {
        "gw_name": "Example Home",
        "gateways": ["203.0.113.1"],
        "nameservers": ["198.51.100.53", "2001:db8::53"],
        "additional": {"text": "up via 203.0.113.99 (aa:bb:cc:99:99:99)"},
    }
    next(d for d in health["data"] if d["subsystem"] == "lan")["lan_ip"] = "192.0.2.254"
    devices = fixture("devices")
    devices["data"][0]["port_table"][0]["network_name"] = "Kids room"
    mock_router(aioclient_mock, health=health, devices=devices)
    entry = await _setup(hass)
    entry.runtime_data.last_update_success = False
    entry.runtime_data.last_exception = UdrError(
        "Cannot connect to host unifi.example:443 ssl:False [Connect call failed ('192.0.2.77', 443), 2001:db8::77]"
    )
    data = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(data, default=str)
    for secret in ("Example Home", "203.0.113", "198.51.100", "2001:db8", "192.0.2", "aa:bb:cc", "Kids room"):
        assert secret not in text, secret
    # Still useful: versions and the reason of the error
    assert "Connect call failed" in data["last_error"]
    assert data["data"]["devices"][0]["version"] == "5.1.33"


@pytest.mark.parametrize(
    ("www_status", "gateway_status", "running"),
    [
        ("Idle", {"status_summary": 1, "rundate": 0}, False),
        ("Running", {}, True),
        # Nach einem fertigen Test meldet der Router „Success“, das Gerät status_summary 2 (Issue 1)
        ("Success", {"status_summary": 2, "rundate": 1792743123}, False),
        # Unbekannter Wert: entscheidet der Gerätedatensatz
        ("Whatever", {"status_summary": 1, "rundate": 1792743123}, True),
        ("Whatever", {"status_summary": 2, "rundate": 1792743123}, False),
        (None, {"status_summary": 1, "rundate": 0}, False),
        (None, {"status_summary": 1, "rundate": 1792671000}, True),
    ],
)
async def test_speedtest_running_from_router(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    www_status: str | None,
    gateway_status: dict[str, Any],
    running: bool,
) -> None:
    """Der Platzhalter im Gerätedatensatz (status_summary 1, rundate 0) heißt nicht, dass ein Test läuft."""
    health = copy.deepcopy(fixture("health"))
    if www_status is None:
        health["data"][2].pop("speedtest_status")
    else:
        health["data"][2]["speedtest_status"] = www_status
    devices = copy.deepcopy(fixture("devices"))
    devices["data"][0]["speedtest-status"] = gateway_status
    mock_router(aioclient_mock, health=health, devices=devices)
    await _setup(hass)
    assert hass.states.get("binary_sensor.unifi_speedtest_in_progress").state == (STATE_ON if running else STATE_OFF)


async def test_led_without_override(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Without a changed LED setting led_override is missing; led_state still shows the LED (issue 2).

    Access points and switches may report neither field (U7 Pro Wall) and still get their LED."""
    devices = copy.deepcopy(fixture("devices"))
    router = devices["data"][0]
    for key in ("led_override", "led_override_color", "led_override_color_brightness"):
        router.pop(key)
    router["led_state"] = {"pattern": "0", "tempo": 120}
    # Access point without led_state and led_override: LED on the site setting
    for key in ("led_override", "led_override_color", "led_override_color_brightness"):
        devices["data"][1].pop(key, None)
    # Firmware without UniFi OS ledSettings, so the console LED uses led_override as well
    system = fixture("system")
    del system["ledSettings"]
    mock_router(aioclient_mock, devices=devices, system=system)
    await _setup(hass)
    led = hass.states.get("light.dream_router_7_status_led")
    assert led is not None and led.state == STATE_ON and led.attributes["override"] == "default"
    ap_led = hass.states.get("light.u7_lite_status_led")
    assert ap_led is not None and ap_led.attributes["override"] == "default"
    aioclient_mock.mock_calls.clear()
    await hass.services.async_call("light", "turn_off", {"entity_id": "light.dream_router_7_status_led"}, blocking=True)
    assert calls(aioclient_mock, "PUT", "rest/device/gw0000000000000000000001") == [{"led_override": "off"}]


# --- Produktbilder --------------------------------------------------------------------------------------------------

CATALOG = {
    "devices": [
        {"sysid": "a67a", "icon": {"id": "icon-udr7", "resolutions": [[256, 256], [257, 257], [512, 512]]}},
        {"sysid": "a693", "icon": {"id": "icon-u7", "resolutions": [[128, 128]]}},
        {"sysid": "", "icon": {"id": "x", "resolutions": [[257, 257]]}},
        {"sysid": "ffff", "icon": {}},
        "kaputt",
    ]
}


async def test_device_pictures(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    from custom_components.udr7.catalog import CATALOG_URL

    aioclient_mock.get(CATALOG_URL, json=CATALOG)
    mock_router(aioclient_mock, clear=False)
    entry = await _setup(hass)
    await hass.async_block_till_done()
    update = hass.states.get("update.dream_router_7_firmware")
    assert update.attributes["entity_picture"].endswith("/icon-udr7_257x257.png")
    online = hass.states.get("binary_sensor.u7_lite_online")
    assert online.attributes["entity_picture"].endswith("/icon-u7_128x128.png")
    # Switch nicht im Katalog: kein Bild
    assert "entity_picture" not in hass.states.get("binary_sensor.usw_flex_2_5g_online").attributes
    # Zweiter Start: aus dem Speicher, ohne Download
    calls_before = len([c for c in aioclient_mock.mock_calls if str(c[1]) == CATALOG_URL])
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert len([c for c in aioclient_mock.mock_calls if str(c[1]) == CATALOG_URL]) == calls_before


async def test_files_removed_with_the_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
) -> None:
    """Seen MACs and saved ports go with their router, the shared picture list with the last one."""
    from custom_components.udr7.catalog import CATALOG_URL

    aioclient_mock.get(CATALOG_URL, json=CATALOG)
    mock_router(aioclient_mock, clear=False)
    entry = await _setup(hass)
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.usw_flex_2_5g_port_2"}, blocking=True)
    await hass.config_entries.async_unload(entry.entry_id)
    own = {f"{DOMAIN}.{entry.entry_id}.ports", f"{DOMAIN}.{entry.entry_id}.history"}
    assert own | {f"{DOMAIN}.catalog"} <= hass_storage.keys()
    other = MockConfigEntry(domain=DOMAIN, title="Other", unique_id="aa:bb:cc:00:00:99", data=ENTRY_DATA)
    other.add_to_hass(hass)
    await hass.config_entries.async_remove(entry.entry_id)
    freezer.tick(60)
    async_fire_time_changed(hass)  # no delayed save brings a file back
    await hass.async_block_till_done()
    assert not own & hass_storage.keys()
    assert f"{DOMAIN}.catalog" in hass_storage
    await hass.config_entries.async_remove(other.entry_id)
    assert not [key for key in hass_storage if key.startswith(f"{DOMAIN}.")]


async def test_device_pictures_offline(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    from custom_components.udr7.catalog import CATALOG_URL

    aioclient_mock.get(CATALOG_URL, exc=aiohttp.ClientConnectionError("offline"))
    mock_router(aioclient_mock, clear=False)
    await _setup(hass)
    await hass.async_block_till_done()
    assert "entity_picture" not in hass.states.get("binary_sensor.u7_lite_online").attributes


async def test_wlan_qr_code_rebuilt_in_executor(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """The QR code is rebuilt once the WiFi password changes, outside the event loop."""
    from homeassistant.components.image import async_get_image

    from custom_components.udr7 import image

    def qr_png(payload: str) -> bytes:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            built.append(payload)
            return payload.encode()
        raise AssertionError("qr_png runs in the event loop")

    built: list[str] = []
    # Real PNG once, the rest through the stand-in
    assert image.qr_png("WIFI:T:WPA;S:x;P:y;;").startswith(b"\x89PNG")
    entity_id = er.async_get(hass).async_get_or_create("image", DOMAIN, f"{GW}_wlan_wlan1_qr_code").entity_id
    mock_router(aioclient_mock)
    with patch.object(image, "qr_png", qr_png):
        entry = await _setup(hass)
        first = await async_get_image(hass, entity_id)
        assert b"P:example-pass;" in first.content
        updated = hass.states.get(entity_id).state

        # Same data again: no new image
        await _tick(hass, entry)
        assert len(built) == 1

        wlans = copy.deepcopy(fixture("wlans"))
        wlans["data"][0]["x_passphrase"] = "new-pass"
        mock_router(aioclient_mock, wlans=wlans)
        # WiFi settings are read every few rounds; a full refresh reads them now
        entry.runtime_data._full_refresh = True
        await _tick(hass, entry)
        assert len(built) == 2
        assert b"P:new-pass;" in (await async_get_image(hass, entity_id)).content
        assert hass.states.get(entity_id).state != updated


# --- Renamed in UniFi Network --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "item", "entity_id", "shown"),
    [
        ("wlans", 0, "switch.dream_router_7_wifi_example_wifi", "Dream Router 7 WiFi New name"),
        ("firewall_policies", 0, "switch.dream_router_7_firewall_allow_example", "Dream Router 7 Firewall New name"),
        (
            "port_forwards",
            0,
            "switch.dream_router_7_port_forward_example_forward",
            "Dream Router 7 Port forward New name",
        ),
    ],
)
async def test_new_name_without_reload(
    hass: HomeAssistant,
    setup: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    source: str,
    item: int,
    entity_id: str,
    shown: str,
) -> None:
    """The entity takes the new name; entity ID and history stay."""
    renamed = fixture(source)
    entry = (renamed["data"] if isinstance(renamed, dict) else renamed)[item]
    entry["name"] = "New name"
    mock_router(aioclient_mock, **{source: renamed})
    setup.runtime_data._full_refresh = True
    await _tick(hass, setup)
    assert hass.states.get(entity_id).attributes["friendly_name"] == shown
    registered = er.async_get(hass).async_get(entity_id)
    assert registered is not None and registered.original_name == shown.removeprefix("Dream Router 7 ")
    # A name of the user's own wins, also over the next one from UniFi
    er.async_get(hass).async_update_entity(entity_id, name="Mine")
    await hass.async_block_till_done()
    mine = hass.states.get(entity_id).attributes["friendly_name"]
    mock_router(aioclient_mock)
    setup.runtime_data._full_refresh = True
    await _tick(hass, setup)
    assert hass.states.get(entity_id).attributes["friendly_name"] == mine


async def test_new_port_and_device_name_and_firmware_without_reload(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    devices = fixture("devices")
    switch = next(d for d in devices["data"] if d["mac"] == SW)
    switch.update(name="Office switch", displayable_version="9.9.9")
    next(p for p in switch["port_table"] if p["port_idx"] == 2)["name"] = "Printer"
    entity_id = er.async_get(hass).async_get_entity_id("switch", DOMAIN, f"{SW}_port_2_enabled")
    assert entity_id is not None
    mock_router(aioclient_mock, devices=devices)
    setup.runtime_data._full_refresh = True
    await _tick(hass, setup)
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, SW), setup.entry_id)
    assert device is not None and (device.name, device.sw_version) == ("Office switch", "9.9.9")
    assert hass.states.get(entity_id).attributes["friendly_name"] == "Office switch Printer"


@pytest.mark.parametrize("result", ["port", "outage", "certificate"])
async def test_remove_while_a_poll_runs(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
    result: str,
) -> None:
    """The poll after a command ends after the removal: it brings neither a file nor a repair back."""
    mock_router(aioclient_mock)
    entry = await _setup(hass, {**ENTRY_DATA, "fingerprint": FINGERPRINT})
    coordinator = entry.runtime_data
    real = coordinator.client.health
    started, answer = asyncio.Event(), asyncio.Event()

    async def slow() -> Any:
        started.set()
        await answer.wait()
        if result == "certificate":
            raise UdrCertificateError(NEW_FINGERPRINT)
        health = copy.deepcopy(await real())
        if result == "outage":
            health["www"]["status"] = "error"
        return health

    with patch.object(coordinator.client, "health", slow):
        command = hass.async_create_task(
            hass.services.async_call("switch", "turn_off", {"entity_id": "switch.usw_flex_2_5g_port_2"}, blocking=True)
        )
        await started.wait()
        await hass.config_entries.async_remove(entry.entry_id)
        answer.set()
        await asyncio.gather(command, return_exceptions=True)
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert not [key for key in hass_storage if key.startswith(f"{DOMAIN}.")]
    assert not [key for key in ir.async_get(hass).issues if key[0] == DOMAIN]
