"""Isolated child-process worker for source-port-bound speedtests and PBR probes.

This script is invoked by Multi WAN Speedtest via `asyncio.create_subprocess_exec`
so that source-port socket binding applies strictly to this short-lived child
process and never patches the Python standard library inside Home Assistant.
"""
from __future__ import annotations

import errno
import http.client
import json
import random
import socket
import sys
import time
from typing import Any
import urllib.error
from urllib.parse import urlparse
import urllib.request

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

_LATENCY_PROBE_SAMPLES = 8
_LATENCY_PROBE_TIMEOUT_S = 3.0
_LATENCY_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
)

_PROBE_URLS: tuple[str, ...] = (
    "https://api.ipify.org",
    "https://checkip.amazonaws.com",
    "https://ifconfig.me/ip",
)

_original_create_connection = socket.create_connection


def _install_child_source_port_binding(port_start: int, port_end: int) -> None:
    """Bind outgoing TCP connections in this child process to [port_start, port_end].

    Safe because this runs exclusively inside a dedicated short-lived child process
    dedicated to a single WAN operation (no Home Assistant code or other integrations).
    """
    if port_start <= 0 or port_end < port_start:
        return

    def _bound_create_connection(
        address: tuple[str, int],
        timeout: Any = socket._GLOBAL_DEFAULT_TIMEOUT,  # noqa: SLF001
        source_address: tuple[str, int] | None = None,
        *,
        all_errors: bool = False,
    ) -> socket.socket:
        if source_address is not None:
            return _original_create_connection(
                address, timeout, source_address, all_errors=all_errors
            )

        host, dest_port = address
        ports = list(range(port_start, port_end + 1))
        random.shuffle(ports)

        errors: list[OSError] = []
        addr_infos = socket.getaddrinfo(
            host, dest_port, socket.AF_INET, socket.SOCK_STREAM
        )
        if not addr_infos:
            addr_infos = socket.getaddrinfo(
                host, dest_port, socket.AF_UNSPEC, socket.SOCK_STREAM
            )

        for af, socktype, proto, _canonname, sa in addr_infos:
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
                    errors.append(err)
                    if sock is not None:
                        sock.close()
                    if err.errno in _ADDR_IN_USE_ERRNOS:
                        continue
                    break

        if errors:
            if all_errors:
                raise ExceptionGroup("create_connection failed", errors)
            raise errors[-1]
        raise OSError("getaddrinfo returned an empty list")

    socket.create_connection = _bound_create_connection  # type: ignore[assignment]


def _measure_latency_quality(
    server_url: str | None, samples: int = _LATENCY_PROBE_SAMPLES
) -> dict[str, float | None]:
    """Measure avg/min/max latency, jitter, and probe loss over a keep-alive connection."""
    empty: dict[str, float | None] = {
        "ping_avg_ms": None,
        "jitter": None,
        "ping_min_ms": None,
        "ping_max_ms": None,
        "packet_loss_pct": None,
    }
    if not server_url:
        return empty

    base_url = server_url.rsplit("/", 1)[0]
    parsed = urlparse(base_url)
    host = parsed.hostname
    if not host:
        return empty

    is_https = parsed.scheme == "https"
    port = parsed.port or (443 if is_https else 80)
    base_path = parsed.path.rstrip("/")
    headers = {
        "User-Agent": _LATENCY_USER_AGENT,
        "Connection": "keep-alive",
        "Cache-Control": "no-cache",
    }

    latencies: list[float] = []
    failed = 0
    conn: http.client.HTTPConnection | None = None

    def _new_conn() -> http.client.HTTPConnection:
        return (
            http.client.HTTPSConnection(host, port, timeout=_LATENCY_PROBE_TIMEOUT_S)
            if is_https
            else http.client.HTTPConnection(host, port, timeout=_LATENCY_PROBE_TIMEOUT_S)
        )

    try:
        conn = _new_conn()
        # Warmup request to complete TCP/TLS handshake outside timed samples
        try:
            conn.request("GET", f"{base_path}/latency.txt?x=warmup", headers=headers)
            resp = conn.getresponse()
            resp.read(64)
        except Exception:  # noqa: BLE001
            conn.close()
            conn = _new_conn()

        for idx in range(samples):
            path = f"{base_path}/latency.txt?x={int(time.time() * 1000)}{idx}"
            t0 = time.perf_counter()
            try:
                conn.request("GET", path, headers=headers)
                resp = conn.getresponse()
                resp.read(64)
                if resp.status < 400:
                    latencies.append((time.perf_counter() - t0) * 1000.0)
                else:
                    failed += 1
            except Exception:  # noqa: BLE001
                failed += 1
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
                conn = _new_conn()
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    if not latencies:
        return empty

    if len(latencies) >= 2:
        diffs = [abs(b - a) for a, b in zip(latencies, latencies[1:])]
        jitter_ms = round(sum(diffs) / len(diffs), 2)
    else:
        jitter_ms = 0.0

    return {
        "ping_avg_ms": round(sum(latencies) / len(latencies), 1),
        "jitter": jitter_ms,
        "ping_min_ms": round(min(latencies), 1),
        "ping_max_ms": round(max(latencies), 1),
        "packet_loss_pct": round((failed / samples) * 100.0, 1),
    }


def _run_speedtest(port_start: int, port_end: int, timeout: float) -> dict[str, Any]:
    """Execute a full speedtest and latency quality burst."""
    import speedtest

    _install_child_source_port_binding(port_start, port_end)

    t_start = time.monotonic()
    st = speedtest.Speedtest(secure=True, timeout=timeout)
    st.get_servers()
    st.get_best_server()

    client_info = st.results.client or {}
    server_info = st.results.server or {}
    latency_quality = _measure_latency_quality(server_info.get("url"))

    download_bps = st.download(threads=4)
    upload_bps = st.upload(threads=4, pre_allocate=False)

    test_duration_s = round(time.monotonic() - t_start, 1)
    down_mbps = round(download_bps / 1_000_000, 2)
    up_mbps = round(upload_bps / 1_000_000, 2)
    ping_ms = (
        latency_quality["ping_avg_ms"]
        if latency_quality["ping_avg_ms"] is not None
        else round(float(st.results.ping), 1)
    )

    bytes_recv = int(getattr(st.results, "bytes_received", 0) or 0)
    bytes_sent = int(getattr(st.results, "bytes_sent", 0) or 0)

    raw_dist = server_info.get("d")
    try:
        server_distance_km = round(float(raw_dist), 1) if raw_dist is not None else None
    except (ValueError, TypeError):
        server_distance_km = None

    return {
        "down_mbps": down_mbps,
        "up_mbps": up_mbps,
        "ping": ping_ms,
        "jitter": latency_quality["jitter"],
        "ping_min_ms": latency_quality["ping_min_ms"],
        "ping_max_ms": latency_quality["ping_max_ms"],
        "packet_loss_pct": latency_quality["packet_loss_pct"],
        "external_ip": client_info.get("ip"),
        "isp": client_info.get("isp"),
        "server": server_info.get("name"),
        "server_sponsor": server_info.get("sponsor"),
        "server_id": (
            str(server_info.get("id")) if server_info.get("id") is not None else None
        ),
        "server_country": server_info.get("country"),
        "server_distance_km": server_distance_km,
        "test_duration_s": test_duration_s,
        "last_test_data_mb": round((bytes_recv + bytes_sent) / (1024 * 1024), 2),
        "bytes_received_mb": round(bytes_recv / (1024 * 1024), 2),
        "bytes_sent_mb": round(bytes_sent / (1024 * 1024), 2),
    }


def _run_probe(
    port_start: int, port_end: int, timeout: float, user_agent: str
) -> dict[str, Any]:
    """Probe the external public IP using a local urllib opener."""
    _install_child_source_port_binding(port_start, port_end)

    start_ts = time.monotonic()
    last_error: str | None = None
    opener = urllib.request.build_opener()

    for url in _PROBE_URLS:
        req = urllib.request.Request(url, headers={"User-Agent": user_agent})
        try:
            with opener.open(req, timeout=timeout) as resp:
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


def main(argv: list[str]) -> int:
    """Entrypoint for the isolated child worker process."""
    real_stdout = sys.stdout
    # Keep stdout clean for the single JSON result payload
    sys.stdout = sys.stderr

    try:
        if len(argv) < 5:
            raise ValueError("Usage: speedtest_worker.py <speedtest|probe> <start> <end> <timeout> [user_agent]")
        mode = argv[1]
        port_start = int(argv[2])
        port_end = int(argv[3])
        timeout = float(argv[4])

        if mode == "speedtest":
            data = _run_speedtest(port_start, port_end, timeout)
        elif mode == "probe":
            user_agent = argv[5] if len(argv) > 5 else _LATENCY_USER_AGENT
            data = _run_probe(port_start, port_end, timeout, user_agent)
        else:
            raise ValueError(f"Unsupported worker mode: {mode}")

        payload: dict[str, Any] = {"ok": True, "data": data}
        exit_code = 0
    except Exception as exc:  # noqa: BLE001
        payload = {"ok": False, "error": str(exc)}
        exit_code = 1

    real_stdout.write(json.dumps(payload))
    real_stdout.flush()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
