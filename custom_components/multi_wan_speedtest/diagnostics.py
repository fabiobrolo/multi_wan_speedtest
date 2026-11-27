"""Diagnostics support for Multi WAN Speedtest & DDNS."""
from __future__ import annotations

import logging
import time
from typing import Any
import urllib.error
import urllib.request

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from . import MultiWanConfigEntry
from .const import (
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
    CONF_NOIP_PASSWORD,
    CONF_NOIP_USERNAME,
    CONF_PORT_END,
    CONF_PORT_START,
    DDNS_PROVIDER_NONE,
    DOMAIN,
    INTEGRATION_VERSION,
    MAX_PORT,
    MIN_PORT,
)
from .coordinator import force_source_ports, install_socket_patch
from .entity import get_gateway_device

_LOGGER = logging.getLogger(__name__)

_PROBE_URLS: tuple[str, ...] = (
    "https://api.ipify.org",
    "https://checkip.amazonaws.com",
    "https://ifconfig.me/ip",
)
_PROBE_TIMEOUT_SECONDS = 5.0

_SENSITIVE_KEY_SUFFIXES: tuple[str, ...] = (
    CONF_DDNS_TOKEN,
    CONF_DDNS_USERNAME,
    CONF_DDNS_HOSTNAME,
    CONF_DDNS_CUSTOM_URL,
    CONF_NOIP_HOSTNAME,
    CONF_NOIP_USERNAME,
    CONF_NOIP_PASSWORD,
    "password",
    "token",
    "api_key",
    "secret",
)


def _collect_keys_to_redact(mapping: dict[str, Any]) -> set[str]:
    """Build the set of keys to redact, including per-WAN prefixed credentials."""
    keys: set[str] = set(_SENSITIVE_KEY_SUFFIXES)
    for key in mapping:
        lower = key.lower()
        if any(lower == suffix or lower.endswith(f"_{suffix}") for suffix in _SENSITIVE_KEY_SUFFIXES):
            keys.add(key)
    return keys


def _mask_ip(ip: str | None) -> str | None:
    """Partially mask an IPv4 or IPv6 address for safe sharing in public issues."""
    if not ip:
        return None
    cleaned = ip.strip()
    if "." in cleaned:
        parts = cleaned.split(".")
        if len(parts) == 4:
            return f"{parts[0]}.{parts[1]}.x.x"
    if ":" in cleaned:
        parts = cleaned.split(":")
        if len(parts) >= 2:
            return f"{parts[0]}:{parts[1]}::xxxx"
    return "REDACTED"


def _probe_external_ip(port_start: int | None = None, port_end: int | None = None) -> dict[str, Any]:
    """Perform a lightweight outbound HTTPS probe to detect the external IP.

    When port_start and port_end are provided, binds outbound sockets strictly to
    that source-port range to verify Policy-Based Routing (PBR) behavior.
    """
    install_socket_patch()
    start_ts = time.monotonic()
    last_error: str | None = None

    for url in _PROBE_URLS:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": f"HomeAssistant-MultiWanSpeedtest/{INTEGRATION_VERSION}"},
        )
        try:
            if port_start is not None and port_end is not None:
                with force_source_ports(port_start, port_end):
                    with urllib.request.urlopen(req, timeout=_PROBE_TIMEOUT_SECONDS) as resp:
                        raw_ip = resp.read().decode("utf-8", errors="ignore").strip()
            else:
                with urllib.request.urlopen(req, timeout=_PROBE_TIMEOUT_SECONDS) as resp:
                    raw_ip = resp.read().decode("utf-8", errors="ignore").strip()

            if raw_ip:
                return {
                    "reachable": True,
                    "ip": raw_ip,
                    "probe_endpoint": url,
                    "latency_ms": round((time.monotonic() - start_ts) * 1000, 1),
                    "error": None,
                }
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            last_error = str(err)
            continue

    return {
        "reachable": False,
        "ip": None,
        "probe_endpoint": None,
        "latency_ms": round((time.monotonic() - start_ts) * 1000, 1),
        "error": last_error or "Probe failed",
    }


def _check_port_ranges(links: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], bool, bool]:
    """Validate each WAN source port range and detect overlaps between links."""
    parsed: list[tuple[str, int, int, bool]] = []
    details: dict[str, dict[str, Any]] = {}
    all_valid = True

    for link in links:
        link_id = str(link.get(CONF_ID, ""))
        try:
            p_start = int(link.get(CONF_PORT_START, 0) or 0)
            p_end = int(link.get(CONF_PORT_END, 0) or 0)
        except (ValueError, TypeError):
            p_start, p_end = 0, 0

        valid = MIN_PORT <= p_start <= p_end <= MAX_PORT
        if not valid:
            all_valid = False

        parsed.append((link_id, p_start, p_end, valid))
        details[link_id] = {
            "port_start": p_start,
            "port_end": p_end,
            "port_range": f"{p_start}-{p_end}" if valid else None,
            "port_count": (p_end - p_start + 1) if valid else 0,
            "port_range_valid": valid,
            "overlaps_with": [],
        }

    non_overlapping = True
    for i, (id_a, start_a, end_a, valid_a) in enumerate(parsed):
        if not valid_a:
            continue
        for id_b, start_b, end_b, valid_b in parsed[i + 1 :]:
            if not valid_b:
                continue
            if max(start_a, start_b) <= min(end_a, end_b):
                non_overlapping = False
                details[id_a]["overlaps_with"].append(id_b)
                details[id_b]["overlaps_with"].append(id_a)

    return details, all_valid, non_overlapping


def _run_pbr_routing_diagnostics(
    links: list[dict[str, Any]],
    coordinator_data: dict[str, Any],
) -> dict[str, Any]:
    """Run live source-port probes and assess whether router PBR is working."""
    port_details, all_ports_valid, non_overlapping = _check_port_ranges(links)

    default_probe = _probe_external_ip()
    default_ip: str | None = default_probe.get("ip")

    # Assign deterministic anonymous labels (ip_a, ip_b, ...) so public issue
    # diagnostics prove whether WANs hit distinct IPs without leaking full IPs.
    ip_groups: dict[str, str] = {}

    def _get_ip_group(ip: str | None) -> str | None:
        if not ip:
            return None
        if ip not in ip_groups:
            letter = chr(ord("a") + len(ip_groups)) if len(ip_groups) < 26 else str(len(ip_groups) + 1)
            ip_groups[ip] = f"ip_{letter}"
        return ip_groups[ip]

    default_ip_group = _get_ip_group(default_ip)

    per_wan_probes: dict[str, dict[str, Any]] = {}
    distinct_probe_ips: set[str] = set()
    distinct_speedtest_ips: set[str] = set()
    reachable_wan_count = 0

    for link in links:
        link_id = str(link.get(CONF_ID, ""))
        p_info = port_details[link_id]
        st_data = coordinator_data.get(link_id, {}) if isinstance(coordinator_data, dict) else {}
        speedtest_ip = st_data.get("external_ip")
        if speedtest_ip:
            distinct_speedtest_ips.add(str(speedtest_ip))
            _get_ip_group(str(speedtest_ip))

        if p_info["port_range_valid"]:
            probe = _probe_external_ip(p_info["port_start"], p_info["port_end"])
        else:
            probe = {
                "reachable": False,
                "ip": None,
                "probe_endpoint": None,
                "latency_ms": None,
                "error": "Invalid source port range configured",
            }

        probe_ip: str | None = probe.get("ip")
        if probe["reachable"] and probe_ip:
            reachable_wan_count += 1
            distinct_probe_ips.add(probe_ip)

        probe_ip_group = _get_ip_group(probe_ip)
        speedtest_ip_group = _get_ip_group(str(speedtest_ip)) if speedtest_ip else None

        per_wan_probes[link_id] = {
            "friendly_name": link.get(CONF_FRIENDLY_NAME),
            "port_range": p_info["port_range"],
            "port_count": p_info["port_count"],
            "port_range_valid": p_info["port_range_valid"],
            "overlaps_with": p_info["overlaps_with"],
            "probe_reachable": probe["reachable"],
            "probe_endpoint": probe["probe_endpoint"],
            "probe_latency_ms": probe["latency_ms"],
            "probe_error": probe["error"],
            "probe_ip_masked": _mask_ip(probe_ip),
            "probe_ip_group": probe_ip_group,
            "matches_default_route_ip": (
                probe_ip == default_ip if (probe_ip and default_ip) else None
            ),
            "matches_last_speedtest_ip": (
                probe_ip == str(speedtest_ip) if (probe_ip and speedtest_ip) else None
            ),
            "last_speedtest_ip_masked": _mask_ip(str(speedtest_ip)) if speedtest_ip else None,
            "last_speedtest_ip_group": speedtest_ip_group,
            "last_speedtest_isp": st_data.get("isp"),
        }

    configured_wan_count = len(links)
    pbr_configured: bool | None
    if not all_ports_valid or not non_overlapping:
        status = "port_range_conflict"
        pbr_configured = False
        explanation = (
            "Invalid or overlapping source port ranges detected. Each WAN link must use "
            "a unique, non-overlapping source port range between 1024 and 65535 matching "
            "the router's Policy-Based Routing (PBR) rules."
        )
    elif configured_wan_count >= 2:
        if reachable_wan_count >= 2 and len(distinct_probe_ips) >= 2:
            if len(distinct_probe_ips) == reachable_wan_count:
                status = "configured"
                pbr_configured = True
                explanation = (
                    f"Source-port PBR is working properly: {reachable_wan_count}/{configured_wan_count} "
                    f"WAN links resolved {len(distinct_probe_ips)} distinct public IP addresses "
                    "across non-overlapping source port ranges."
                )
            else:
                status = "partial"
                pbr_configured = False
                explanation = (
                    f"Partial PBR routing detected: {reachable_wan_count} WAN links are reachable, "
                    f"but only {len(distinct_probe_ips)} distinct public IP addresses were observed. "
                    "Check that every WAN has its own PBR rule on the router."
                )
        elif reachable_wan_count >= 2 and len(distinct_probe_ips) == 1:
            status = "not_configured_same_ip"
            pbr_configured = False
            explanation = (
                f"Source-port PBR does NOT appear to be configured or matching on the router: "
                f"all {reachable_wan_count} reachable WAN links exited through the exact same "
                "public IP address. Verify your router's Policy-Based Routing (PBR) rules, "
                "Home Assistant's static IP, and source port ranges."
            )
        elif default_probe["reachable"] and reachable_wan_count < configured_wan_count:
            status = "blocked_or_unreachable"
            pbr_configured = False
            explanation = (
                f"Default route is reachable, but only {reachable_wan_count}/{configured_wan_count} "
                "WAN source port probes succeeded. One or more WAN links may be offline, or "
                "router/firewall PBR rules may be dropping traffic from those source ports."
            )
        else:
            status = "inconclusive"
            pbr_configured = None
            explanation = (
                "Unable to complete external connectivity probes to confirm PBR routing. "
                "Check internet connectivity and firewall egress rules."
            )
    elif configured_wan_count == 1:
        if reachable_wan_count == 1:
            only_probe = next(iter(per_wan_probes.values()))
            differs_from_default = only_probe.get("matches_default_route_ip") is False
            status = "single_wan_reachable"
            pbr_configured = True if differs_from_default else None
            if differs_from_default:
                explanation = (
                    "Single WAN probe succeeded and exited through a different public IP "
                    "than the host default route, confirming source-port PBR is active."
                )
            else:
                explanation = (
                    "Single WAN probe succeeded using the configured source port range "
                    "(exited through the same IP as the host default route, which is expected "
                    "when testing the primary WAN)."
                )
        elif default_probe["reachable"]:
            status = "blocked_or_unreachable"
            pbr_configured = False
            explanation = (
                "Default route is reachable, but the configured source port range probe failed. "
                "Check router/firewall PBR rules for this port range."
            )
        else:
            status = "inconclusive"
            pbr_configured = None
            explanation = "External probe could not reach test endpoints."
    else:
        status = "inconclusive"
        pbr_configured = None
        explanation = "No WAN links configured."

    return {
        "default_route_probe": {
            "reachable": default_probe["reachable"],
            "probe_endpoint": default_probe["probe_endpoint"],
            "latency_ms": default_probe["latency_ms"],
            "error": default_probe["error"],
            "ip_masked": _mask_ip(default_ip),
            "ip_group": default_ip_group,
        },
        "per_wan_probes": per_wan_probes,
        "pbr_routing_assessment": {
            "status": status,
            "pbr_configured": pbr_configured,
            "configured_wan_count": configured_wan_count,
            "reachable_wan_count": reachable_wan_count,
            "port_ranges_valid": all_ports_valid,
            "port_ranges_non_overlapping": non_overlapping,
            "distinct_probe_ips_count": len(distinct_probe_ips),
            "distinct_speedtest_ips_count": len(distinct_speedtest_ips),
            "explanation": explanation,
        },
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: MultiWanConfigEntry,
) -> dict[str, Any]:
    """Return diagnostics for a Multi WAN Speedtest & DDNS config entry."""
    coordinator = entry.runtime_data.coordinator
    coordinator_data: dict[str, Any] = dict(coordinator.data) if coordinator.data else {}

    merged_config = {**entry.data, **entry.options}
    redact_keys = _collect_keys_to_redact(merged_config)

    # Run live source-port PBR verification in executor so the event loop is never blocked
    pbr_routing_check = await hass.async_add_executor_job(
        _run_pbr_routing_diagnostics,
        coordinator.links,
        coordinator_data,
    )

    configured_gw = coordinator.config.get(CONF_GATEWAY_DEVICE_ID)
    gw_dev = get_gateway_device(
        hass,
        entry_id=entry.entry_id,
        configured_device_id=str(configured_gw) if configured_gw else None,
    )
    dev_reg = dr.async_get(hass)
    own_dev = dev_reg.async_get_device(identifiers={(DOMAIN, entry.entry_id)})

    wan_telemetry: dict[str, dict[str, Any]] = {}
    for link in coordinator.links:
        link_id = str(link.get(CONF_ID, ""))
        state = coordinator_data.get(link_id, {})
        last_up = state.get("last_updated")
        ddns_up = state.get("ddns_last_update")
        last_ip_change = state.get("last_ip_change")
        last_online = state.get("last_online")
        offline_since = state.get("offline_since")
        wan_telemetry[link_id] = {
            "friendly_name": link.get(CONF_FRIENDLY_NAME),
            "port_range": f"{link.get(CONF_PORT_START)}-{link.get(CONF_PORT_END)}",
            "contracted_download_mbps": link.get(CONF_CONTRACTED_DOWNLOAD),
            "contracted_upload_mbps": link.get(CONF_CONTRACTED_UPLOAD),
            "ddns_provider": link.get(CONF_DDNS_PROVIDER, DDNS_PROVIDER_NONE),
            "connected": state.get("connected"),
            "down_mbps": state.get("down_mbps"),
            "up_mbps": state.get("up_mbps"),
            "ping_ms": state.get("ping"),
            "jitter_ms": state.get("jitter"),
            "ping_min_ms": state.get("ping_min_ms"),
            "ping_max_ms": state.get("ping_max_ms"),
            "packet_loss_pct": state.get("packet_loss_pct"),
            "perf_down_pct": state.get("perf_down"),
            "perf_up_pct": state.get("perf_up"),
            "external_ip_masked": _mask_ip(state.get("external_ip")),
            "previous_ip_masked": _mask_ip(state.get("previous_ip")),
            "last_ip_change": (
                last_ip_change.isoformat()
                if hasattr(last_ip_change, "isoformat")
                else last_ip_change
            ),
            "isp": state.get("isp"),
            "server": state.get("server"),
            "server_sponsor": state.get("server_sponsor"),
            "server_distance_km": state.get("server_distance_km"),
            "test_duration_s": state.get("test_duration_s"),
            "last_test_data_mb": state.get("last_test_data_mb"),
            "last_updated": last_up.isoformat() if hasattr(last_up, "isoformat") else last_up,
            "last_online": last_online.isoformat() if hasattr(last_online, "isoformat") else last_online,
            "offline_since": (
                offline_since.isoformat()
                if hasattr(offline_since, "isoformat")
                else offline_since
            ),
            "ddns_last_update": ddns_up.isoformat() if hasattr(ddns_up, "isoformat") else ddns_up,
            "consecutive_failures": state.get("consecutive_failures", 0),
            "last_error": state.get("last_error"),
        }

    return {
        "integration": {
            "domain": DOMAIN,
            "version": INTEGRATION_VERSION,
            "home_assistant_version": HA_VERSION,
        },
        "config_entry": {
            "entry_id": entry.entry_id,
            "title": entry.title,
            "data": async_redact_data(dict(entry.data), redact_keys),
            "options": async_redact_data(dict(entry.options), redact_keys),
        },
        "gateway_device": {
            "detected": gw_dev is not None,
            "via_device_id_linked": bool(own_dev and own_dev.via_device_id),
            "manufacturer": gw_dev.manufacturer if gw_dev else None,
            "model": gw_dev.model if gw_dev else None,
            "sw_version": gw_dev.sw_version if gw_dev else None,
        },
        "coordinator": {
            "last_update_success": coordinator.last_update_success,
            "update_interval_seconds": (
                int(coordinator.update_interval.total_seconds())
                if coordinator.update_interval
                else None
            ),
            "consecutive_failures": coordinator._consecutive_failures,  # noqa: SLF001
            "wan_consecutive_failures": dict(coordinator._wan_consecutive_failures),  # noqa: SLF001
        },
        "pbr_routing_check": pbr_routing_check,
        "wan_links": wan_telemetry,
    }
