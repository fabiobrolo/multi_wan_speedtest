"""DataUpdateCoordinator for Multi WAN Speedtest with safe HTTP connection binding and persistent storage."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta
import errno
import logging
import random
import socket
import threading
import time
from typing import Any, TypedDict
import urllib.request

import speedtest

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
    CONF_TEST_INTERVAL_MINUTES,
    DDNS_PROVIDER_NONE,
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

# --- Strict Thread-Level Socket Isolation ---
_speedtest_lock = threading.Lock()
_active_speedtest_threads: dict[int, tuple[int, int]] = {}
_patch_installed = False

_original_create_connection = socket.create_connection
_original_thread_start = threading.Thread.start

_ADDR_IN_USE_ERRNOS = {
    errno.EADDRINUSE,
    errno.EADDRNOTAVAIL,
    errno.EACCES,
    98,
    99,
    48,
    49,
    10048,
    10049,
}


class WanLinkState(TypedDict, total=False):
    """Typed dictionary representing the runtime state of a single WAN interface."""

    connected: bool
    last_error: str | None
    down_mbps: float | None
    up_mbps: float | None
    ping: float | None
    perf_down: float | None
    perf_up: float | None
    external_ip: str | None
    isp: str | None
    server: str | None
    last_updated: datetime | str | None
    ddns_provider: str
    ddns_last_update: datetime | str | None
    consecutive_failures: int


type MultiWanRuntimeState = dict[str, WanLinkState]


def _bound_create_connection(
    address: tuple[str, int],
    timeout: Any = socket._GLOBAL_DEFAULT_TIMEOUT,  # noqa: SLF001
    source_address: tuple[str, int] | None = None,
    *,
    all_errors: bool = False,
) -> socket.socket:
    """Intercept outgoing TCP connections ONLY for active Speedtest threads.

    Sets SO_REUSEADDR and SO_REUSEPORT before binding so local ports in TIME_WAIT
    from recent speedtest runs can be reused immediately for new remote endpoints.
    """
    ident = threading.get_ident()
    with _speedtest_lock:
        port_range = _active_speedtest_threads.get(ident)

    if not port_range or source_address is not None:
        return _original_create_connection(address, timeout, source_address)

    start, end = port_range
    if start <= 0 or end < start:
        return _original_create_connection(address, timeout, source_address)

    host, dest_port = address
    ports = list(range(start, end + 1))
    random.shuffle(ports)

    last_err: Exception | None = None
    addr_infos = socket.getaddrinfo(
        host, dest_port, socket.AF_INET, socket.SOCK_STREAM
    )
    if not addr_infos:
        addr_infos = socket.getaddrinfo(
            host, dest_port, socket.AF_UNSPEC, socket.SOCK_STREAM
        )

    for res in addr_infos:
        af, socktype, proto, _canonname, sa = res
        for port in ports:
            sock: socket.socket | None = None
            try:
                sock = socket.socket(af, socktype, proto)
                if (
                    timeout is not socket._GLOBAL_DEFAULT_TIMEOUT  # noqa: SLF001
                    and timeout is not None
                ):
                    sock.settimeout(float(timeout))
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if hasattr(socket, "SO_REUSEPORT"):
                    try:
                        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                    except OSError:
                        pass
                bind_addr = ("::", port) if af == socket.AF_INET6 else ("0.0.0.0", port)
                sock.bind(bind_addr)
                sock.connect(sa)
                return sock
            except OSError as err:
                last_err = err
                if sock is not None:
                    sock.close()
                if err.errno in _ADDR_IN_USE_ERRNOS:
                    continue
                break

    if last_err is not None:
        raise last_err
    raise OSError("getaddrinfo returned an empty list")


def _hooked_thread_start(self: threading.Thread, *args: Any, **kwargs: Any) -> Any:
    """Propagate the bound source port range to child threads spawned by speedtest-cli."""
    parent_ident = threading.get_ident()
    with _speedtest_lock:
        port_range = _active_speedtest_threads.get(parent_ident)

    if port_range:
        orig_run = self.run

        def _wrapped_run(*a: Any, **k: Any) -> Any:
            child_ident = threading.get_ident()
            with _speedtest_lock:
                _active_speedtest_threads[child_ident] = port_range
            try:
                return orig_run(*a, **k)
            finally:
                with _speedtest_lock:
                    _active_speedtest_threads.pop(child_ident, None)

        self.run = _wrapped_run  # type: ignore[method-assign]

    return _original_thread_start(self, *args, **kwargs)


def install_socket_patch() -> None:
    """Idempotently install the thread-isolated socket patch."""
    global _patch_installed
    if not _patch_installed:
        socket.create_connection = _bound_create_connection  # type: ignore[assignment]
        threading.Thread.start = _hooked_thread_start  # type: ignore[method-assign]
        _patch_installed = True


def uninstall_socket_patch() -> None:
    """Restore original Python socket and threading functions."""
    global _patch_installed
    if _patch_installed:
        socket.create_connection = _original_create_connection
        threading.Thread.start = _original_thread_start  # type: ignore[method-assign]
        _patch_installed = False


@contextmanager
def force_source_ports(port_start: int, port_end: int):
    """Temporarily bind outgoing sockets to the given port range for the current thread."""
    ident = threading.get_ident()
    with _speedtest_lock:
        _active_speedtest_threads[ident] = (port_start, port_end)
    try:
        yield
    finally:
        with _speedtest_lock:
            _active_speedtest_threads.pop(ident, None)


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

        install_socket_patch()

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
        """Cancel any pending debounce tasks when unloading the config entry."""
        for task in list(self._debounce_tasks.values()):
            if not task.done():
                task.cancel()
        self._debounce_tasks.clear()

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
                    last_up = link_copy.get("last_updated")
                    if isinstance(last_up, datetime):
                        link_copy["last_updated"] = last_up.isoformat()
                    ddns_up = link_copy.get("ddns_last_update")
                    if isinstance(ddns_up, datetime):
                        link_copy["ddns_last_update"] = ddns_up.isoformat()
                    serializable_data[link_id] = link_copy
            await self._store.async_save(serializable_data)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Error saving Multi WAN Speedtest cache: %s", err)

    async def _async_update_data(self) -> MultiWanRuntimeState:
        """Periodic coordinator polling across all configured WAN links."""
        try:
            async with self._execution_lock:
                data = await asyncio.shield(
                    self.hass.async_add_executor_job(self._run_all_speedtests)
                )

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
                        self.hass.async_add_executor_job(
                            self._run_single_speedtest, link_id
                        )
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

    def _run_all_speedtests(self) -> MultiWanRuntimeState:
        """Run speedtests sequentially across all configured WAN interfaces (in executor)."""
        results: MultiWanRuntimeState = dict(self.data) if self.data else {}
        for link in self.links:
            link_id = str(link[CONF_ID])
            res = self._run_single_speedtest(link_id)
            if res:
                results[link_id] = res
        return results

    def _run_single_speedtest(self, target_link_id: str) -> WanLinkState | None:
        """Run speedtest for a single WAN interface with automatic retry on transient failure."""
        link = next(
            (l for l in self.links if str(l.get(CONF_ID)) == target_link_id), None
        )
        if not link:
            return None

        l_name = str(link.get(CONF_FRIENDLY_NAME, target_link_id))
        p_start = int(link.get(CONF_PORT_START, 0))
        p_end = int(link.get(CONF_PORT_END, 0))
        provider = str(link.get(CONF_DDNS_PROVIDER, DDNS_PROVIDER_NONE))

        _LOGGER.info(
            "Starting Speedtest for %s (Source ports %s-%s)",
            l_name,
            p_start,
            p_end,
        )

        opener = urllib.request.build_opener()
        opener.addheaders = [
            (
                "User-Agent",
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            )
        ]
        urllib.request.install_opener(opener)

        current_link_data: WanLinkState = dict(
            (self.data or {}).get(target_link_id, {})
        )  # type: ignore[assignment]
        last_exc: Exception | None = None

        for attempt in range(1, SPEEDTEST_MAX_RETRIES + 1):
            try:
                with force_source_ports(p_start, p_end):
                    st = speedtest.Speedtest(
                        secure=True, timeout=SPEEDTEST_TIMEOUT_SECONDS
                    )
                    st.get_servers()
                    st.get_best_server()

                    client_info = st.results.client or {}
                    current_ip = client_info.get("ip")

                    download_bps = st.download(threads=4)
                    upload_bps = st.upload(threads=4, pre_allocate=False)

                    down_mbps = round(download_bps / 1_000_000, 2)
                    up_mbps = round(upload_bps / 1_000_000, 2)

                    c_down = float(link.get(CONF_CONTRACTED_DOWNLOAD, 0.0) or 0.0)
                    c_up = float(link.get(CONF_CONTRACTED_UPLOAD, 0.0) or 0.0)

                    perf_down = (
                        round((down_mbps / c_down) * 100, 1) if c_down > 0 else 0.0
                    )
                    perf_up = round((up_mbps / c_up) * 100, 1) if c_up > 0 else 0.0

                    server_info = st.results.server or {}

                    self._wan_consecutive_failures[target_link_id] = 0

                    return {
                        "connected": True,
                        "last_error": None,
                        "down_mbps": down_mbps,
                        "up_mbps": up_mbps,
                        "ping": round(float(st.results.ping), 1),
                        "perf_down": perf_down,
                        "perf_up": perf_up,
                        "external_ip": current_ip,
                        "isp": client_info.get("isp"),
                        "server": server_info.get("name"),
                        "last_updated": dt_util.utcnow(),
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
                    time.sleep(2.0)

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
        return updated
