"""Base entity class and dynamic gateway DeviceInfo builder for Multi WAN Speedtest."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntry, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CONF_CONTRACTED_DOWNLOAD,
    CONF_CONTRACTED_UPLOAD,
    CONF_GATEWAY_DEVICE_ID,
    CONF_ID,
    CONF_PORT_END,
    CONF_PORT_START,
    DOMAIN,
    INTEGRATION_VERSION,
    MAX_CONSECUTIVE_FAILURES,
)
from .coordinator import MultiWanCoordinator

_LOGGER = logging.getLogger(__name__)

_ROUTER_ROLE_KEYWORDS = ("gateway", "roteador", "router", "firewall")


def get_own_device(
    dev_reg: dr.DeviceRegistry, entry_id: str
) -> DeviceEntry | None:
    """Locate this config entry's Multi WAN Speedtest device without deprecated lookups."""
    identifier = (DOMAIN, entry_id)
    for dev in dr.async_entries_for_config_entry(dev_reg, entry_id):
        if identifier in dev.identifiers:
            return dev
    return None


def get_gateway_device(
    hass: HomeAssistant | None,
    entry_id: str | None = None,
    configured_device_id: str | None = None,
) -> DeviceEntry | None:
    """Dynamically locate the network gateway device in the Home Assistant Device Registry."""
    if not hass:
        return None

    try:
        dev_reg = dr.async_get(hass)

        # 1. Explicit gateway_device_id configured by the user
        if configured_device_id:
            explicit_dev = dev_reg.async_get(configured_device_id)
            if explicit_dev and not any(
                i[0] == DOMAIN for i in explicit_dev.identifiers
            ):
                return explicit_dev

        # 2. Existing via_device_id already linked to our integration device
        if entry_id:
            own_dev = get_own_device(dev_reg, entry_id)
            if own_dev and own_dev.via_device_id:
                linked_dev = dev_reg.async_get(own_dev.via_device_id)
                if linked_dev and not any(
                    i[0] == DOMAIN for i in linked_dev.identifiers
                ):
                    return linked_dev

        # 3. Dynamic discovery via Entity Registry: find a hardware device that exposes WAN entities
        ent_reg = er.async_get(hass)
        candidate_device_ids: dict[str, int] = {}
        for ce in hass.config_entries.async_entries():
            if ce.domain == DOMAIN:
                continue
            for ent in er.async_entries_for_config_entry(ent_reg, ce.entry_id):
                if ent.device_id and (
                    "_wan_" in ent.entity_id or ent.entity_id.endswith("_wan")
                ):
                    candidate_device_ids[ent.device_id] = (
                        candidate_device_ids.get(ent.device_id, 0) + 1
                    )

        if candidate_device_ids:
            best_dev_id = max(candidate_device_ids, key=candidate_device_ids.get)  # type: ignore[arg-type]
            best_dev = dev_reg.async_get(best_dev_id)
            if best_dev and not any(i[0] == DOMAIN for i in best_dev.identifiers):
                return best_dev

        # 4. Fallback dynamic scan by generic router/gateway role keywords on root MAC devices
        for ce in hass.config_entries.async_entries():
            if ce.domain == DOMAIN:
                continue
            for dev in dr.async_entries_for_config_entry(dev_reg, ce.entry_id):
                if any(i[0] == DOMAIN for i in dev.identifiers):
                    continue
                if dev.entry_type is not None:
                    continue
                has_mac = any(
                    conn[0] == dr.CONNECTION_NETWORK_MAC for conn in dev.connections
                )
                labels = f"{dev.name or ''} {dev.name_by_user or ''}".lower()
                if has_mac and any(kw in labels for kw in _ROUTER_ROLE_KEYWORDS):
                    return dev

    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Dynamic gateway device discovery skipped: %s", err)

    return None


def build_speedtest_device_info(
    hass: HomeAssistant,
    entry_id: str,
    configured_gateway_id: str | None = None,
) -> DeviceInfo:
    """Build structured DeviceInfo for the Multi WAN Speedtest device."""
    gw_dev = get_gateway_device(
        hass,
        entry_id=entry_id,
        configured_device_id=configured_gateway_id,
    )

    manufacturer = (
        gw_dev.manufacturer if gw_dev and gw_dev.manufacturer else "Multi-WAN"
    )
    model = (
        gw_dev.model
        if gw_dev and gw_dev.model
        else "Speedtest & DDNS Router Monitor"
    )
    sw_version = (
        gw_dev.sw_version if gw_dev and gw_dev.sw_version else INTEGRATION_VERSION
    )
    hw_version = gw_dev.hw_version if gw_dev and gw_dev.hw_version else None

    if gw_dev:
        return DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name="Multi WAN Speedtest",
            manufacturer=manufacturer,
            model=model,
            sw_version=sw_version,
            hw_version=hw_version,
            via_device_id=gw_dev.id,
        )
    return DeviceInfo(
        identifiers={(DOMAIN, entry_id)},
        name="Multi WAN Speedtest",
        manufacturer=manufacturer,
        model=model,
        sw_version=sw_version,
        hw_version=hw_version,
    )


class MultiWanBaseEntity(CoordinatorEntity[MultiWanCoordinator]):
    """Base entity providing shared DeviceInfo, availability tolerance, and attributes."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: MultiWanCoordinator,
        entry_id: str,
        link_id: str,
        link_name: str,
    ) -> None:
        """Initialize the base entity."""
        super().__init__(coordinator)
        self.entry_id = entry_id
        self.link_id = link_id
        self.link_name = link_name
        self._attr_translation_placeholders = {"wan": link_name}

    @property
    def available(self) -> bool:
        """Return True while coordinator data is loaded and consecutive failures < threshold."""
        if (
            self.coordinator.data is not None
            and self.coordinator._consecutive_failures < MAX_CONSECUTIVE_FAILURES
        ):
            return True
        return super().available

    @property
    def device_info(self) -> DeviceInfo:
        """Bind all entities to the unified Multi WAN Speedtest device."""
        configured_gw = self.coordinator.config.get(CONF_GATEWAY_DEVICE_ID)
        return build_speedtest_device_info(
            self.coordinator.hass,
            self.entry_id,
            configured_gateway_id=str(configured_gw) if configured_gw else None,
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return attributes including contracted speeds and source port range for this WAN."""
        link_cfg = next(
            (
                l
                for l in self.coordinator.links
                if str(l.get(CONF_ID)) == self.link_id
            ),
            {},
        )
        attrs: dict[str, Any] = {}
        down = link_cfg.get(CONF_CONTRACTED_DOWNLOAD)
        up = link_cfg.get(CONF_CONTRACTED_UPLOAD)
        if down is not None:
            attrs[CONF_CONTRACTED_DOWNLOAD] = down
        if up is not None:
            attrs[CONF_CONTRACTED_UPLOAD] = up
        p_start = link_cfg.get(CONF_PORT_START)
        p_end = link_cfg.get(CONF_PORT_END)
        if p_start is not None and p_end is not None:
            attrs["port_range"] = f"{p_start}-{p_end}"
        return attrs

