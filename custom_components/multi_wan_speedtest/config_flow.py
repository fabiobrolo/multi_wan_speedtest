"""Config, options, reconfigure, and reauth flows for Multi WAN Speedtest & DDNS."""
from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_CONTRACTED_DOWNLOAD,
    CONF_CONTRACTED_UPLOAD,
    CONF_DDNS_CUSTOM_URL,
    CONF_DDNS_HOSTNAME,
    CONF_DDNS_PROVIDER,
    CONF_DDNS_TOKEN,
    CONF_DDNS_USERNAME,
    CONF_FRIENDLY_NAME,
    CONF_ID,
    CONF_PORT_END,
    CONF_PORT_START,
    CONF_SPEEDTEST_BACKEND,
    CONF_TEST_INTERVAL_MINUTES,
    CONF_WAN_COUNT,
    DDNS_PROVIDER_CLOUDFLARE,
    DDNS_PROVIDER_CUSTOM,
    DDNS_PROVIDER_DUCKDNS,
    DDNS_PROVIDER_DYNU,
    DDNS_PROVIDER_NOIP,
    DDNS_PROVIDER_NONE,
    DDNS_PROVIDERS,
    DEFAULT_CONTRACTED_DOWNLOAD,
    DEFAULT_CONTRACTED_UPLOAD,
    DEFAULT_PORT_BASE,
    DEFAULT_PORT_RANGE_OFFSET,
    DEFAULT_SPEEDTEST_BACKEND,
    DEFAULT_TEST_INTERVAL_MINUTES,
    DEFAULT_WAN_COUNT,
    DOMAIN,
    MAX_PORT,
    MAX_TEST_INTERVAL_MINUTES,
    MAX_WAN_COUNT,
    MIN_PORT,
    MIN_TEST_INTERVAL_MINUTES,
    MIN_WAN_COUNT,
    SPEEDTEST_BACKENDS,
)

_LOGGER = logging.getLogger(__name__)


def _validate_wan_step(
    user_input: dict[str, Any],
    current_wan: int,
    accumulated_data: dict[str, Any],
) -> dict[str, str]:
    """Validate WAN configuration fields (ID uniqueness, port range bounds & overlap, speeds)."""
    errors: dict[str, str] = {}

    wan_id = str(user_input.get(CONF_ID, "")).strip()
    if not wan_id:
        errors[CONF_ID] = "invalid_wan_id"
    else:
        for idx in range(1, current_wan):
            prev_id = str(accumulated_data.get(f"wan{idx}_{CONF_ID}", "")).strip()
            if prev_id and prev_id == wan_id:
                errors[CONF_ID] = "duplicate_wan_id"
                break

    try:
        p_start = int(user_input.get(CONF_PORT_START, 0))
        p_end = int(user_input.get(CONF_PORT_END, 0))
    except (ValueError, TypeError):
        errors[CONF_PORT_START] = "invalid_port_range"
        p_start, p_end = 0, 0

    if not errors.get(CONF_PORT_START):
        if (
            p_start < MIN_PORT
            or p_end > MAX_PORT
            or p_start > p_end
        ):
            errors[CONF_PORT_START] = "invalid_port_range"
        else:
            for idx in range(1, current_wan):
                prev_start = int(accumulated_data.get(f"wan{idx}_{CONF_PORT_START}", 0))
                prev_end = int(accumulated_data.get(f"wan{idx}_{CONF_PORT_END}", 0))
                if prev_start and prev_end:
                    if max(p_start, prev_start) <= min(p_end, prev_end):
                        errors[CONF_PORT_START] = "port_range_overlap"
                        break

    try:
        c_down = float(user_input.get(CONF_CONTRACTED_DOWNLOAD, 0))
        c_up = float(user_input.get(CONF_CONTRACTED_UPLOAD, 0))
        if c_down <= 0 or c_up <= 0:
            errors[CONF_CONTRACTED_DOWNLOAD] = "invalid_contracted_speed"
    except (ValueError, TypeError):
        errors[CONF_CONTRACTED_DOWNLOAD] = "invalid_contracted_speed"

    return errors


def _safe_int(config: Mapping[str, Any], key: str, fallback: int) -> int:
    """Safely parse an integer configuration value with fallback."""
    val = config.get(key)
    if val is None:
        return fallback
    try:
        return int(val)
    except (ValueError, TypeError):
        return fallback


class MultiWanConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle config, reconfigure, and reauth flows for Multi WAN Speedtest."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the config flow state."""
        self.config_data: dict[str, Any] = {}
        self.wan_count: int = DEFAULT_WAN_COUNT
        self.current_wan: int = 1
        self._pending_provider: str = DDNS_PROVIDER_NONE
        self._is_reconfigure: bool = False
        self._reconfigure_entry: ConfigEntry | None = None
        self._reauth_entry: ConfigEntry | None = None
        self._reauth_wan_index: int = 1

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> MultiWanOptionsFlowHandler:
        """Return the options flow handler."""
        return MultiWanOptionsFlowHandler()

    def _current_merged_config(self) -> dict[str, Any]:
        """Return merged data+options when running in reconfigure mode."""
        if self._reconfigure_entry is not None:
            merged = dict(self._reconfigure_entry.data)
            merged.update(self._reconfigure_entry.options)
            merged.update(self.config_data)
            return merged
        return dict(self.config_data)

    # ------------------------------------------------------------------
    # Initial User Flow
    # ------------------------------------------------------------------

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1: Global Settings."""
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                interval = int(
                    user_input.get(
                        CONF_TEST_INTERVAL_MINUTES, DEFAULT_TEST_INTERVAL_MINUTES
                    )
                )
            except (ValueError, TypeError):
                interval = 0

            if (
                interval < MIN_TEST_INTERVAL_MINUTES
                or interval > MAX_TEST_INTERVAL_MINUTES
            ):
                errors[CONF_TEST_INTERVAL_MINUTES] = "invalid_interval"
            else:
                self.config_data.update(user_input)
                try:
                    self.wan_count = int(
                        user_input.get(CONF_WAN_COUNT, DEFAULT_WAN_COUNT)
                    )
                except (ValueError, TypeError):
                    self.wan_count = DEFAULT_WAN_COUNT
                self.current_wan = 1
                return await self.async_step_wan_config()

        schema = {
            vol.Required(CONF_WAN_COUNT, default=DEFAULT_WAN_COUNT): vol.In(
                list(range(MIN_WAN_COUNT, MAX_WAN_COUNT + 1))
            ),
            vol.Required(
                CONF_TEST_INTERVAL_MINUTES, default=DEFAULT_TEST_INTERVAL_MINUTES
            ): int,
            vol.Required(
                CONF_SPEEDTEST_BACKEND, default=DEFAULT_SPEEDTEST_BACKEND
            ): SelectSelector(
                SelectSelectorConfig(
                    options=SPEEDTEST_BACKENDS,
                    mode=SelectSelectorMode.DROPDOWN,
                    translation_key="speedtest_backend",
                )
            ),
        }
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(schema),
            errors=errors,
        )

    # ------------------------------------------------------------------
    # Reconfigure Flow
    # ------------------------------------------------------------------

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of global and per-WAN parameters from the UI."""
        self._is_reconfigure = True
        self._reconfigure_entry = self._get_reconfigure_entry()
        current_cfg = self._current_merged_config()
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                interval = int(
                    user_input.get(
                        CONF_TEST_INTERVAL_MINUTES, DEFAULT_TEST_INTERVAL_MINUTES
                    )
                )
            except (ValueError, TypeError):
                interval = 0

            if (
                interval < MIN_TEST_INTERVAL_MINUTES
                or interval > MAX_TEST_INTERVAL_MINUTES
            ):
                errors[CONF_TEST_INTERVAL_MINUTES] = "invalid_interval"
            else:
                self.config_data.update(user_input)
                self.wan_count = _safe_int(
                    user_input, CONF_WAN_COUNT, DEFAULT_WAN_COUNT
                )
                self.current_wan = 1
                return await self.async_step_wan_config()

        def_count = _safe_int(current_cfg, CONF_WAN_COUNT, DEFAULT_WAN_COUNT)
        def_interval = _safe_int(
            current_cfg, CONF_TEST_INTERVAL_MINUTES, DEFAULT_TEST_INTERVAL_MINUTES
        )
        def_backend = str(
            current_cfg.get(CONF_SPEEDTEST_BACKEND, DEFAULT_SPEEDTEST_BACKEND)
        )
        if def_backend not in SPEEDTEST_BACKENDS:
            def_backend = DEFAULT_SPEEDTEST_BACKEND

        schema = {
            vol.Required(CONF_WAN_COUNT, default=def_count): vol.In(
                list(range(MIN_WAN_COUNT, MAX_WAN_COUNT + 1))
            ),
            vol.Required(CONF_TEST_INTERVAL_MINUTES, default=def_interval): int,
            vol.Required(CONF_SPEEDTEST_BACKEND, default=def_backend): SelectSelector(
                SelectSelectorConfig(
                    options=SPEEDTEST_BACKENDS,
                    mode=SelectSelectorMode.DROPDOWN,
                    translation_key="speedtest_backend",
                )
            ),
        }
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(schema),
            errors=errors,
        )

    # ------------------------------------------------------------------
    # Reauth Flow (DDNS Credentials Update)
    # ------------------------------------------------------------------

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Initiate reauthentication when DDNS credentials fail."""
        self._reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        wan_id = str(entry_data.get("wan_id", ""))
        if self._reauth_entry and wan_id:
            merged = {**self._reauth_entry.data, **self._reauth_entry.options}
            count = _safe_int(merged, CONF_WAN_COUNT, DEFAULT_WAN_COUNT)
            for idx in range(1, count + 1):
                if str(merged.get(f"wan{idx}_{CONF_ID}")) == wan_id:
                    self._reauth_wan_index = idx
                    break
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm updated DDNS credentials for the affected WAN interface."""
        if self._reauth_entry is None:
            return self.async_abort(reason="unknown")

        merged = {**self._reauth_entry.data, **self._reauth_entry.options}
        prefix = f"wan{self._reauth_wan_index}_"
        wan_name = str(
            merged.get(f"{prefix}{CONF_FRIENDLY_NAME}")
            or f"WAN {self._reauth_wan_index}"
        )
        provider = str(
            merged.get(f"{prefix}{CONF_DDNS_PROVIDER}", DDNS_PROVIDER_NONE)
        )
        errors: dict[str, str] = {}

        if user_input is not None:
            token = str(user_input.get(CONF_DDNS_TOKEN, "")).strip()
            if not token:
                errors[CONF_DDNS_TOKEN] = "invalid_auth"
            else:
                updates = {f"{prefix}{k}": v for k, v in user_input.items()}
                new_data = {**self._reauth_entry.data, **updates}
                new_options = (
                    {**self._reauth_entry.options, **updates}
                    if self._reauth_entry.options
                    else {}
                )
                return self.async_update_reload_and_abort(
                    self._reauth_entry,
                    data=new_data,
                    options=new_options,
                    reason="reauth_successful",
                )

        def_host = str(merged.get(f"{prefix}{CONF_DDNS_HOSTNAME}", ""))
        def_user = str(merged.get(f"{prefix}{CONF_DDNS_USERNAME}", ""))

        schema: dict[Any, Any] = {
            vol.Optional(CONF_DDNS_HOSTNAME, default=def_host): str,
            vol.Optional(CONF_DDNS_USERNAME, default=def_user): str,
            vol.Required(CONF_DDNS_TOKEN): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
        }
        return self.async_show_form(
            step_id="reauth_confirm",
            description_placeholders={
                "wan_name": wan_name,
                "provider": provider,
            },
            data_schema=vol.Schema(schema),
            errors=errors,
        )

    # ------------------------------------------------------------------
    # Per-WAN & Dynamic DDNS Steps
    # ------------------------------------------------------------------

    async def async_step_wan_config(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2: Basic settings for the current WAN and DDNS provider selection."""
        current_cfg = self._current_merged_config()
        prefix = f"wan{self.current_wan}_"
        errors: dict[str, str] = {}

        if user_input is not None:
            errors = _validate_wan_step(
                user_input, self.current_wan, self.config_data
            )
            if not errors:
                cleaned = dict(user_input)
                cleaned[CONF_ID] = str(cleaned[CONF_ID]).strip()
                cleaned[CONF_FRIENDLY_NAME] = str(cleaned[CONF_FRIENDLY_NAME]).strip()
                self.config_data.update({prefix + k: v for k, v in cleaned.items()})
                self._pending_provider = str(
                    cleaned.get(CONF_DDNS_PROVIDER, DDNS_PROVIDER_NONE)
                )

                if self._pending_provider == DDNS_PROVIDER_DUCKDNS:
                    return await self.async_step_wan_ddns_duckdns()
                if self._pending_provider == DDNS_PROVIDER_CLOUDFLARE:
                    return await self.async_step_wan_ddns_cloudflare()
                if self._pending_provider == DDNS_PROVIDER_NOIP:
                    return await self.async_step_wan_ddns_noip()
                if self._pending_provider == DDNS_PROVIDER_DYNU:
                    return await self.async_step_wan_ddns_dynu()
                if self._pending_provider == DDNS_PROVIDER_CUSTOM:
                    return await self.async_step_wan_ddns_custom()

                self.config_data[f"{prefix}{CONF_DDNS_HOSTNAME}"] = ""
                self.config_data[f"{prefix}{CONF_DDNS_USERNAME}"] = ""
                self.config_data[f"{prefix}{CONF_DDNS_TOKEN}"] = ""
                self.config_data[f"{prefix}{CONF_DDNS_CUSTOM_URL}"] = ""
                return await self._advance_wan()

        base_port = DEFAULT_PORT_BASE + ((self.current_wan - 1) * 100)
        default_id = str(
            current_cfg.get(f"{prefix}{CONF_ID}") or f"wan{self.current_wan}"
        )
        default_name = str(
            current_cfg.get(f"{prefix}{CONF_FRIENDLY_NAME}")
            or f"WAN {self.current_wan}"
        )
        def_pstart = _safe_int(current_cfg, f"{prefix}{CONF_PORT_START}", base_port)
        def_pend = _safe_int(
            current_cfg,
            f"{prefix}{CONF_PORT_END}",
            def_pstart + DEFAULT_PORT_RANGE_OFFSET,
        )
        def_down = _safe_int(
            current_cfg,
            f"{prefix}{CONF_CONTRACTED_DOWNLOAD}",
            DEFAULT_CONTRACTED_DOWNLOAD,
        )
        def_up = _safe_int(
            current_cfg,
            f"{prefix}{CONF_CONTRACTED_UPLOAD}",
            DEFAULT_CONTRACTED_UPLOAD,
        )
        def_provider = str(
            current_cfg.get(f"{prefix}{CONF_DDNS_PROVIDER}", DDNS_PROVIDER_NONE)
        )

        schema = {
            vol.Required(CONF_ID, default=default_id): str,
            vol.Required(CONF_FRIENDLY_NAME, default=default_name): str,
            vol.Required(CONF_PORT_START, default=def_pstart): int,
            vol.Required(CONF_PORT_END, default=def_pend): int,
            vol.Required(CONF_CONTRACTED_DOWNLOAD, default=def_down): int,
            vol.Required(CONF_CONTRACTED_UPLOAD, default=def_up): int,
            vol.Required(CONF_DDNS_PROVIDER, default=def_provider): SelectSelector(
                SelectSelectorConfig(
                    options=DDNS_PROVIDERS,
                    mode=SelectSelectorMode.DROPDOWN,
                    translation_key="ddns_provider",
                )
            ),
        }
        return self.async_show_form(
            step_id="wan_config",
            description_placeholders={"wan_number": str(self.current_wan)},
            data_schema=vol.Schema(schema),
            errors=errors,
        )

    async def async_step_wan_ddns_duckdns(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dynamic step for DuckDNS."""
        current_cfg = self._current_merged_config()
        prefix = f"wan{self.current_wan}_"

        if user_input is not None:
            self.config_data.update({prefix + k: v for k, v in user_input.items()})
            return await self._advance_wan()

        def_host = str(current_cfg.get(f"{prefix}{CONF_DDNS_HOSTNAME}", ""))
        def_token = str(current_cfg.get(f"{prefix}{CONF_DDNS_TOKEN}", ""))

        schema = {
            vol.Required(CONF_DDNS_HOSTNAME, default=def_host): str,
            vol.Required(CONF_DDNS_TOKEN, default=def_token): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
        }
        return self.async_show_form(
            step_id="wan_ddns_duckdns",
            description_placeholders={"wan_number": str(self.current_wan)},
            data_schema=vol.Schema(schema),
        )

    async def async_step_wan_ddns_cloudflare(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dynamic step for Cloudflare."""
        current_cfg = self._current_merged_config()
        prefix = f"wan{self.current_wan}_"

        if user_input is not None:
            self.config_data.update({prefix + k: v for k, v in user_input.items()})
            return await self._advance_wan()

        def_host = str(current_cfg.get(f"{prefix}{CONF_DDNS_HOSTNAME}", ""))
        def_user = str(current_cfg.get(f"{prefix}{CONF_DDNS_USERNAME}", ""))
        def_token = str(current_cfg.get(f"{prefix}{CONF_DDNS_TOKEN}", ""))

        schema = {
            vol.Required(CONF_DDNS_HOSTNAME, default=def_host): str,
            vol.Required(CONF_DDNS_USERNAME, default=def_user): str,
            vol.Required(CONF_DDNS_TOKEN, default=def_token): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
        }
        return self.async_show_form(
            step_id="wan_ddns_cloudflare",
            description_placeholders={"wan_number": str(self.current_wan)},
            data_schema=vol.Schema(schema),
        )

    async def async_step_wan_ddns_noip(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dynamic step for No-IP."""
        current_cfg = self._current_merged_config()
        prefix = f"wan{self.current_wan}_"

        if user_input is not None:
            self.config_data.update({prefix + k: v for k, v in user_input.items()})
            return await self._advance_wan()

        def_host = str(
            current_cfg.get(f"{prefix}{CONF_DDNS_HOSTNAME}")
            or current_cfg.get(f"{prefix}noip_hostname", "")
        )
        def_user = str(
            current_cfg.get(f"{prefix}{CONF_DDNS_USERNAME}")
            or current_cfg.get("noip_username", "")
        )
        def_token = str(
            current_cfg.get(f"{prefix}{CONF_DDNS_TOKEN}")
            or current_cfg.get("noip_password", "")
        )

        schema = {
            vol.Required(CONF_DDNS_HOSTNAME, default=def_host): str,
            vol.Required(CONF_DDNS_USERNAME, default=def_user): str,
            vol.Required(CONF_DDNS_TOKEN, default=def_token): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
        }
        return self.async_show_form(
            step_id="wan_ddns_noip",
            description_placeholders={"wan_number": str(self.current_wan)},
            data_schema=vol.Schema(schema),
        )

    async def async_step_wan_ddns_dynu(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dynamic step for Dynu."""
        current_cfg = self._current_merged_config()
        prefix = f"wan{self.current_wan}_"

        if user_input is not None:
            self.config_data.update({prefix + k: v for k, v in user_input.items()})
            return await self._advance_wan()

        def_host = str(current_cfg.get(f"{prefix}{CONF_DDNS_HOSTNAME}", ""))
        def_user = str(current_cfg.get(f"{prefix}{CONF_DDNS_USERNAME}", ""))
        def_token = str(current_cfg.get(f"{prefix}{CONF_DDNS_TOKEN}", ""))

        schema = {
            vol.Required(CONF_DDNS_HOSTNAME, default=def_host): str,
            vol.Required(CONF_DDNS_USERNAME, default=def_user): str,
            vol.Required(CONF_DDNS_TOKEN, default=def_token): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
        }
        return self.async_show_form(
            step_id="wan_ddns_dynu",
            description_placeholders={"wan_number": str(self.current_wan)},
            data_schema=vol.Schema(schema),
        )

    async def async_step_wan_ddns_custom(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dynamic step for Custom Webhook/URL."""
        current_cfg = self._current_merged_config()
        prefix = f"wan{self.current_wan}_"
        errors: dict[str, str] = {}

        if user_input is not None:
            custom_url = str(user_input.get(CONF_DDNS_CUSTOM_URL, "")).strip()
            if not custom_url.startswith(("http://", "https://")) or "{ip}" not in custom_url:
                errors[CONF_DDNS_CUSTOM_URL] = "invalid_custom_url"
            else:
                self.config_data.update({prefix + k: v for k, v in user_input.items()})
                return await self._advance_wan()

        def_url = str(current_cfg.get(f"{prefix}{CONF_DDNS_CUSTOM_URL}", ""))
        def_host = str(current_cfg.get(f"{prefix}{CONF_DDNS_HOSTNAME}", ""))
        def_token = str(current_cfg.get(f"{prefix}{CONF_DDNS_TOKEN}", ""))

        schema = {
            vol.Required(CONF_DDNS_CUSTOM_URL, default=def_url): str,
            vol.Optional(CONF_DDNS_HOSTNAME, default=def_host): str,
            vol.Optional(CONF_DDNS_TOKEN, default=def_token): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
        }
        return self.async_show_form(
            step_id="wan_ddns_custom",
            description_placeholders={"wan_number": str(self.current_wan)},
            data_schema=vol.Schema(schema),
            errors=errors,
        )

    async def _advance_wan(self) -> ConfigFlowResult:
        """Advance to the next WAN interface or finalize the flow."""
        self.current_wan += 1
        if self.current_wan > self.wan_count:
            if self._is_reconfigure and self._reconfigure_entry is not None:
                updated_data = {**self._reconfigure_entry.data, **self.config_data}
                updated_options = (
                    {**self._reconfigure_entry.options, **self.config_data}
                    if self._reconfigure_entry.options
                    else {}
                )
                return self.async_update_reload_and_abort(
                    self._reconfigure_entry,
                    data=updated_data,
                    options=updated_options,
                    reason="reconfigure_successful",
                )
            return self.async_create_entry(
                title="Multi WAN Speedtest", data=self.config_data
            )
        return await self.async_step_wan_config()


class MultiWanOptionsFlowHandler(OptionsFlow):
    """Handle integration options with dynamic DDNS steps and full validation."""

    def __init__(self) -> None:
        """Initialize the options flow state."""
        self.options_data: dict[str, Any] = {}
        self.wan_count: int = 1
        self.current_wan: int = 1
        self._pending_provider: str = DDNS_PROVIDER_NONE

    def _current_config(self) -> dict[str, Any]:
        """Return merged data + options from the active config entry."""
        current = dict(self.config_entry.data)
        current.update(self.config_entry.options)
        current.update(self.options_data)
        return current

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Options Step 1: Global Settings."""
        current_config = self._current_config()
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                interval = int(
                    user_input.get(
                        CONF_TEST_INTERVAL_MINUTES, DEFAULT_TEST_INTERVAL_MINUTES
                    )
                )
            except (ValueError, TypeError):
                interval = 0

            if (
                interval < MIN_TEST_INTERVAL_MINUTES
                or interval > MAX_TEST_INTERVAL_MINUTES
            ):
                errors[CONF_TEST_INTERVAL_MINUTES] = "invalid_interval"
            else:
                self.options_data.update(user_input)
                self.wan_count = _safe_int(
                    user_input,
                    CONF_WAN_COUNT,
                    _safe_int(current_config, CONF_WAN_COUNT, DEFAULT_WAN_COUNT),
                )
                self.options_data[CONF_WAN_COUNT] = self.wan_count
                self.current_wan = 1
                return await self.async_step_wan_options()

        def_count = _safe_int(current_config, CONF_WAN_COUNT, DEFAULT_WAN_COUNT)
        def_interval = _safe_int(
            current_config,
            CONF_TEST_INTERVAL_MINUTES,
            DEFAULT_TEST_INTERVAL_MINUTES,
        )
        def_backend = str(
            current_config.get(CONF_SPEEDTEST_BACKEND, DEFAULT_SPEEDTEST_BACKEND)
        )
        if def_backend not in SPEEDTEST_BACKENDS:
            def_backend = DEFAULT_SPEEDTEST_BACKEND

        schema = {
            vol.Optional(CONF_WAN_COUNT, default=def_count): vol.In(
                list(range(MIN_WAN_COUNT, MAX_WAN_COUNT + 1))
            ),
            vol.Required(CONF_TEST_INTERVAL_MINUTES, default=def_interval): int,
            vol.Required(CONF_SPEEDTEST_BACKEND, default=def_backend): SelectSelector(
                SelectSelectorConfig(
                    options=SPEEDTEST_BACKENDS,
                    mode=SelectSelectorMode.DROPDOWN,
                    translation_key="speedtest_backend",
                )
            ),
        }

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(schema),
            errors=errors,
        )

    async def async_step_wan_options(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Options Step 2: Edit WAN parameters and choose DDNS provider."""
        current_config = self._current_config()
        prefix = f"wan{self.current_wan}_"
        errors: dict[str, str] = {}

        if user_input is not None:
            errors = _validate_wan_step(
                user_input, self.current_wan, self.options_data
            )
            if not errors:
                cleaned = dict(user_input)
                cleaned[CONF_ID] = str(cleaned[CONF_ID]).strip()
                cleaned[CONF_FRIENDLY_NAME] = str(cleaned[CONF_FRIENDLY_NAME]).strip()
                self.options_data.update({prefix + k: v for k, v in cleaned.items()})
                self._pending_provider = str(
                    cleaned.get(CONF_DDNS_PROVIDER, DDNS_PROVIDER_NONE)
                )

                if self._pending_provider == DDNS_PROVIDER_DUCKDNS:
                    return await self.async_step_wan_ddns_duckdns()
                if self._pending_provider == DDNS_PROVIDER_CLOUDFLARE:
                    return await self.async_step_wan_ddns_cloudflare()
                if self._pending_provider == DDNS_PROVIDER_NOIP:
                    return await self.async_step_wan_ddns_noip()
                if self._pending_provider == DDNS_PROVIDER_DYNU:
                    return await self.async_step_wan_ddns_dynu()
                if self._pending_provider == DDNS_PROVIDER_CUSTOM:
                    return await self.async_step_wan_ddns_custom()

                # Clear stale credentials when DDNS is disabled
                self.options_data[f"{prefix}{CONF_DDNS_HOSTNAME}"] = ""
                self.options_data[f"{prefix}{CONF_DDNS_USERNAME}"] = ""
                self.options_data[f"{prefix}{CONF_DDNS_TOKEN}"] = ""
                self.options_data[f"{prefix}{CONF_DDNS_CUSTOM_URL}"] = ""
                return await self._advance_wan_options()

        def_id = str(
            current_config.get(f"{prefix}{CONF_ID}") or f"wan{self.current_wan}"
        )
        def_name = str(
            current_config.get(f"{prefix}{CONF_FRIENDLY_NAME}")
            or f"WAN {self.current_wan}"
        )

        def_pstart = _safe_int(
            current_config,
            f"{prefix}{CONF_PORT_START}",
            DEFAULT_PORT_BASE + (self.current_wan - 1) * 100,
        )
        def_pend = _safe_int(
            current_config,
            f"{prefix}{CONF_PORT_END}",
            def_pstart + DEFAULT_PORT_RANGE_OFFSET,
        )
        def_down = _safe_int(
            current_config,
            f"{prefix}{CONF_CONTRACTED_DOWNLOAD}",
            DEFAULT_CONTRACTED_DOWNLOAD,
        )
        def_up = _safe_int(
            current_config,
            f"{prefix}{CONF_CONTRACTED_UPLOAD}",
            DEFAULT_CONTRACTED_UPLOAD,
        )
        def_provider = str(
            current_config.get(f"{prefix}{CONF_DDNS_PROVIDER}", DDNS_PROVIDER_NONE)
        )

        schema = {
            vol.Required(CONF_ID, default=def_id): str,
            vol.Required(CONF_FRIENDLY_NAME, default=def_name): str,
            vol.Required(CONF_PORT_START, default=def_pstart): int,
            vol.Required(CONF_PORT_END, default=def_pend): int,
            vol.Required(CONF_CONTRACTED_DOWNLOAD, default=def_down): int,
            vol.Required(CONF_CONTRACTED_UPLOAD, default=def_up): int,
            vol.Required(CONF_DDNS_PROVIDER, default=def_provider): SelectSelector(
                SelectSelectorConfig(
                    options=DDNS_PROVIDERS,
                    mode=SelectSelectorMode.DROPDOWN,
                    translation_key="ddns_provider",
                )
            ),
        }

        return self.async_show_form(
            step_id="wan_options",
            description_placeholders={"wan_number": str(self.current_wan)},
            data_schema=vol.Schema(schema),
            errors=errors,
        )

    async def async_step_wan_ddns_duckdns(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dynamic Options step for DuckDNS."""
        current_config = self._current_config()
        prefix = f"wan{self.current_wan}_"

        if user_input is not None:
            self.options_data.update({prefix + k: v for k, v in user_input.items()})
            return await self._advance_wan_options()

        def_host = str(current_config.get(f"{prefix}{CONF_DDNS_HOSTNAME}", ""))
        def_token = str(current_config.get(f"{prefix}{CONF_DDNS_TOKEN}", ""))

        schema = {
            vol.Required(CONF_DDNS_HOSTNAME, default=def_host): str,
            vol.Required(CONF_DDNS_TOKEN, default=def_token): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
        }
        return self.async_show_form(
            step_id="wan_ddns_duckdns",
            description_placeholders={"wan_number": str(self.current_wan)},
            data_schema=vol.Schema(schema),
        )

    async def async_step_wan_ddns_cloudflare(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dynamic Options step for Cloudflare."""
        current_config = self._current_config()
        prefix = f"wan{self.current_wan}_"

        if user_input is not None:
            self.options_data.update({prefix + k: v for k, v in user_input.items()})
            return await self._advance_wan_options()

        def_host = str(current_config.get(f"{prefix}{CONF_DDNS_HOSTNAME}", ""))
        def_user = str(current_config.get(f"{prefix}{CONF_DDNS_USERNAME}", ""))
        def_token = str(current_config.get(f"{prefix}{CONF_DDNS_TOKEN}", ""))

        schema = {
            vol.Required(CONF_DDNS_HOSTNAME, default=def_host): str,
            vol.Required(CONF_DDNS_USERNAME, default=def_user): str,
            vol.Required(CONF_DDNS_TOKEN, default=def_token): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
        }
        return self.async_show_form(
            step_id="wan_ddns_cloudflare",
            description_placeholders={"wan_number": str(self.current_wan)},
            data_schema=vol.Schema(schema),
        )

    async def async_step_wan_ddns_noip(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dynamic Options step for No-IP."""
        current_config = self._current_config()
        prefix = f"wan{self.current_wan}_"

        if user_input is not None:
            self.options_data.update({prefix + k: v for k, v in user_input.items()})
            return await self._advance_wan_options()

        def_host = str(
            current_config.get(f"{prefix}{CONF_DDNS_HOSTNAME}")
            or current_config.get(f"{prefix}noip_hostname", "")
        )
        def_user = str(
            current_config.get(f"{prefix}{CONF_DDNS_USERNAME}")
            or current_config.get("noip_username", "")
        )
        def_token = str(
            current_config.get(f"{prefix}{CONF_DDNS_TOKEN}")
            or current_config.get("noip_password", "")
        )

        schema = {
            vol.Required(CONF_DDNS_HOSTNAME, default=def_host): str,
            vol.Required(CONF_DDNS_USERNAME, default=def_user): str,
            vol.Required(CONF_DDNS_TOKEN, default=def_token): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
        }
        return self.async_show_form(
            step_id="wan_ddns_noip",
            description_placeholders={"wan_number": str(self.current_wan)},
            data_schema=vol.Schema(schema),
        )

    async def async_step_wan_ddns_dynu(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dynamic Options step for Dynu."""
        current_config = self._current_config()
        prefix = f"wan{self.current_wan}_"

        if user_input is not None:
            self.options_data.update({prefix + k: v for k, v in user_input.items()})
            return await self._advance_wan_options()

        def_host = str(current_config.get(f"{prefix}{CONF_DDNS_HOSTNAME}", ""))
        def_user = str(current_config.get(f"{prefix}{CONF_DDNS_USERNAME}", ""))
        def_token = str(current_config.get(f"{prefix}{CONF_DDNS_TOKEN}", ""))

        schema = {
            vol.Required(CONF_DDNS_HOSTNAME, default=def_host): str,
            vol.Required(CONF_DDNS_USERNAME, default=def_user): str,
            vol.Required(CONF_DDNS_TOKEN, default=def_token): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
        }
        return self.async_show_form(
            step_id="wan_ddns_dynu",
            description_placeholders={"wan_number": str(self.current_wan)},
            data_schema=vol.Schema(schema),
        )

    async def async_step_wan_ddns_custom(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dynamic Options step for Custom Webhook."""
        current_config = self._current_config()
        prefix = f"wan{self.current_wan}_"
        errors: dict[str, str] = {}

        if user_input is not None:
            custom_url = str(user_input.get(CONF_DDNS_CUSTOM_URL, "")).strip()
            if not custom_url.startswith(("http://", "https://")) or "{ip}" not in custom_url:
                errors[CONF_DDNS_CUSTOM_URL] = "invalid_custom_url"
            else:
                self.options_data.update({prefix + k: v for k, v in user_input.items()})
                return await self._advance_wan_options()

        def_url = str(current_config.get(f"{prefix}{CONF_DDNS_CUSTOM_URL}", ""))
        def_host = str(current_config.get(f"{prefix}{CONF_DDNS_HOSTNAME}", ""))
        def_token = str(current_config.get(f"{prefix}{CONF_DDNS_TOKEN}", ""))

        schema = {
            vol.Required(CONF_DDNS_CUSTOM_URL, default=def_url): str,
            vol.Optional(CONF_DDNS_HOSTNAME, default=def_host): str,
            vol.Optional(CONF_DDNS_TOKEN, default=def_token): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
        }
        return self.async_show_form(
            step_id="wan_ddns_custom",
            description_placeholders={"wan_number": str(self.current_wan)},
            data_schema=vol.Schema(schema),
            errors=errors,
        )

    async def _advance_wan_options(self) -> ConfigFlowResult:
        """Advance to next WAN options or save options."""
        self.current_wan += 1
        if self.current_wan > self.wan_count:
            return self.async_create_entry(title="", data=self.options_data)
        return await self.async_step_wan_options()

