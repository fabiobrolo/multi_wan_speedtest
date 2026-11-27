"""Binary sensor platform for Multi WAN Speedtest connectivity monitoring."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

if TYPE_CHECKING:
    from . import MultiWanConfigEntry
from .const import CONF_FRIENDLY_NAME, CONF_ID
from .coordinator import MultiWanCoordinator
from .entity import MultiWanBaseEntity

CONNECTIVITY_DESCRIPTION = BinarySensorEntityDescription(
    key="connectivity",
    translation_key="connectivity",
    device_class=BinarySensorDeviceClass.CONNECTIVITY,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MultiWanConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up binary sensors from a config entry."""
    coordinator: MultiWanCoordinator = entry.runtime_data.coordinator
    entities: list[WanConnectivitySensor] = []

    for link in coordinator.links:
        entities.append(
            WanConnectivitySensor(
                coordinator=coordinator,
                entry_id=entry.entry_id,
                link_id=str(link[CONF_ID]),
                link_name=str(link[CONF_FRIENDLY_NAME]),
                description=CONNECTIVITY_DESCRIPTION,
            )
        )

    async_add_entities(entities)


class WanConnectivitySensor(MultiWanBaseEntity, BinarySensorEntity):
    """Binary sensor indicating WAN link connectivity status."""

    entity_description: BinarySensorEntityDescription

    def __init__(
        self,
        coordinator: MultiWanCoordinator,
        entry_id: str,
        link_id: str,
        link_name: str,
        description: BinarySensorEntityDescription = CONNECTIVITY_DESCRIPTION,
    ) -> None:
        """Initialize the connectivity binary sensor."""
        super().__init__(coordinator, entry_id, link_id, link_name)
        self.entity_description = description
        self._attr_unique_id = f"wan_{entry_id}_{link_id}_{description.key}"

    @property
    def is_on(self) -> bool:
        """Return True if WAN is connected and operational."""
        data = self.coordinator.data or {}
        link_data = data.get(self.link_id)
        if not link_data:
            return True
        return bool(link_data.get("connected", True))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return diagnostic attributes for this connection."""
        attrs = super().extra_state_attributes
        data = self.coordinator.data or {}
        link_data = data.get(self.link_id, {})

        last_error = link_data.get("last_error")
        if last_error:
            attrs["last_error"] = last_error

        isp = link_data.get("isp")
        if isp:
            attrs["isp"] = isp

        ip = link_data.get("external_ip")
        if ip:
            attrs["external_ip"] = ip

        attrs["consecutive_failures"] = link_data.get("consecutive_failures", 0)

        for ts_key in ("last_online", "offline_since"):
            val = link_data.get(ts_key)
            if val is not None:
                attrs[ts_key] = val.isoformat() if hasattr(val, "isoformat") else val

        return attrs

