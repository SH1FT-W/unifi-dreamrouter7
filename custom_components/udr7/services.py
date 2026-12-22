"""Aktionen für beliebige Clients per MAC (nicht nur die in den Optionen ausgewählten): sperren, freigeben,
neu verbinden, Gast freischalten."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.device_registry import format_mac
import voluptuous as vol

from .const import DOMAIN
from .coordinator import UdrConfigEntry, UdrCoordinator

ATTR_CONFIG_ENTRY = "config_entry_id"
ATTR_MAC = "mac"
ATTR_MINUTES = "minutes"

_BASE = {vol.Optional(ATTR_CONFIG_ENTRY): cv.string, vol.Required(ATTR_MAC): cv.string}
SCHEMA = vol.Schema(_BASE)
GUEST_SCHEMA = vol.Schema({**_BASE, vol.Optional(ATTR_MINUTES): vol.All(vol.Coerce(int), vol.Range(min=1))})


def _entry(hass: HomeAssistant, call: ServiceCall) -> UdrConfigEntry:
    """Chosen entry; without a choice the only one.

    A router that exists but is not loaded (unreachable at startup, failed login) gets its own message, so the
    user is not asked to choose a router when there is only one.
    """
    entries: list[UdrConfigEntry] = hass.config_entries.async_entries(DOMAIN)
    if entry_id := call.data.get(ATTR_CONFIG_ENTRY):
        entries = [e for e in entries if e.entry_id == entry_id]
        if not entries:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="entry_not_found")
    loaded = [e for e in entries if e.state is ConfigEntryState.LOADED]
    if not loaded:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="entry_not_loaded")
    if len(loaded) != 1:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="entry_not_found")
    return loaded[0]


def _mac(call: ServiceCall) -> str:
    mac = format_mac(str(call.data[ATTR_MAC]).strip())
    if len(mac) != 17:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_mac")
    return mac


def _handler(
    hass: HomeAssistant, action: Callable[[UdrCoordinator, ServiceCall, str], Awaitable[None]]
) -> Callable[[ServiceCall], Coroutine[Any, Any, None]]:
    async def handle(call: ServiceCall) -> None:
        coordinator = _entry(hass, call).runtime_data
        await action(coordinator, call, _mac(call))

    return handle


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    for name, schema, action in (
        ("block_client", SCHEMA, lambda c, _call, mac: c.async_block_client(mac, True)),
        ("unblock_client", SCHEMA, lambda c, _call, mac: c.async_block_client(mac, False)),
        ("reconnect_client", SCHEMA, lambda c, _call, mac: c.async_command(lambda: c.client.reconnect_client(mac))),
        (
            "authorize_guest",
            GUEST_SCHEMA,
            lambda c, call, mac: c.async_command(lambda: c.client.authorize_guest(mac, call.data.get(ATTR_MINUTES))),
        ),
        ("unauthorize_guest", SCHEMA, lambda c, _call, mac: c.async_command(lambda: c.client.unauthorize_guest(mac))),
    ):
        hass.services.async_register(DOMAIN, name, _handler(hass, action), schema=schema)
