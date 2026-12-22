"""UniFi Dream Router 7: Gateway, WLAN, Firewall, Clients und angeschlossene UniFi-Geräte lokal steuern."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import aiohttp
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME, CONF_VERIFY_SSL, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr, issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_create_clientsession, async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.ssl import get_default_no_verify_context

from .api import UdrClient, UdrError
from .catalog import async_remove_catalog
from .const import CONF_FINGERPRINT, CONF_SITE, DEFAULT_SITE, DOMAIN, STORAGE_VERSION
from .coordinator import UdrConfigEntry, UdrCoordinator, cert_issue_id
from .entity import client_device_info, hub_device_info, hub_identifier, registry_kwargs, tracked_clients
from .services import async_setup_services

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.DEVICE_TRACKER,
    Platform.EVENT,
    Platform.IMAGE,
    Platform.LIGHT,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TEXT,
    Platform.TIME,
    Platform.UPDATE,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


def create_client(
    hass: HomeAssistant, data: Mapping[str, Any], *, verify_ssl: bool = False, auto_cleanup: bool = False
) -> UdrClient:
    # Self-signed certificate of UniFi OS: by default no CA check, only the remembered certificate (fingerprint in
    # entry.data); with the option "verify certificate" the normal CA check.
    # Each client gets its own session without a cookie jar: HA's shared session would keep the TOKEN cookie of a
    # login for host names and send it along, so another login on the same host (config flow, reauth, reconfigure)
    # would swap the session of a running entry (same finding as the HACS review of UNAS, hacs/default#13228).
    # The entry setup passes auto_cleanup=True: HA then detaches the session when the entry unloads (also after a
    # failed setup). Everywhere else (config flow) call client.detach() when done; HA replaces close() of these
    # sessions with a warning.
    session = async_create_clientsession(
        hass, verify_ssl=verify_ssl, auto_cleanup=auto_cleanup, cookie_jar=aiohttp.DummyCookieJar()
    )
    try:
        return UdrClient(
            session,
            data[CONF_HOST],
            data[CONF_USERNAME],
            data[CONF_PASSWORD],
            data.get(CONF_SITE, DEFAULT_SITE),
            verify_ssl=verify_ssl,
            fingerprint=data.get(CONF_FINGERPRINT),
            owns_session=True,
        )
    except Exception:
        session.detach()  # e.g. a broken fingerprint in entry.data
        raise


async def async_read_fingerprint(hass: HomeAssistant, host: str) -> str:
    """Fingerabdruck des Zertifikats, das der Router gerade zeigt (zum Merken bei Einrichtung oder Reparatur)."""
    client = UdrClient(async_get_clientsession(hass, verify_ssl=False), host, "", "")
    return await client.certificate_fingerprint(get_default_no_verify_context())


def verify_ssl_option(entry: UdrConfigEntry) -> bool:
    return bool(entry.options.get(CONF_VERIFY_SSL, False))


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: UdrConfigEntry) -> bool:
    verify_ssl = verify_ssl_option(entry)
    if not verify_ssl and not entry.data.get(CONF_FINGERPRINT):
        try:
            fingerprint = await async_read_fingerprint(hass, entry.data[CONF_HOST])
        except UdrError as err:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN, translation_key="unreachable", translation_placeholders={"error": str(err)}
            ) from err
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_FINGERPRINT: fingerprint})
    client = create_client(hass, entry.data, verify_ssl=verify_ssl, auto_cleanup=True)
    # Made in the entry setup: HA detaches the session when the entry unloads (also after a failed setup)
    coordinator = UdrCoordinator(hass, entry, client)
    await coordinator.async_load_storage()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    registry = dr.async_get(hass)
    device = registry.async_get_or_create(
        config_entry_id=entry.entry_id, **registry_kwargs(hub_device_info(coordinator))
    )
    coordinator.device_id = device.id

    @callback
    def _update_devices() -> None:
        # Name and firmware on the device pages follow UniFi without a reload (no change, no write)
        for unifi_device in coordinator.data.devices.values():
            ident = hub_identifier(coordinator) if unifi_device.is_gateway else (DOMAIN, unifi_device.mac)
            if (known := registry.async_get_device_by_identifier(ident, entry.entry_id)) is None:
                continue
            registry.async_update_device(
                known.id,
                name=unifi_device.name or known.name,
                sw_version=unifi_device.version or known.sw_version,
            )

    entry.async_on_unload(coordinator.async_add_listener(_update_devices))
    # Client devices before the platforms: up to HA 2026.10 a device_tracker is disabled while no device has its MAC
    for mac in tracked_clients(entry):
        registry.async_get_or_create(
            config_entry_id=entry.entry_id, **registry_kwargs(client_device_info(coordinator, mac))
        )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Produktbilder kommen aus dem Internet; der Start wartet nicht darauf
    entry.async_create_background_task(hass, coordinator.async_load_pictures(), "udr7 device pictures")
    # Changed options (clients, speed test, certificate) and data (address, account from the config flow) apply
    # after the reload; since HA 2026.12 the config flow leaves reloading a running entry to this listener
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: UdrConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: UdrConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: UdrConfigEntry) -> None:
    """Removed router: delete its files (seen MAC addresses, outages, port settings) and its repair notice."""
    ir.async_delete_issue(hass, DOMAIN, cert_issue_id(entry))
    for name in ("ports", "history"):
        await Store[dict[str, Any]](hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}.{name}").async_remove()
    if not any(
        other.entry_id != entry.entry_id for other in hass.config_entries.async_entries(DOMAIN, include_ignore=False)
    ):
        await async_remove_catalog(hass)


async def async_remove_config_entry_device(hass: HomeAssistant, entry: UdrConfigEntry, device: dr.DeviceEntry) -> bool:
    """Abgebaute UniFi-Geräte und nicht mehr ausgewählte Clients dürfen weg, der Router selbst nicht."""
    data = entry.runtime_data.data
    if hub_identifier(entry.runtime_data) in device.identifiers:
        return False
    if any(domain == DOMAIN and ident in data.devices for domain, ident in device.identifiers):
        return False
    tracked = set(tracked_clients(entry))
    return not any(kind == dr.CONNECTION_NETWORK_MAC and mac in tracked for kind, mac in device.connections)
