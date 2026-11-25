"""Button platform for Multi WAN Speedtest manual run."""
from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

if TYPE_CHECKING:
    from . import MultiWanConfigEntry
from .const import CONF_FRIENDLY_NAME, CONF_ID
from .coordinator import MultiWanCoordinator
from .entity import MultiWanBaseEntity

RUN_SPEEDTEST_DESCRIPTION = ButtonEntityDescription(
    key="run_speedtest",
    translation_key="run_speedtest",
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MultiWanConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up buttons from a UI config entry."""
    coordinator: MultiWanCoordinator = entry.runtime_data.coordinator
    entities: list[WanSpeedtestButton] = []

    for link in coordinator.links:
        entities.append(
            WanSpeedtestButton(
                coordinator=coordinator,
                entry_id=entry.entry_id,
                link_id=str(link[CONF_ID]),
                link_name=str(link[CONF_FRIENDLY_NAME]),
                description=RUN_SPEEDTEST_DESCRIPTION,
            )
        )

    async_add_entities(entities)


class WanSpeedtestButton(MultiWanBaseEntity, ButtonEntity):
    """A button to manually trigger a non-blocking speedtest for a specific WAN."""

    entity_description: ButtonEntityDescription

    def __init__(
        self,
        coordinator: MultiWanCoordinator,
        entry_id: str,
        link_id: str,
        link_name: str,
        description: ButtonEntityDescription = RUN_SPEEDTEST_DESCRIPTION,
    ) -> None:
        """Initialize the manual speedtest trigger button."""
        super().__init__(coordinator, entry_id, link_id, link_name)
        self.entity_description = description
        self._attr_unique_id = f"wan_btn_{entry_id}_{link_id}"

    async def async_press(self) -> None:
        """Schedule a shielded, debounced speedtest in background."""
        await self.coordinator.async_trigger_wan_speedtest(self.link_id)

