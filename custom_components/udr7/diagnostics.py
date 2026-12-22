"""Diagnostics download: the values read from the router, without account, names, addresses, serials and keys."""

from __future__ import annotations

from dataclasses import asdict
import ipaddress
import re
from typing import Any

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .const import CONF_FINGERPRINT, CONF_TRACKED_CLIENTS
from .coordinator import UdrConfigEntry

TO_REDACT = {
    CONF_HOST,
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_FINGERPRINT,
    CONF_TRACKED_CLIENTS,
    "mac",
    "gw_mac",
    "gw_name",
    "lan_ip",
    "gateways",
    "nameservers",
    "network",
    "ip",
    "serial",
    "hostname",
    "name",
    "essid",
    "x_passphrase",
    "passphrase",
    "wan_ip",
    "ipv6",
    "address",
    "latitude",
    "longitude",
    "city",
    "raw",
}

_MAC = re.compile(r"\b[0-9a-f]{2}(?:[:-][0-9a-f]{2}){5}\b", re.IGNORECASE)
_IPV4 = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])")
_IPV6 = re.compile(r"[0-9a-f:]*:[0-9a-f:]*:[0-9a-f:.]*", re.IGNORECASE)


def _hide_ipv6(match: re.Match[str]) -> str:
    try:
        ipaddress.IPv6Address(match[0].rstrip("."))
    except ValueError:
        return match[0]  # a time of day, for example
    return REDACTED


def _scrub(value: Any) -> Any:
    """Addresses inside any text: fields the key list does not know (other firmware) and error messages."""
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_scrub(v) for v in value]
    if isinstance(value, str):
        return _IPV6.sub(_hide_ipv6, _IPV4.sub(REDACTED, _MAC.sub(REDACTED, value)))
    return value


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: UdrConfigEntry) -> dict[str, Any]:
    coordinator = entry.runtime_data
    err = coordinator.last_exception
    error = str(err).replace(coordinator.client.host, REDACTED) if err else None
    data = coordinator.data
    summary: dict[str, Any] | None = None
    if data is not None:
        summary = {
            "health": async_redact_data(data.health, TO_REDACT),
            "devices": [
                async_redact_data(asdict(d), TO_REDACT) | {"model": d.model, "type": d.type}
                for d in data.devices.values()
            ],
            "clients": len(data.clients),
            "known_clients": len(data.known_clients),
            "wlans": len(data.wlans),
            "rules": {kind: len(rules) for kind, rules in data.rules.items()},
            "gateway_settings": sorted(data.gateway_settings),
            "critical_events": len(data.critical_events) if data.critical_events is not None else None,
            "network_version": data.sysinfo.get("version"),
            "network_app": async_redact_data(data.network_app, TO_REDACT),
        }
    result: dict[str, Any] = _scrub(
        {
            "entry": async_redact_data(dict(entry.data), TO_REDACT),
            "options": async_redact_data(dict(entry.options), TO_REDACT),
            "last_update_success": coordinator.last_update_success,
            "last_error": None if coordinator.last_update_success else error,
            "data": summary,
        }
    )
    return result
