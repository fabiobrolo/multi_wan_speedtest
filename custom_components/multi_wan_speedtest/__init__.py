"""The Multi WAN Speedtest & DDNS integration."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import (
    ConfigEntryNotReady,
    ServiceValidationError,
)
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)

from .const import (
    ATTR_ENTRY_ID,
    ATTR_WAN_ID,
    CONF_CONTRACTED_DOWNLOAD,
    CONF_CONTRACTED_UPLOAD,
    CONF_DDNS_CUSTOM_URL,
    CONF_DDNS_HOSTNAME,
    CONF_DDNS_PROVIDER,
    CONF_DDNS_TOKEN,
    CONF_DDNS_USERNAME,
    CONF_FRIENDLY_NAME,
    CONF_GATEWAY_DEVICE_ID,
    CONF_ID,
    CONF_NOIP_HOSTNAME,
    CONF_PORT_END,
    CONF_PORT_START,
    CONF_WAN_COUNT,
    DDNS_PROVIDER_NONE,
    DEFAULT_WAN_COUNT,
    DOMAIN,
    INTEGRATION_VERSION,
    PLATFORMS,
    SERVICE_RUN_SPEEDTEST,
)
from .coordinator import MultiWanCoordinator
from .entity import get_gateway_device

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass
class MultiWanData:
    """Runtime data stored in `config_entry.runtime_data`."""

    coordinator: MultiWanCoordinator
    device_id: str | None = None


type MultiWanConfigEntry = ConfigEntry[MultiWanData]

RUN_SPEEDTEST_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_ENTRY_ID): cv.string,
        vol.Optional(ATTR_WAN_ID): cv.string,
    },
    extra=vol.REMOVE_EXTRA,
)


def _get_loaded_coordinators(
    hass: HomeAssistant, target_entry_id: str | None = None
) -> list[MultiWanCoordinator]:
    """Return active MultiWanCoordinator instances from loaded config entries."""
    if target_entry_id:
        entry = hass.config_entries.async_get_entry(target_entry_id)
        if (
            entry is None
            or entry.domain != DOMAIN
            or not hasattr(entry, "runtime_data")
            or entry.runtime_data is None
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="entry_not_found",
                translation_placeholders={"entry_id": target_entry_id},
            )
        return [entry.runtime_data.coordinator]

    coordinators: list[MultiWanCoordinator] = [
        entry.runtime_data.coordinator
        for entry in hass.config_entries.async_entries(DOMAIN)
        if hasattr(entry, "runtime_data") and entry.runtime_data is not None
    ]
    if not coordinators:
        fallback = list(hass.data.get(DOMAIN, {}).values())
        coordinators = [
            c for c in fallback if isinstance(c, MultiWanCoordinator)
        ]
    if not coordinators:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="no_entries_configured",
        )
    return coordinators


def _async_register_services(hass: HomeAssistant) -> None:
    """Register or update domain-level services for Multi WAN Speedtest."""

    async def async_handle_run_speedtest(call: ServiceCall) -> None:
        """Handle the `multi_wan_speedtest.run_speedtest` service action."""
        target_entry_id: str | None = call.data.get(ATTR_ENTRY_ID)
        target_wan: str | None = call.data.get(ATTR_WAN_ID)
        if target_wan is not None:
            target_wan = str(target_wan).strip() or None

        coordinators = _get_loaded_coordinators(hass, target_entry_id)

        if target_wan:
            matched_coordinators = [
                coord
                for coord in coordinators
                if any(str(l.get(CONF_ID)) == target_wan for l in coord.links)
            ]
            if not matched_coordinators:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="wan_not_found",
                    translation_placeholders={"wan_id": target_wan},
                )
            for coord in matched_coordinators:
                _LOGGER.info(
                    "Service %s triggered for WAN '%s'",
                    SERVICE_RUN_SPEEDTEST,
                    target_wan,
                )
                await coord.async_trigger_wan_speedtest(target_wan)
        else:
            for coord in coordinators:
                _LOGGER.info(
                    "Service %s triggered for all WANs", SERVICE_RUN_SPEEDTEST
                )
                await coord.async_trigger_wan_speedtest(None)

    hass.services.async_register(
        DOMAIN,
        SERVICE_RUN_SPEEDTEST,
        async_handle_run_speedtest,
        schema=RUN_SPEEDTEST_SCHEMA,
    )


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Set up the component and register domain-level actions/services."""
    _async_register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: MultiWanConfigEntry) -> bool:
    """Set up Multi WAN Speedtest from a UI config entry."""
    hass.data.setdefault(DOMAIN, {})
    _async_register_services(hass)

    config: dict[str, Any] = {**entry.data, **entry.options}
    try:
        wan_count = int(config.get(CONF_WAN_COUNT, DEFAULT_WAN_COUNT))
    except (ValueError, TypeError):
        wan_count = DEFAULT_WAN_COUNT

    links: list[dict[str, Any]] = []
    for i in range(1, wan_count + 1):
        prefix = f"wan{i}_"
        link_id = config.get(f"{prefix}{CONF_ID}") or f"wan{i}"
        link_name = config.get(f"{prefix}{CONF_FRIENDLY_NAME}") or f"WAN {i}"
        links.append(
            {
                CONF_ID: str(link_id),
                CONF_FRIENDLY_NAME: str(link_name),
                CONF_PORT_START: config.get(f"{prefix}{CONF_PORT_START}"),
                CONF_PORT_END: config.get(f"{prefix}{CONF_PORT_END}"),
                CONF_CONTRACTED_DOWNLOAD: config.get(
                    f"{prefix}{CONF_CONTRACTED_DOWNLOAD}"
                ),
                CONF_CONTRACTED_UPLOAD: config.get(
                    f"{prefix}{CONF_CONTRACTED_UPLOAD}"
                ),
                CONF_DDNS_PROVIDER: config.get(
                    f"{prefix}{CONF_DDNS_PROVIDER}", DDNS_PROVIDER_NONE
                ),
                CONF_DDNS_HOSTNAME: config.get(f"{prefix}{CONF_DDNS_HOSTNAME}"),
                CONF_DDNS_USERNAME: config.get(f"{prefix}{CONF_DDNS_USERNAME}"),
                CONF_DDNS_TOKEN: config.get(f"{prefix}{CONF_DDNS_TOKEN}"),
                CONF_DDNS_CUSTOM_URL: config.get(f"{prefix}{CONF_DDNS_CUSTOM_URL}"),
                CONF_NOIP_HOSTNAME: config.get(f"{prefix}{CONF_NOIP_HOSTNAME}"),
            }
        )

    if not links:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
        )

    config["links"] = links

    coordinator = MultiWanCoordinator(hass, config, entry)

    # Restore cached state from disk immediately so entities never boot as unknown/unavailable
    await coordinator.async_load_cached_data()

    device_reg = dr.async_get(hass)
    entity_reg = er.async_get(hass)

    configured_gw = config.get(CONF_GATEWAY_DEVICE_ID)
    gw_dev = get_gateway_device(
        hass,
        entry_id=entry.entry_id,
        configured_device_id=str(configured_gw) if configured_gw else None,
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

    speedtest_dev = device_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        name="Multi WAN Speedtest",
        manufacturer=manufacturer,
        model=model,
        sw_version=sw_version,
        hw_version=hw_version,
        via_device_id=gw_dev.id if gw_dev else None,
    )

    device_reg.async_update_device(
        speedtest_dev.id,
        manufacturer=manufacturer,
        model=model,
        sw_version=sw_version,
        hw_version=hw_version,
        via_device_id=gw_dev.id if gw_dev else None,
    )

    entry.runtime_data = MultiWanData(
        coordinator=coordinator,
        device_id=speedtest_dev.id,
    )
    hass.data[DOMAIN][entry.entry_id] = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Unlink any foreign devices accidentally associated with this config entry
    for dev in dr.async_entries_for_config_entry(device_reg, entry.entry_id):
        if dev.id != speedtest_dev.id:
            if not any(i[0] == DOMAIN for i in dev.identifiers):
                device_reg.async_update_device(
                    dev.id, remove_config_entry_id=entry.entry_id
                )

    # Clean up orphaned entities if WAN count or WAN IDs changed during options/reconfigure
    active_link_ids = {str(l[CONF_ID]) for l in links if l.get(CONF_ID)}
    valid_prefixes = tuple(
        f"wan_{entry.entry_id}_{lid}_" for lid in active_link_ids
    ) + tuple(f"wan_btn_{entry.entry_id}_{lid}" for lid in active_link_ids)

    for ent in list(er.async_entries_for_config_entry(entity_reg, entry.entry_id)):
        uid = ent.unique_id or ""
        if uid and not uid.startswith(valid_prefixes):
            _LOGGER.info(
                "Removing orphaned Multi WAN Speedtest entity: %s (%s)",
                ent.entity_id,
                uid,
            )
            entity_reg.async_remove(ent.entity_id)
        elif ent.device_id != speedtest_dev.id:
            entity_reg.async_update_entity(ent.entity_id, device_id=speedtest_dev.id)

    # Remove legacy per-link child devices if present
    for dev in list(dr.async_entries_for_config_entry(device_reg, entry.entry_id)):
        if dev.id != speedtest_dev.id and any(
            i[0] == DOMAIN and str(i[1]).startswith(f"{entry.entry_id}_")
            for i in dev.identifiers
        ):
            _LOGGER.info("Removing legacy device: %s (%s)", dev.name, dev.id)
            device_reg.async_remove_device(dev.id)

    # Trigger initial speedtest asynchronously in background after Home Assistant finishes starting
    if hass.is_running:
        hass.async_create_background_task(
            coordinator.async_trigger_wan_speedtest(None),
            "multi_wan_speedtest_startup_refresh",
        )
    else:
        unsub_start: Callable[[], None] | None = None

        async def _async_startup_speedtest(*_: Any) -> None:
            nonlocal unsub_start
            unsub_start = None
            _LOGGER.info(
                "Home Assistant started: scheduling background speedtest refresh..."
            )
            await coordinator.async_trigger_wan_speedtest(None)

        unsub_start = hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STARTED, _async_startup_speedtest
        )

        def _cancel_startup_listener() -> None:
            nonlocal unsub_start
            if unsub_start is not None:
                unsub_start()
                unsub_start = None

        entry.async_on_unload(_cancel_startup_listener)

    entry.async_on_unload(entry.add_update_listener(update_listener))
    return True


async def update_listener(hass: HomeAssistant, entry: MultiWanConfigEntry) -> None:
    """Reload the integration when options or configuration are updated."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(
    hass: HomeAssistant, entry: MultiWanConfigEntry
) -> bool:
    """Unload a Multi WAN Speedtest config entry."""
    if hasattr(entry, "runtime_data") and entry.runtime_data:
        await entry.runtime_data.coordinator.async_shutdown_tasks()

    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        if DOMAIN in hass.data:
            hass.data[DOMAIN].pop(entry.entry_id, None)
            if not hass.data[DOMAIN]:
                hass.data.pop(DOMAIN, None)
    return unload_ok
