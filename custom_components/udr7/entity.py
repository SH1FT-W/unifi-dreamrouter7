"""Gemeinsame Basis: der Dream Router ist das Hauptgerät, Access Points und Switches hängen als Untergeräte darunter
(je MAC), Clients bekommen ein eigenes Gerät über ihre MAC (verschmilzt mit Geräten anderer Integrationen)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo, format_mac
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import Client, Device, Rule, UdrData, Wlan
from .const import CONF_TRACKED_CLIENTS, DOMAIN, LEGACY_ENTITY_IDS, MANUFACTURER
from .coordinator import UdrConfigEntry, UdrCoordinator


def entry_key(entry: UdrConfigEntry) -> str:
    """Eindeutiger Schlüssel des Eintrags: MAC des Gateways, sonst die Eintrags-ID."""
    return entry.unique_id or entry.entry_id


def hub_identifier(coordinator: UdrCoordinator) -> tuple[str, str]:
    return (DOMAIN, entry_key(coordinator.config_entry))


def _device_info(fields: dict[str, Any]) -> DeviceInfo:
    """DeviceInfo in one go: up to HA 2026.11 a TypedDict, since 2026.12 a dataclass where setting items afterwards
    is deprecated (stops working in 2027.12). Typed loosely because both are built from keyword arguments."""
    factory: Callable[..., DeviceInfo] = DeviceInfo
    return factory(**fields)


def device_info(coordinator: UdrCoordinator, device: Device) -> DeviceInfo:
    """Device in HA: the gateway is the hub, all others hang below it via via_device."""
    hub = device.is_gateway
    fields: dict[str, Any] = {
        "identifiers": {hub_identifier(coordinator) if hub else (DOMAIN, device.mac)},
        "connections": {(dr.CONNECTION_NETWORK_MAC, device.mac)},
        "manufacturer": MANUFACTURER,
        "name": device.name,
        "model": device.shortname,
        "model_id": device.model,
        "serial_number": str(device.raw.get("serial") or "") or None,
        "sw_version": device.version or None,
    }
    if hub:
        fields["configuration_url"] = f"https://{coordinator.client.host}/network/{coordinator.client.site}/dashboard"
    elif coordinator.device_id:
        fields["via_device_id"] = coordinator.device_id
    return _device_info(fields)


def registry_kwargs(info: DeviceInfo) -> dict[str, Any]:
    """Set fields of a DeviceInfo for device_registry.async_get_or_create: a dataclass with as_dict() since HA
    2026.12 (unpacking it is deprecated, 2027.12), a plain dict before."""
    as_dict = getattr(info, "as_dict", None)
    return as_dict() if callable(as_dict) else dict(info)


def hub_device_info(coordinator: UdrCoordinator) -> DeviceInfo:
    gateway = coordinator.data.gateway
    if gateway is not None:
        return device_info(coordinator, gateway)
    return DeviceInfo(identifiers={hub_identifier(coordinator)}, manufacturer=MANUFACTURER)


def client_device_info(coordinator: UdrCoordinator, mac: str) -> DeviceInfo:
    """Device of a chosen client, by its MAC (HA attaches the device_tracker there too)."""
    client = coordinator.data.clients.get(mac) or coordinator.data.known_clients.get(mac)
    fields: dict[str, Any] = {
        "connections": {(dr.CONNECTION_NETWORK_MAC, mac)},
        "name": client.display_name if client else mac,
    }
    if coordinator.device_id:
        fields["via_device_id"] = coordinator.device_id
    return _device_info(fields)


class NamedInUnifi(CoordinatorEntity[UdrCoordinator]):
    """Entity whose name contains a name given in UniFi Network (WiFi network, rule, port); a new one applies right
    away, without a reload."""

    def _unifi_name(self) -> dict[str, str] | None:
        """Current placeholders for the entity name; None without such a name or while the item is gone."""
        raise NotImplementedError

    @callback
    def _handle_coordinator_update(self) -> None:
        placeholders = self._unifi_name()
        if placeholders is not None and placeholders != self.translation_placeholders:
            self._attr_translation_placeholders = placeholders
            # Entity.name is a cached property that new placeholders do not invalidate
            self.__dict__.pop("name", None)
            if self.registry_entry is not None:
                # Original name in the registry; the entity ID and a name set by the user stay
                er.async_get(self.hass).async_update_entity(self.entity_id, original_name=self.name)
        super()._handle_coordinator_update()


class UdrEntity(CoordinatorEntity[UdrCoordinator]):
    """Gehört zum Dream Router selbst (Werte des ganzen Netzes)."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: UdrCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry_key(coordinator.config_entry)}_{key}"
        if legacy := LEGACY_ENTITY_IDS.get(key):
            # Nur beim ersten Anlegen wirksam (und nur, wenn UniFi Network Plus die ID nicht mehr belegt)
            self.entity_id = legacy
        self._attr_device_info = hub_device_info(coordinator)


class WlanEntity(NamedInUnifi, UdrEntity):
    """Belongs to one WiFi network; `suffix` and `key` tell its entities apart."""

    def __init__(self, coordinator: UdrCoordinator, wlan: Wlan, key: str, suffix: str = "") -> None:
        super().__init__(coordinator, f"wlan_{wlan.id}{suffix}")
        self._attr_translation_key = key
        self._attr_translation_placeholders = {"name": wlan.name}
        self._id = wlan.id

    @property
    def wlan(self) -> Wlan | None:
        return self.coordinator.data.wlans.get(self._id)

    def _unifi_name(self) -> dict[str, str] | None:
        return {"name": self.wlan.name} if self.wlan else None

    @property
    def available(self) -> bool:
        return super().available and self.wlan is not None


class DeviceEntity(NamedInUnifi):
    """Gehört zu einem UniFi-Gerät (Gateway, Access Point, Switch); fehlt es, ist die Entität nicht verfügbar."""

    _attr_has_entity_name = True
    _idx: int = 0  # port number (from 1) for the entities of a port

    def __init__(
        self,
        coordinator: UdrCoordinator,
        device: Device,
        key: str,
        translation_key: str | None = None,
        placeholders: dict[str, str] | None = None,
    ) -> None:
        """`key` macht die unique_id eindeutig („port_3_speed“), `translation_key` benennt („port_speed“)."""
        super().__init__(coordinator)
        self._mac = device.mac
        self._attr_translation_key = translation_key or key
        if placeholders:
            self._attr_translation_placeholders = placeholders
        self._attr_unique_id = f"{device.mac}_{key}"
        self._attr_device_info = device_info(coordinator, device)

    @property
    def device(self) -> Device | None:
        return self.coordinator.data.devices.get(self._mac)

    def _unifi_name(self) -> dict[str, str] | None:
        device = self.device
        port = device.ports.get(self._idx) if device else None
        return {"port": port.name} if port is not None else None

    @property
    def available(self) -> bool:
        device = self.device
        return super().available and device is not None and device.online


class RuleEntity(NamedInUnifi):
    """Eine schaltbare Einstellung (Firewall-Regel, Richtlinie, Filter …) am Dream Router."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: UdrCoordinator, rule: Rule) -> None:
        super().__init__(coordinator)
        self._kind = rule.kind
        self._id = rule.id
        self._attr_translation_key = rule.kind
        self._attr_translation_placeholders = {"name": rule.name}
        self._attr_unique_id = f"{entry_key(coordinator.config_entry)}_{rule.kind}_{rule.id}"
        self._attr_device_info = hub_device_info(coordinator)

    @property
    def rule(self) -> Rule | None:
        return self.coordinator.data.rules.get(self._kind, {}).get(self._id)

    def _unifi_name(self) -> dict[str, str] | None:
        return {"name": self.rule.name} if self.rule else None

    @property
    def available(self) -> bool:
        return super().available and self.rule is not None


class ClientEntity(CoordinatorEntity[UdrCoordinator]):
    """Gehört zu einem ausgewählten Client (Optionen); dessen Gerät hängt über die MAC an."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: UdrCoordinator, mac: str, key: str) -> None:
        super().__init__(coordinator)
        self._mac = mac
        self._attr_translation_key = key
        self._attr_unique_id = f"client_{mac}_{key}"
        self._attr_device_info = client_device_info(coordinator, mac)

    @property
    def client(self) -> Client | None:
        """Verbundener Client, sonst der bekannte Eintrag (Name, Sperre)."""
        data = self.coordinator.data
        return data.clients.get(self._mac) or data.known_clients.get(self._mac)


def normalize_mac(value: object) -> str:
    """MAC as UniFi reports it (aa:bb:cc:dd:ee:ff), also when typed as AA-BB-CC-DD-EE-FF or aabbccddeeff."""
    return format_mac(str(value).strip()).lower()


def tracked_clients(entry: UdrConfigEntry) -> list[str]:
    return list(dict.fromkeys(normalize_mac(mac) for mac in entry.options.get(CONF_TRACKED_CLIENTS, [])))


def device_keys(data: UdrData) -> Iterable[str]:
    return data.devices.keys()


def rule_keys(kind: str) -> Callable[[UdrData], Iterable[str]]:
    return lambda data: data.rules.get(kind, {}).keys()


def track_new_items(
    coordinator: UdrCoordinator,
    keys: Callable[[UdrData], Iterable[str]],
    create: Callable[[set[str]], Iterable[Entity]],
    add: Callable[[list[Entity]], None],
) -> Callable[[], None]:
    """Entitäten für neu auftauchende Geräte, WLANs und Regeln nachlegen (auch zur Laufzeit)."""
    known: set[str] = set()

    @callback
    def _check() -> None:
        new = set(keys(coordinator.data)) - known
        if new:
            known.update(new)
            if entities := list(create(new)):
                add(entities)

    _check()
    return coordinator.async_add_listener(_check)
