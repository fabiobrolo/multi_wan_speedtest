"""Sensor platform for Multi WAN Speedtest metrics."""
from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfDataRate,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

if TYPE_CHECKING:
    from . import MultiWanConfigEntry
from .const import CONF_FRIENDLY_NAME, CONF_ID
from .coordinator import MultiWanCoordinator
from .entity import MultiWanBaseEntity

SENSOR_DESCRIPTIONS: tuple[SensorEntityDescription, ...] = (
    # --- Primary Performance Metrics ---
    SensorEntityDescription(
        key="down_mbps",
        translation_key="down_mbps",
        native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
    ),
    SensorEntityDescription(
        key="up_mbps",
        translation_key="up_mbps",
        native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
    ),
    SensorEntityDescription(
        key="ping",
        translation_key="ping",
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key="perf_down",
        translation_key="perf_down",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key="perf_up",
        translation_key="perf_up",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key="last_updated",
        translation_key="last_updated",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    # --- Diagnostic & DDNS Telemetry (Disabled by Default) ---
    SensorEntityDescription(
        key="external_ip",
        translation_key="external_ip",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(
        key="isp",
        translation_key="isp",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(
        key="server",
        translation_key="server",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(
        key="ddns_provider",
        translation_key="ddns_provider",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(
        key="ddns_last_update",
        translation_key="ddns_last_update",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MultiWanConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sensors from a UI config entry."""
    coordinator: MultiWanCoordinator = entry.runtime_data.coordinator
    entities: list[WanMetricSensor] = []

    for link in coordinator.links:
        l_id = str(link[CONF_ID])
        l_name = str(link[CONF_FRIENDLY_NAME])

        for description in SENSOR_DESCRIPTIONS:
            entities.append(
                WanMetricSensor(
                    coordinator=coordinator,
                    entry_id=entry.entry_id,
                    link_id=l_id,
                    link_name=l_name,
                    description=description,
                )
            )

    async_add_entities(entities)


class WanMetricSensor(MultiWanBaseEntity, SensorEntity):
    """Sensor entity exposing per-WAN speedtest and DDNS telemetry."""

    entity_description: SensorEntityDescription

    def __init__(
        self,
        coordinator: MultiWanCoordinator,
        entry_id: str,
        link_id: str,
        link_name: str,
        description: SensorEntityDescription,
    ) -> None:
        """Initialize the WAN metric sensor."""
        super().__init__(coordinator, entry_id, link_id, link_name)
        self.entity_description = description
        self._attr_unique_id = f"wan_{entry_id}_{link_id}_{description.key}"

    @property
    def native_value(self) -> datetime | str | float | int | None:
        """Return the state of the sensor."""
        data = self.coordinator.data or {}
        link_data = data.get(self.link_id)
        if not link_data:
            return None

        val = link_data.get(self.entity_description.key)
        if val is None:
            return None

        if self.entity_description.device_class == SensorDeviceClass.TIMESTAMP:
            if isinstance(val, datetime):
                return dt_util.as_utc(val)
            if isinstance(val, str):
                parsed = dt_util.parse_datetime(val)
                return dt_util.as_utc(parsed) if parsed else None

        return val

