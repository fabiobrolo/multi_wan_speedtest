"""DataUpdateCoordinator for Multi WAN Speedtest with isolated child-process execution and persistent storage."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import sys
from typing import Any, TypedDict

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CONTRACTED_DOWNLOAD,
    CONF_CONTRACTED_UPLOAD,
    CONF_DDNS_CUSTOM_URL,
    CONF_DDNS_HOSTNAME,
    CONF_DDNS_PROVIDER,
    CONF_FRIENDLY_NAME,
    CONF_ID,
    CONF_NOIP_HOSTNAME,
    CONF_PORT_END,
    CONF_PORT_START,
    CONF_SPEEDTEST_BACKEND,
    CONF_TEST_INTERVAL_MINUTES,
    DDNS_PROVIDER_NONE,
    DEFAULT_SPEEDTEST_BACKEND,
    DEFAULT_TEST_INTERVAL_MINUTES,
    DOMAIN,
    MAX_CONSECUTIVE_FAILURES,
    REFRESH_DEBOUNCE_SECONDS,
    SPEEDTEST_MAX_RETRIES,
    SPEEDTEST_TIMEOUT_SECONDS,
    STORAGE_KEY_PREFIX,
    STORAGE_VERSION,
)
from .ddns import DDNSAuthError, DDNSManager

_LOGGER = logging.getLogger(__name__)

_WORKER_SCRIPT = Path(__file__).with_name("speedtest_worker.py")
_SPEEDTEST_PROCESS_TIMEOUT_S = max(SPEEDTEST_TIMEOUT_SECONDS * 4, 150)


class WanLinkState(TypedDict, total=False):
    """Typed dictionary representing the runtime state of a single WAN interface."""

    connected: bool
    last_error: str | None
    down_mbps: float | None
    up_mbps: float | None
    ping: float | None
    jitter: float | None
    ping_min_ms: float | None
    ping_max_ms: float | None
    packet_loss_pct: float | None
    perf_down: float | None
    perf_up: float | None
    external_ip: str | None
    previous_ip: str | None
    last_ip_change: datetime | str | None
    isp: str | None
    server: str | None
    server_sponsor: str | None
    server_id: str | None
    server_country: str | None
    server_distance_km: float | None
    test_duration_s: float | None
    last_test_data_mb: float | None
    bytes_received_mb: float | None
    bytes_sent_mb: float | None
    last_updated: datetime | str | None
    last_online: datetime | str | None
    offline_since: datetime | str | None
    ddns_provider: str
    ddns_last_update: datetime | str | None
    consecutive_failures: int


type MultiWanRuntimeState = dict[str, WanLinkState]


async def async_run_worker(
    args: list[str],
    timeout: float,
    active_processes: set[asyncio.subprocess.Process] | None = None,
) -> dict[str, Any]:
    """Run the isolated child Python worker and return its decoded JSON data payload."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        str(_WORKER_SCRIPT),
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    if active_processes is not None:
        active_processes.add(proc)

    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(
            proc.communicate(), timeout=timeout
        )
    except TimeoutError as err:
        proc.kill()
        await proc.wait()
        raise TimeoutError(f"Worker timed out after {timeout:.0f}s") from err
    except asyncio.CancelledError:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise
    finally:
        if active_processes is not None:
            active_processes.discard(proc)

    raw_out = stdout_bytes.decode("utf-8", errors="replace").strip()
    if not raw_out:
        raw_err = stderr_bytes.decode("utf-8", errors="replace").strip()
        raise RuntimeError(raw_err or f"Worker exited with code {proc.returncode}")

    try:
        payload = json.loads(raw_out)
    except json.JSONDecodeError as err:
        raw_err = stderr_bytes.decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            f"Invalid worker JSON output: {raw_err or raw_out[:200]}"
        ) from err

    if not payload.get("ok"):
        raise RuntimeError(str(payload.get("error") or "Worker execution failed"))

    return dict(payload["data"])


class MultiWanCoordinator(DataUpdateCoordinator[MultiWanRuntimeState]):
    """Coordinator for Multi WAN Speedtest with persistent storage, DDNS, and failure tolerance."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config: dict[str, Any],
        entry: ConfigEntry,
    ) -> None:
        """Initialize the Multi WAN Speedtest coordinator."""
        self.config = config
        self.config_entry = entry
        self.entry_id = entry.entry_id
        self.links: list[dict[str, Any]] = config.get("links", [])
        self.ddns_manager = DDNSManager(async_get_clientsession(hass))
        self._store = Store[dict[str, Any]](
            hass, STORAGE_VERSION, f"{STORAGE_KEY_PREFIX}_{entry.entry_id}"
        )

        self._consecutive_failures: int = 0
        self._wan_consecutive_failures: dict[str, int] = {}
        self._execution_lock = asyncio.Lock()
        self._wan_locks: dict[str, asyncio.Lock] = {
            str(link[CONF_ID]): asyncio.Lock()
            for link in self.links
            if link.get(CONF_ID)
        }
        self._debounce_tasks: dict[str, asyncio.Task[None]] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._active_processes: set[asyncio.subprocess.Process] = set()

        interval_minutes = int(
            config.get(CONF_TEST_INTERVAL_MINUTES, DEFAULT_TEST_INTERVAL_MINUTES)
        )
        interval = timedelta(minutes=max(interval_minutes, 1))

        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name="Multi WAN Speedtest",
            update_interval=interval,
        )

    def _get_wan_lock(self, link_id: str) -> asyncio.Lock:
        """Return or create the asyncio.Lock for a specific WAN link."""
        if link_id not in self._wan_locks:
            self._wan_locks[link_id] = asyncio.Lock()
        return self._wan_locks[link_id]

    async def async_shutdown_tasks(self) -> None:
        """Cancel pending debounce tasks and terminate active worker subprocesses on unload."""
        for task in list(self._debounce_tasks.values()):
            if not task.done():
                task.cancel()
        self._debounce_tasks.clear()

        for proc in list(self._active_processes):
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
        self._active_processes.clear()

    async def async_load_cached_data(self) -> None:
        """Restore previously stored metrics from disk for instant startup."""
        try:
            cached = await self._store.async_load()
            restored: MultiWanRuntimeState = {}

            for link in self.links:
                l_id = str(link[CONF_ID])
                provider = str(link.get(CONF_DDNS_PROVIDER, DDNS_PROVIDER_NONE))
                l_data = (cached or {}).get(l_id) if isinstance(cached, dict) else None

                if isinstance(l_data, dict):
                    state_entry: WanLinkState = dict(l_data)  # type: ignore[assignment]
                    state_entry.setdefault("connected", True)
                    state_entry["ddns_provider"] = provider
                    state_entry.setdefault("consecutive_failures", 0)
                    restored[l_id] = state_entry

                    # Seed DDNS cache so startup does not unnecessarily re-push unchanged IPs
                    ext_ip = state_entry.get("external_ip")
                    ddns_up = state_entry.get("ddns_last_update")
                    parsed_up: datetime | None = None
                    if isinstance(ddns_up, datetime):
                        parsed_up = ddns_up
                    elif isinstance(ddns_up, str):
                        parsed_up = dt_util.parse_datetime(ddns_up)
                    hostname_or_url = (
                        link.get(CONF_DDNS_HOSTNAME)
                        or link.get(CONF_DDNS_CUSTOM_URL)
                        or link.get(CONF_NOIP_HOSTNAME)
                    )
                    self.ddns_manager.seed_cache(
                        provider,
                        str(hostname_or_url) if hostname_or_url else None,
                        str(ext_ip) if ext_ip else None,
                        parsed_up,
                    )
                else:
                    restored[l_id] = {
                        "connected": True,
                        "last_error": None,
                        "down_mbps": None,
                        "up_mbps": None,
                        "ping": None,
                        "perf_down": None,
                        "perf_up": None,
                        "external_ip": None,
                        "isp": None,
                        "server": None,
                        "last_updated": None,
                        "ddns_provider": provider,
                        "ddns_last_update": None,
                        "consecutive_failures": 0,
                    }

            if cached:
                _LOGGER.info("Restored cached Multi WAN Speedtest metrics from disk.")
            self.async_set_updated_data(restored)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Could not load Multi WAN Speedtest cache: %s", err)

    async def async_save_data(self) -> None:
        """Persist current coordinator state to disk, serializing datetime objects."""
        if not self.data:
            return
        try:
            serializable_data: dict[str, Any] = {}
            for link_id, link_data in self.data.items():
                if isinstance(link_data, dict):
                    link_copy = dict(link_data)
                    for dt_key in (
                        "last_updated",
                        "ddns_last_update",
                        "last_ip_change",
                        "last_online",
                        "offline_since",
                    ):
                        dt_val = link_copy.get(dt_key)
                        if isinstance(dt_val, datetime):
                            link_copy[dt_key] = dt_val.isoformat()
                    serializable_data[link_id] = link_copy
            await self._store.async_save(serializable_data)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Error saving Multi WAN Speedtest cache: %s", err)

    async def _async_update_data(self) -> MultiWanRuntimeState:
        """Periodic coordinator polling across all configured WAN links."""
        try:
            async with self._execution_lock:
                data = await asyncio.shield(self._async_run_all_speedtests())

            if not data:
                raise RuntimeError("Empty speedtest result set")

            any_connected = any(
                link_state.get("connected", False) for link_state in data.values()
            )
            if not any_connected and self.links:
                self._consecutive_failures += 1
                if self._consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                    first_err = next(
                        (
                            str(s.get("last_error"))
                            for s in data.values()
                            if s.get("last_error")
                        ),
                        "All WAN links failed speedtest",
                    )
                    if self.data is None:
                        raise UpdateFailed(
                            translation_domain=DOMAIN,
                            translation_key="update_failed",
                            translation_placeholders={"error": first_err},
                        )
                    _LOGGER.warning(
                        "All WAN links failed (%d/%d); preserving entity availability with cached state: %s",
                        self._consecutive_failures,
                        MAX_CONSECUTIVE_FAILURES,
                        first_err,
                    )
                else:
                    _LOGGER.warning(
                        "Transient speedtest failure across links (%d/%d); keeping previous state.",
                        self._consecutive_failures,
                        MAX_CONSECUTIVE_FAILURES,
                    )
            else:
                self._consecutive_failures = 0

            for link in self.links:
                link_id = str(link[CONF_ID])
                link_data = data.get(link_id, {})
                current_ip = link_data.get("external_ip")
                if current_ip:
                    self._schedule_background(
                        self._async_handle_ddns(link, str(current_ip)),
                        f"multi_wan_ddns_{link_id}",
                    )

            self._schedule_background(self.async_save_data(), "multi_wan_save_cache")
            return data

        except UpdateFailed:
            raise
        except Exception as err:  # noqa: BLE001
            self._consecutive_failures += 1
            if self._consecutive_failures < MAX_CONSECUTIVE_FAILURES and self.data is not None:
                _LOGGER.warning(
                    "Multi WAN Speedtest poll error (%d/%d); keeping previous state: %s",
                    self._consecutive_failures,
                    MAX_CONSECUTIVE_FAILURES,
                    err,
                )
                return self.data

            if self.data is not None:
                _LOGGER.error(
                    "Multi WAN Speedtest poll failed after %d attempts: %s",
                    self._consecutive_failures,
                    err,
                )
                return self.data

            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err

    def _schedule_background(self, coro: Any, name: str) -> asyncio.Task[Any]:
        """Schedule a background task tracked safely by Home Assistant."""
        task = self.hass.async_create_background_task(coro, name)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    async def _async_handle_ddns(self, link: dict[str, Any], current_ip: str) -> None:
        """Process DDNS update in background and persist timestamp on success."""
        link_id = str(link[CONF_ID])
        wan_name = str(link.get(CONF_FRIENDLY_NAME, link_id))
        try:
            status, timestamp = await self.ddns_manager.async_update(
                wan_name,
                link,
                self.config,
                current_ip,
            )
            if timestamp and self.data and link_id in self.data:
                updated_state: MultiWanRuntimeState = dict(self.data)
                link_copy: WanLinkState = dict(updated_state[link_id])  # type: ignore[assignment]
                link_copy["ddns_last_update"] = timestamp
                updated_state[link_id] = link_copy
                self.data = updated_state
                self.async_update_listeners()
                await self.async_save_data()
        except DDNSAuthError as auth_err:
            _LOGGER.error(
                "[%s] DDNS authentication failed (%s); triggering reauthentication flow.",
                wan_name,
                auth_err.provider,
            )
            self.config_entry.async_start_reauth(
                self.hass,
                data={
                    "wan_id": link_id,
                    "wan_name": wan_name,
                    "ddns_provider": auth_err.provider,
                },
            )

    async def async_trigger_wan_speedtest(self, link_id: str | None = None) -> None:
        """Schedule a non-blocking, debounced, and shielded speedtest in background.

        Safe to call from button entities or scripts running in `mode: restart`
        without ever risking CancelledError inside DataUpdateCoordinator._async_refresh.
        """
        target_key = link_id or "__all__"
        existing = self._debounce_tasks.pop(target_key, None)
        if existing and not existing.done():
            existing.cancel()

        async def _debounced_runner() -> None:
            try:
                await asyncio.sleep(REFRESH_DEBOUNCE_SECONDS)
            except asyncio.CancelledError:
                return

            if link_id:
                await self._async_execute_single_wan_refresh(link_id)
            else:
                for link in self.links:
                    lid = str(link[CONF_ID])
                    await self._async_execute_single_wan_refresh(lid)

        task = asyncio.create_task(
            _debounced_runner(),
            name=f"multi_wan_speedtest_trigger_{target_key}",
        )
        self._debounce_tasks[target_key] = task

    async def _async_execute_single_wan_refresh(self, link_id: str) -> None:
        """Execute a shielded speedtest for a single WAN link and notify listeners."""
        wan_lock = self._get_wan_lock(link_id)
        if wan_lock.locked():
            _LOGGER.debug(
                "Speedtest already in progress for WAN '%s'; skipping duplicate request.",
                link_id,
            )
            return

        async with wan_lock:
            try:
                async with self._execution_lock:
                    new_wan_data = await asyncio.shield(
                        self._async_run_single_speedtest(link_id)
                    )
            except asyncio.CancelledError:
                _LOGGER.debug(
                    "Caller cancelled during WAN '%s' speedtest; shielded worker continues safely.",
                    link_id,
                )
                return
            except Exception as err:  # noqa: BLE001
                _LOGGER.error("Unexpected error testing WAN '%s': %s", link_id, err)
                return

            if new_wan_data:
                current_data: MultiWanRuntimeState = (
                    dict(self.data) if self.data else {}
                )
                current_data[link_id] = new_wan_data
                if new_wan_data.get("connected", False):
                    self._consecutive_failures = 0
                self.data = current_data
                self.async_update_listeners()
                await self.async_save_data()

                link = next(
                    (l for l in self.links if str(l.get(CONF_ID)) == link_id), None
                )
                current_ip = new_wan_data.get("external_ip")
                if link and current_ip:
                    self._schedule_background(
                        self._async_handle_ddns(link, str(current_ip)),
                        f"multi_wan_ddns_{link_id}",
                    )

    async def async_request_refresh_for_wan(self, link_id: str) -> None:
        """Trigger a non-blocking speedtest refresh for a specific WAN link."""
        await self.async_trigger_wan_speedtest(link_id)

    async def _async_run_all_speedtests(self) -> MultiWanRuntimeState:
        """Run speedtests sequentially across all configured WAN interfaces."""
        results: MultiWanRuntimeState = dict(self.data) if self.data else {}
        for link in self.links:
            link_id = str(link[CONF_ID])
            res = await self._async_run_single_speedtest(link_id)
            if res:
                results[link_id] = res
        return results

    async def _async_run_single_speedtest(
        self, target_link_id: str
    ) -> WanLinkState | None:
        """Run speedtest for a single WAN in an isolated child Python process."""
        link = next(
            (l for l in self.links if str(l.get(CONF_ID)) == target_link_id), None
        )
        if not link:
            return None

        l_name = str(link.get(CONF_FRIENDLY_NAME, target_link_id))
        p_start = int(link.get(CONF_PORT_START, 0) or 0)
        p_end = int(link.get(CONF_PORT_END, 0) or 0)
        provider = str(link.get(CONF_DDNS_PROVIDER, DDNS_PROVIDER_NONE))
        backend = str(
            self.config.get(CONF_SPEEDTEST_BACKEND, DEFAULT_SPEEDTEST_BACKEND)
        )

        _LOGGER.info(
            "Starting Speedtest for %s (Backend: %s, Source ports %s-%s)",
            l_name,
            backend,
            p_start,
            p_end,
        )

        current_link_data: WanLinkState = dict(
            (self.data or {}).get(target_link_id, {})
        )  # type: ignore[assignment]
        last_exc: Exception | None = None

        for attempt in range(1, SPEEDTEST_MAX_RETRIES + 1):
            try:
                metrics = await async_run_worker(
                    [
                        "speedtest",
                        str(p_start),
                        str(p_end),
                        str(SPEEDTEST_TIMEOUT_SECONDS),
                        backend,
                    ],
                    timeout=_SPEEDTEST_PROCESS_TIMEOUT_S,
                    active_processes=self._active_processes,
                )

                down_mbps = float(metrics["down_mbps"])
                up_mbps = float(metrics["up_mbps"])
                c_down = float(link.get(CONF_CONTRACTED_DOWNLOAD, 0.0) or 0.0)
                c_up = float(link.get(CONF_CONTRACTED_UPLOAD, 0.0) or 0.0)
                perf_down = (
                    round((down_mbps / c_down) * 100, 1) if c_down > 0 else 0.0
                )
                perf_up = round((up_mbps / c_up) * 100, 1) if c_up > 0 else 0.0

                now_utc = dt_util.utcnow()
                current_ip = metrics.get("external_ip")
                prev_recorded_ip = current_link_data.get("external_ip")
                previous_ip = current_link_data.get("previous_ip")
                last_ip_change = current_link_data.get("last_ip_change")
                if (
                    current_ip
                    and prev_recorded_ip
                    and str(current_ip) != str(prev_recorded_ip)
                ):
                    previous_ip = str(prev_recorded_ip)
                    last_ip_change = now_utc

                self._wan_consecutive_failures[target_link_id] = 0

                return {
                    "connected": True,
                    "last_error": None,
                    "down_mbps": down_mbps,
                    "up_mbps": up_mbps,
                    "ping": metrics.get("ping"),
                    "jitter": metrics.get("jitter"),
                    "ping_min_ms": metrics.get("ping_min_ms"),
                    "ping_max_ms": metrics.get("ping_max_ms"),
                    "packet_loss_pct": metrics.get("packet_loss_pct"),
                    "perf_down": perf_down,
                    "perf_up": perf_up,
                    "external_ip": current_ip,
                    "previous_ip": previous_ip,
                    "last_ip_change": last_ip_change,
                    "isp": metrics.get("isp"),
                    "server": metrics.get("server"),
                    "server_sponsor": metrics.get("server_sponsor"),
                    "server_id": metrics.get("server_id"),
                    "server_country": metrics.get("server_country"),
                    "server_distance_km": metrics.get("server_distance_km"),
                    "test_duration_s": metrics.get("test_duration_s"),
                    "last_test_data_mb": metrics.get("last_test_data_mb"),
                    "bytes_received_mb": metrics.get("bytes_received_mb"),
                    "bytes_sent_mb": metrics.get("bytes_sent_mb"),
                    "last_updated": now_utc,
                    "last_online": now_utc,
                    "offline_since": None,
                    "ddns_provider": provider,
                    "ddns_last_update": current_link_data.get("ddns_last_update"),
                    "consecutive_failures": 0,
                }

            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt < SPEEDTEST_MAX_RETRIES:
                    _LOGGER.warning(
                        "[%s] Speedtest attempt %d/%d failed (%s); retrying...",
                        l_name,
                        attempt,
                        SPEEDTEST_MAX_RETRIES,
                        exc,
                    )
                    await asyncio.sleep(2.0)

        wan_failures = self._wan_consecutive_failures.get(target_link_id, 0) + 1
        self._wan_consecutive_failures[target_link_id] = wan_failures
        _LOGGER.error(
            "[%s] Speedtest failed after %d attempts (consecutive failures: %d): %s",
            l_name,
            SPEEDTEST_MAX_RETRIES,
            wan_failures,
            last_exc,
        )

        updated: WanLinkState = dict(current_link_data)  # type: ignore[assignment]
        updated["connected"] = False
        updated["last_error"] = str(last_exc) if last_exc else "Unknown error"
        updated["ddns_provider"] = provider
        updated["consecutive_failures"] = wan_failures
        if not updated.get("offline_since"):
            updated["offline_since"] = dt_util.utcnow()
        return updated
