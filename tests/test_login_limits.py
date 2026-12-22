"""Failed logins: no repeated attempts that end in (or prolong) the router's login lock, and errors that say why."""

from __future__ import annotations

from datetime import timedelta
import logging

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.udr7.const import DOMAIN

from .conftest import API, ENTRY_DATA, V2, calls, mock_router

LOGIN = "/api/auth/login"
USER_INPUT = {**ENTRY_DATA, "verify_ssl": False}


def _expired(mock: AiohttpClientMocker, url: str, login_status: int) -> None:
    """Session no longer accepted on `url`; the next login answers `login_status`."""
    mock.clear_requests()
    mock.get(url, status=401)
    mock_router(mock, clear=False, login_status=login_status)


async def _poll(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


async def test_rejected_login_is_not_repeated_by_commands(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> None:
    """After a rejected login, automations that keep sending commands must not try the wrong password each time."""
    _expired(aioclient_mock, f"{API}/stat/health", 403)
    await _poll(hass, setup)
    assert len(calls(aioclient_mock, "POST", LOGIN)) == 1
    for _ in range(5):
        with pytest.raises(HomeAssistantError) as err:
            await hass.services.async_call(DOMAIN, "block_client", {"mac": "aa:bb:cc:10:00:01"}, blocking=True)
        assert err.value.translation_key == "auth_failed"
    assert len(calls(aioclient_mock, "POST", LOGIN)) == 1
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]
    # Not for good: the account may be fine again without a new password (e.g. enabled again)
    mock_router(aioclient_mock)
    freezer.tick(timedelta(minutes=16))
    await hass.services.async_call(DOMAIN, "block_client", {"mac": "aa:bb:cc:10:00:01"}, blocking=True)
    assert len(calls(aioclient_mock, "POST", LOGIN)) == 1


async def test_parallel_requests_try_a_rejected_login_once(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """The rule requests run in parallel: each of them used to try the rejected password itself."""
    aioclient_mock.clear_requests()
    for path in ("firewall-policies", "trafficrules", "trafficroutes", "content-filtering", "qos-rules"):
        aioclient_mock.get(f"{V2}/{path}", status=401)
    mock_router(aioclient_mock, clear=False, login_status=403)
    setup.runtime_data._full_refresh = True
    await _poll(hass, setup)
    assert len(calls(aioclient_mock, "POST", LOGIN)) == 1


async def test_login_lock_is_waited_out(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> None:
    """HTTP 429 (too many logins): wait instead of trying again every 15 s, longer each time, no reauth."""
    _expired(aioclient_mock, f"{API}/stat/health", 429)
    for _ in range(4):  # one minute of polls
        await _poll(hass, setup)
        freezer.tick(timedelta(seconds=14))
    assert len(calls(aioclient_mock, "POST", LOGIN)) == 1
    assert "too many logins" in str(setup.runtime_data.last_exception.translation_placeholders)
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    freezer.tick(timedelta(seconds=5))
    await _poll(hass, setup)
    assert len(calls(aioclient_mock, "POST", LOGIN)) == 2
    freezer.tick(timedelta(seconds=90))
    await _poll(hass, setup)
    assert len(calls(aioclient_mock, "POST", LOGIN)) == 2
    freezer.tick(timedelta(seconds=40))
    mock_router(aioclient_mock)
    await _poll(hass, setup)
    assert setup.runtime_data.last_update_success


async def test_login_lock_honors_retry_after(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> None:
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{API}/stat/health", status=401)
    aioclient_mock.post(f"https://{ENTRY_DATA['host']}{LOGIN}", status=429, headers={"Retry-After": "300"})
    await _poll(hass, setup)
    freezer.tick(timedelta(seconds=290))
    await _poll(hass, setup)
    assert len(calls(aioclient_mock, "POST", LOGIN)) == 1
    freezer.tick(timedelta(seconds=15))
    await _poll(hass, setup)
    assert len(calls(aioclient_mock, "POST", LOGIN)) == 2


async def test_two_factor_account_starts_reauth(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """HTTP 499 = the account wants a second factor. Trying again every 15 s cannot help."""
    _expired(aioclient_mock, f"{API}/stat/health", 499)
    for _ in range(3):
        await _poll(hass, setup)
    assert len(calls(aioclient_mock, "POST", LOGIN)) == 1
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]


@pytest.mark.parametrize(("status", "error"), [(403, "invalid_auth"), (429, "login_locked"), (499, "two_factor")])
async def test_setup_form_says_why_the_login_failed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: int, error: str
) -> None:
    mock_router(aioclient_mock, login_status=status)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER}, data=USER_INPUT)
    assert result["errors"] == {"base": error}
    assert len(calls(aioclient_mock, "POST", LOGIN)) == 1


class _Records(logging.Handler):
    """Every record as text (CI runs without the caplog fixture)."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.text = ""

    def emit(self, record: logging.LogRecord) -> None:
        self.text += logging.Formatter().format(record) + "\n"


@pytest.mark.parametrize("login_status", [200, 403, 429, 499, 500])
async def test_password_never_logged(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, login_status: int
) -> None:
    mock_router(aioclient_mock, login_status=login_status)
    entry = MockConfigEntry(domain=DOMAIN, data={**ENTRY_DATA, "password": "top-secret-login"})
    entry.add_to_hass(hass)
    records = _Records()
    logger = logging.getLogger("custom_components.udr7")
    level = logger.level
    logger.addHandler(records)
    logger.setLevel(logging.DEBUG)
    try:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    finally:
        logger.removeHandler(records)
        logger.setLevel(level)
    assert records.text
    assert "top-secret-login" not in records.text
    assert "example-pass" not in records.text
    if login_status == 200:
        # Whoever logs or prints the data object does not leak the WiFi password either
        assert "example-pass" not in repr(entry.runtime_data.data)
