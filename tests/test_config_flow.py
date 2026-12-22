"""Einrichtung, Neu anmelden, Neu konfigurieren, Optionen."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import aiohttp
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.aiohttp_client import async_create_clientsession
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.udr7.api import UdrError
from custom_components.udr7.const import DOMAIN

from .conftest import API, BASE, ENTRY_DATA, FINGERPRINT, GW, HOST, PHONE, fixture, mock_router


async def _start(hass: HomeAssistant) -> str:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    return str(result["flow_id"])


async def test_user_flow(hass: HomeAssistant, router: AiohttpClientMocker) -> None:
    result = await hass.config_entries.flow.async_configure(await _start(hass), ENTRY_DATA)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Dream Router 7"
    assert result["data"] == {**ENTRY_DATA, "fingerprint": FINGERPRINT}
    assert result["options"] == {"speedtest_minutes": 1440, "verify_ssl": False}
    assert result["result"].unique_id == GW


@pytest.mark.parametrize(("login_status", "error"), [(403, "invalid_auth"), (500, "cannot_connect")])
async def test_user_flow_errors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, login_status: int, error: str
) -> None:
    mock_router(aioclient_mock, login_status=login_status)
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, ENTRY_DATA)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    mock_router(aioclient_mock)  # danach klappt es
    result = await hass.config_entries.flow.async_configure(flow_id, ENTRY_DATA)
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("devices", "error"),
    [
        (403, "no_permission"),
        ({"meta": {"rc": "error", "msg": "api.err.NoSiteContext"}, "data": []}, "unknown_site"),
        ({"meta": {"rc": "ok"}, "data": []}, "no_gateway"),
    ],
)
async def test_user_flow_device_errors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, devices: Any, error: str
) -> None:
    mock_router(aioclient_mock, devices=devices)
    result = await hass.config_entries.flow.async_configure(await _start(hass), ENTRY_DATA)
    assert result["errors"] == {"base": error}


@pytest.mark.parametrize("typed", [f"https://{HOST}", f" {HOST}/ ", f"HTTPS://{HOST}/network/default/dashboard"])
async def test_user_flow_host_as_url(hass: HomeAssistant, router: AiohttpClientMocker, typed: str) -> None:
    """The address copied from the browser (with https:// or a path) is reduced to the host name."""
    result = await hass.config_entries.flow.async_configure(await _start(hass), {**ENTRY_DATA, "host": typed})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["host"] == HOST
    assert [c for c in router.mock_calls if str(c[1]) == f"{BASE}/api/auth/login"]


async def test_reconfigure_host_as_url(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    result = await setup.start_reconfigure_flow(hass)
    mock_router(aioclient_mock)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**ENTRY_DATA, "host": f"{BASE}/"})
    assert result["reason"] == "reconfigure_successful"
    assert setup.data["host"] == HOST
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(setup.entry_id)


async def test_already_configured_updates_host(hass: HomeAssistant, router: AiohttpClientMocker) -> None:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=GW, data={**ENTRY_DATA, "host": "192.0.2.99"})
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_configure(await _start(hass), ENTRY_DATA)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data["host"] == HOST


async def test_user_flow_certificate_unreadable(
    hass: HomeAssistant, router: AiohttpClientMocker, read_fingerprint: AsyncMock
) -> None:
    read_fingerprint.side_effect = UdrError("weg")
    result = await hass.config_entries.flow.async_configure(await _start(hass), ENTRY_DATA)
    assert result["errors"] == {"base": "cannot_connect"}
    # Zugangsdaten gingen nirgendwohin
    assert not [c for c in router.mock_calls if str(c[1]).endswith("/api/auth/login")]


async def test_user_flow_verify_ssl(hass: HomeAssistant, router: AiohttpClientMocker) -> None:
    with patch("custom_components.udr7.async_create_clientsession", wraps=async_create_clientsession) as session:
        result = await hass.config_entries.flow.async_configure(await _start(hass), {**ENTRY_DATA, "verify_ssl": True})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == ENTRY_DATA
    assert result["options"] == {"speedtest_minutes": 1440, "verify_ssl": True}
    assert session.call_args.kwargs["verify_ssl"] is True
    assert isinstance(session.call_args.kwargs["cookie_jar"], aiohttp.DummyCookieJar)
    # Flow check: released by us (detach); entry setup: released by HA on unload
    assert [c.kwargs["auto_cleanup"] for c in session.call_args_list] == [False, True]


async def test_reauth(hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    result = await setup.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    mock_router(aioclient_mock, login_status=403)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": "ha-user", "password": "falsch"}
    )
    assert result["errors"] == {"base": "invalid_auth"}
    mock_router(aioclient_mock)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": "ha-user", "password": "neu"}
    )
    assert result["reason"] == "reauth_successful"
    assert setup.data["password"] == "neu"
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(setup.entry_id)


async def test_reauth_certificate_changed(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    result = await setup.start_reauth_flow(hass)
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        f"{BASE}/api/auth/login", exc=aiohttp.ServerFingerprintMismatch(b"\xab" * 32, b"\xcd" * 32, HOST, 443)
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": "ha-user", "password": "neu"}
    )
    assert result["errors"] == {"base": "cert_changed"}
    await hass.config_entries.async_unload(setup.entry_id)


async def test_reconfigure(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker, read_fingerprint: AsyncMock
) -> None:
    result = await setup.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    # Unter der Adresse antwortet ein anderer Router
    other = fixture("devices")
    other["data"][0]["mac"] = "11:22:33:44:55:66"
    mock_router(aioclient_mock, devices=other)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ENTRY_DATA)
    assert result["reason"] == "wrong_device"

    result = await setup.start_reconfigure_flow(hass)
    mock_router(aioclient_mock, login_status=500)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ENTRY_DATA)
    assert result["errors"] == {"base": "cannot_connect"}
    mock_router(aioclient_mock)
    read_fingerprint.return_value = "cd" * 32
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**ENTRY_DATA, "password": "neu"})
    assert result["reason"] == "reconfigure_successful"
    assert setup.data["fingerprint"] == "cd" * 32
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(setup.entry_id)


async def test_options(hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    result = await hass.config_entries.options.async_init(setup.entry_id)
    assert result["type"] is FlowResultType.FORM
    # Auswahl: Clients mit Namen, auch nicht verbundene; der ausgewählte TV ohne Namen bleibt wählbar
    schema = result["data_schema"].schema
    selector = next(v for k, v in schema.items() if k == "tracked_clients")
    options = {o["value"]: o["label"] for o in selector.config["options"]}
    assert options[PHONE] == f"Example Phone ({PHONE})"
    assert options["aa:bb:cc:10:00:03"] == "Old Tablet (aa:bb:cc:10:00:03)"
    assert "aa:bb:cc:10:00:02" in options

    user_input = {
        # typed like Windows shows it, and twice: stored once, as UniFi reports MAC addresses
        "tracked_clients": [PHONE, "AA-BB-CC-10-00-01"],
        "away_seconds": 120,
        "speedtest_minutes": 30,
        "expected_download": 200,
        "expected_upload": 50,
        "tolerance": 10,
        "new_devices_wired": True,
        "verify_ssl": False,
    }
    result = await hass.config_entries.options.async_configure(result["flow_id"], user_input)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert setup.options["tracked_clients"] == [PHONE]
    await hass.async_block_till_done()
    assert hass.states.get("sensor.dream_router_7_download_vs_contract").state == "faster"
    assert hass.states.get("sensor.dream_router_7_upload_vs_contract").state == "slower"
    auto = hass.states.get("switch.unifi_wan_auto_speedtest")
    assert auto is not None and auto.attributes["interval_minutes"] == 30
    # TV nicht mehr ausgewählt: seine Entitäten verschwinden nach dem Neuladen nicht von selbst, sind aber weg
    assert hass.states.get("device_tracker.tv") is None or hass.states.get("device_tracker.tv").state == "unavailable"


async def test_options_verify_ssl_checked(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    result = await hass.config_entries.options.async_init(setup.entry_id)
    mock_router(aioclient_mock, login_status=500)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"away_seconds": 300, "speedtest_minutes": 60, "tolerance": 10, "verify_ssl": True},
    )
    assert result["errors"] == {"base": "cannot_connect"}
    assert API  # gleiche Basis wie in den anderen Tests


async def test_options_while_setup_retries(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Router unreachable at startup (setup retrying): Configure still opens, with the stored clients only.

    Otherwise the user could not change Verify certificate to get the setup working (hacs/default#13238).
    """
    from homeassistant.config_entries import ConfigEntryState

    mock_router(aioclient_mock, login_status=500)
    entry = MockConfigEntry(
        domain=DOMAIN, title="Dream Router 7", unique_id=GW, data=ENTRY_DATA, options={"tracked_clients": [PHONE]}
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    selector = next(v for k, v in result["data_schema"].schema.items() if k == "tracked_clients")
    assert [o["value"] for o in selector.config["options"]] == [PHONE]


async def test_reauth_leaves_reload_to_update_listener(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """HA 2026.12: a flow must not reload an entry that has an update listener; the listener reloads it once."""
    coordinator = setup.runtime_data
    result = await setup.start_reauth_flow(hass)
    mock_router(aioclient_mock)
    with patch.object(
        hass.config_entries, "async_schedule_reload", wraps=hass.config_entries.async_schedule_reload
    ) as reload:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"username": "ha-user", "password": "neu"}
        )
        await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    reload.assert_not_called()
    assert setup.state is ConfigEntryState.LOADED
    assert setup.runtime_data is not coordinator  # reloaded by the listener
    await hass.config_entries.async_unload(setup.entry_id)


async def test_reauth_reloads_entry_whose_setup_failed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Without a running entry there is no update listener: the flow itself starts the setup again."""
    mock_router(aioclient_mock, login_status=403)
    entry = MockConfigEntry(domain=DOMAIN, title="Dream Router 7", unique_id=GW, data=ENTRY_DATA)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flow = next(f for f in hass.config_entries.flow.async_progress() if f["context"]["source"] == "reauth")
    mock_router(aioclient_mock)
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"username": "ha-user", "password": "neu"})
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.state is ConfigEntryState.LOADED
    await hass.config_entries.async_unload(entry.entry_id)


async def test_reconfigure_unchanged_reloads(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """Saving the same data changes nothing, so no listener fires; the entry still reloads (a retry)."""
    coordinator = setup.runtime_data
    result = await setup.start_reconfigure_flow(hass)
    mock_router(aioclient_mock)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ENTRY_DATA)
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert setup.state is ConfigEntryState.LOADED
    assert setup.runtime_data is not coordinator
    await hass.config_entries.async_unload(setup.entry_id)


async def test_options_refuse_client_without_mac(hass: HomeAssistant, setup: MockConfigEntry) -> None:
    """A typed name would become a client that never matches; the rest of the form stays filled in."""
    result = await hass.config_entries.options.async_init(setup.entry_id)
    typed = {"tracked_clients": [PHONE, "Mum's phone"], "away_seconds": 600, "speedtest_minutes": 30, "tolerance": 10}
    result = await hass.config_entries.options.async_configure(result["flow_id"], typed)
    assert result["errors"] == {"tracked_clients": "invalid_mac"}
    defaults = {str(key): key.default() for key in result["data_schema"].schema}
    assert defaults["away_seconds"] == 600
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**typed, "tracked_clients": [PHONE, "AA-BB-CC-DD-EE-99"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert setup.options["tracked_clients"] == [PHONE, "aa:bb:cc:dd:ee:99"]
    await hass.async_block_till_done()
