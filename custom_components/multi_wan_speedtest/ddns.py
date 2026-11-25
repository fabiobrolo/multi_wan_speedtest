"""DDNS Manager supporting multiple providers (DuckDNS, No-IP, Cloudflare, Dynu, Custom)."""
from __future__ import annotations

from datetime import datetime
import logging
from typing import Any

import aiohttp

from homeassistant.util import dt as dt_util

from .const import (
    CONF_DDNS_CUSTOM_URL,
    CONF_DDNS_HOSTNAME,
    CONF_DDNS_PROVIDER,
    CONF_DDNS_TOKEN,
    CONF_DDNS_USERNAME,
    CONF_NOIP_HOSTNAME,
    CONF_NOIP_PASSWORD,
    CONF_NOIP_USERNAME,
    DDNS_PROVIDER_CLOUDFLARE,
    DDNS_PROVIDER_CUSTOM,
    DDNS_PROVIDER_DUCKDNS,
    DDNS_PROVIDER_DYNU,
    DDNS_PROVIDER_NOIP,
    DDNS_PROVIDER_NONE,
    INTEGRATION_VERSION,
)

_LOGGER = logging.getLogger(__name__)

USER_AGENT = f"HomeAssistant-MultiWAN/{INTEGRATION_VERSION}"


class DDNSUpdateError(Exception):
    """Raised when a DDNS provider update fails due to a transient or configuration error."""


class DDNSAuthError(DDNSUpdateError):
    """Raised when a DDNS provider rejects authentication credentials."""

    def __init__(self, provider: str, wan_name: str, message: str = "") -> None:
        """Initialize the authentication error."""
        super().__init__(message or f"DDNS authentication failed for {wan_name} ({provider})")
        self.provider = provider
        self.wan_name = wan_name


class DDNSManager:
    """Manages multi-provider Dynamic DNS updates for individual WAN interfaces."""

    def __init__(self, session: aiohttp.ClientSession) -> None:
        """Initialize the DDNS manager."""
        self.session = session
        self.cache: dict[str, str] = {}
        self.last_update_timestamps: dict[str, datetime] = {}

    def seed_cache(self, provider: str, hostname_or_url: str | None, ip: str | None, last_update: datetime | None) -> None:
        """Restore cached DDNS IP and timestamp from persistent storage."""
        if not provider or provider == DDNS_PROVIDER_NONE or not hostname_or_url:
            return
        cache_key = f"{provider}:{hostname_or_url}"
        if ip and cache_key not in self.cache:
            self.cache[cache_key] = ip
        if last_update and cache_key not in self.last_update_timestamps:
            self.last_update_timestamps[cache_key] = last_update

    async def async_update(
        self,
        wan_name: str,
        link_config: dict[str, Any],
        global_config: dict[str, Any],
        current_ip: str,
        force: bool = False,
    ) -> tuple[str, datetime | None]:
        """Update DDNS for a WAN link if its IP has changed.

        Returns a tuple of (status, last_update_timestamp).
        Raises DDNSAuthError if authentication fails.
        """
        provider: str | None = link_config.get(CONF_DDNS_PROVIDER)
        hostname: str | None = link_config.get(CONF_DDNS_HOSTNAME)
        username: str | None = link_config.get(CONF_DDNS_USERNAME)
        token: str | None = link_config.get(CONF_DDNS_TOKEN)
        custom_url: str | None = link_config.get(CONF_DDNS_CUSTOM_URL)

        # Backwards compatibility with legacy No-IP configuration
        legacy_noip_host = link_config.get(CONF_NOIP_HOSTNAME)
        legacy_noip_user = global_config.get(CONF_NOIP_USERNAME)
        legacy_noip_pass = global_config.get(CONF_NOIP_PASSWORD)

        if not provider or provider == DDNS_PROVIDER_NONE:
            if legacy_noip_host and legacy_noip_user and legacy_noip_pass:
                provider = DDNS_PROVIDER_NOIP
                hostname = str(legacy_noip_host)
                username = str(legacy_noip_user)
                token = str(legacy_noip_pass)
            else:
                return ("disabled", None)

        if not hostname and provider != DDNS_PROVIDER_CUSTOM:
            return ("disabled", None)

        cache_key = f"{provider}:{hostname or custom_url}"
        last_ip = self.cache.get(cache_key)

        if not force and current_ip == last_ip:
            return ("unchanged", self.last_update_timestamps.get(cache_key))

        _LOGGER.info(
            "[%s] Updating DDNS (%s) for %s with IP %s...",
            wan_name,
            provider,
            hostname or "Custom",
            current_ip,
        )

        try:
            success = False

            if provider == DDNS_PROVIDER_DUCKDNS:
                success = await self._update_duckdns(
                    wan_name, hostname or "", token or "", current_ip
                )
            elif provider == DDNS_PROVIDER_NOIP:
                success = await self._update_noip(
                    wan_name, hostname or "", username or "", token or "", current_ip
                )
            elif provider == DDNS_PROVIDER_DYNU:
                success = await self._update_dynu(
                    wan_name, hostname or "", username or "", token or "", current_ip
                )
            elif provider == DDNS_PROVIDER_CLOUDFLARE:
                success = await self._update_cloudflare(
                    wan_name, hostname or "", username or "", token or "", current_ip
                )
            elif provider == DDNS_PROVIDER_CUSTOM:
                success = await self._update_custom(
                    wan_name, custom_url or "", hostname, token, current_ip
                )

            if success:
                now = dt_util.utcnow()
                self.cache[cache_key] = current_ip
                self.last_update_timestamps[cache_key] = now
                _LOGGER.info(
                    "[%s] DDNS (%s) successfully updated to IP %s",
                    wan_name,
                    provider,
                    current_ip,
                )
                return ("success", now)

            _LOGGER.warning("[%s] Failed to update DDNS (%s)", wan_name, provider)
            return ("error", self.last_update_timestamps.get(cache_key))

        except DDNSAuthError:
            raise
        except Exception as err:  # noqa: BLE001
            _LOGGER.error(
                "[%s] Unexpected error updating DDNS (%s): %s",
                wan_name,
                provider,
                err,
            )
            return (f"error: {err}", self.last_update_timestamps.get(cache_key))

    async def _update_duckdns(
        self, wan_name: str, domain: str, token: str, ip: str
    ) -> bool:
        """Update DuckDNS record."""
        clean_domain = domain.replace(".duckdns.org", "").strip()
        if not clean_domain or not token:
            return False
        url = "https://www.duckdns.org/update"
        params = {"domains": clean_domain, "token": token, "ip": ip}

        async with self.session.get(
            url, params=params, timeout=aiohttp.ClientTimeout(total=15)
        ) as resp:
            if resp.status in (401, 403):
                raise DDNSAuthError(DDNS_PROVIDER_DUCKDNS, wan_name)
            text = (await resp.text()).strip()
            return "OK" in text

    async def _update_noip(
        self, wan_name: str, hostname: str, username: str, password: str, ip: str
    ) -> bool:
        """Update No-IP record using standard HTTP basic auth."""
        if not hostname or not username or not password:
            return False
        url = "https://dynupdate.no-ip.com/nic/update"
        params = {"hostname": hostname, "myip": ip}
        auth = aiohttp.BasicAuth(username, password)
        headers = {"User-Agent": USER_AGENT}

        async with self.session.get(
            url,
            params=params,
            auth=auth,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            text = (await resp.text()).strip().lower()
            if resp.status in (401, 403) or "badauth" in text:
                raise DDNSAuthError(DDNS_PROVIDER_NOIP, wan_name, text)
            return "good" in text or "nochg" in text

    async def _update_dynu(
        self, wan_name: str, hostname: str, username: str, password: str, ip: str
    ) -> bool:
        """Update Dynu record."""
        if not hostname or not username or not password:
            return False
        url = "https://api.dynu.com/nic/update"
        params = {"hostname": hostname, "myip": ip}
        auth = aiohttp.BasicAuth(username, password)
        headers = {"User-Agent": USER_AGENT}

        async with self.session.get(
            url,
            params=params,
            auth=auth,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            text = (await resp.text()).strip().lower()
            if resp.status in (401, 403) or "badauth" in text:
                raise DDNSAuthError(DDNS_PROVIDER_DYNU, wan_name, text)
            return "good" in text or "nochg" in text

    async def _update_cloudflare(
        self, wan_name: str, hostname: str, zone_id: str, api_token: str, ip: str
    ) -> bool:
        """Update Cloudflare DNS A record via Cloudflare API v4."""
        if not hostname or not zone_id or not api_token:
            return False
        headers = {
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
        }
        list_url = f"https://api.cloudflare.com/client/v4/zones/{zone_id}/dns_records"
        params = {"type": "A", "name": hostname}

        async with self.session.get(
            list_url,
            headers=headers,
            params=params,
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status in (401, 403):
                raise DDNSAuthError(DDNS_PROVIDER_CLOUDFLARE, wan_name)
            if resp.status != 200:
                _LOGGER.error("Cloudflare list records returned status %s", resp.status)
                return False
            data = await resp.json()
            records = data.get("result", [])
            if not records:
                _LOGGER.error(
                    "A record for %s not found in Cloudflare zone %s",
                    hostname,
                    zone_id,
                )
                return False
            record_id = records[0]["id"]

        patch_url = (
            f"https://api.cloudflare.com/client/v4/zones/{zone_id}/dns_records/{record_id}"
        )
        payload = {"type": "A", "name": hostname, "content": ip}

        async with self.session.patch(
            patch_url,
            headers=headers,
            json=payload,
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status in (401, 403):
                raise DDNSAuthError(DDNS_PROVIDER_CLOUDFLARE, wan_name)
            if resp.status != 200:
                _LOGGER.error("Cloudflare patch record returned status %s", resp.status)
                return False
            res_data = await resp.json()
            return bool(res_data.get("success", False))

    async def _update_custom(
        self,
        wan_name: str,
        url_template: str,
        hostname: str | None,
        token: str | None,
        ip: str,
    ) -> bool:
        """Update via a custom URL template replacing {ip}, {hostname}, and {token}."""
        if not url_template:
            return False

        formatted_url = url_template.replace("{ip}", ip)
        if hostname:
            formatted_url = formatted_url.replace("{hostname}", hostname)
        if token:
            formatted_url = formatted_url.replace("{token}", token)

        headers = {"User-Agent": USER_AGENT}
        if token and "{token}" not in url_template:
            headers["Authorization"] = f"Bearer {token}"

        async with self.session.get(
            formatted_url,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status in (401, 403):
                raise DDNSAuthError(DDNS_PROVIDER_CUSTOM, wan_name)
            return resp.status in (200, 201, 204)

