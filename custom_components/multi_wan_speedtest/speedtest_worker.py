"""Isolated child-process worker for source-port-bound speedtests and PBR probes.

This script is invoked by Multi WAN Speedtest via `asyncio.create_subprocess_exec`
so that source-port socket binding applies strictly to this short-lived child
process and never patches the Python standard library inside Home Assistant.

Supported speedtest backends:
- ``ookla``: Speedtest.net via Python ``speedtest-cli`` (default)
- ``librespeed``: Open-source multi-stream HTTPS via public LibreSpeed servers
  with automatic lowest-RTT server selection (zero extra dependencies)
"""
from __future__ import annotations

import concurrent.futures
import errno
import http.client
import json
import random
import re
import socket
import ssl
import sys
import threading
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

_LIBRESPEED_SERVERS_URL = "https://librespeed.org/backend-servers/servers.php"
_LIBRESPEED_FALLBACK_SERVERS: list[dict[str, Any]] = [
    {
        "id": 50,
        "name": "Frankfurt, Germany (Clouvider)",
        "server": "https://fra.speedtest.clouvider.net/backend",
        "dlURL": "garbage.php",
        "ulURL": "empty.php",
        "pingURL": "empty.php",
        "getIpURL": "getIP.php",
        "sponsorName": "Clouvider",
    },
    {
        "id": 51,
        "name": "Amsterdam, Netherlands (Clouvider)",
        "server": "https://ams.speedtest.clouvider.net/backend",
        "dlURL": "garbage.php",
        "ulURL": "empty.php",
        "pingURL": "empty.php",
        "getIpURL": "getIP.php",
        "sponsorName": "Clouvider",
    },
    {
        "id": 52,
        "name": "New York, United States (Clouvider)",
        "server": "https://nyc.speedtest.clouvider.net/backend",
        "dlURL": "garbage.php",
        "ulURL": "empty.php",
        "pingURL": "empty.php",
        "getIpURL": "getIP.php",
        "sponsorName": "Clouvider",
    },
]

_LIBRESPEED_THREADS = 4
_LIBRESPEED_DL_CHUNKS_MB = 6  # 6 MiB x 4 threads = 24 MiB total
_LIBRESPEED_UL_BYTES_PER_THREAD = 1_500_000  # 1.5 MB x 4 threads = 6 MB total
_LIBRESPEED_CHUNK_SIZE = 65_536
_LIBRESPEED_PHASE_DEADLINE_S = 12.0

_PROBE_URLS: tuple[str, ...] = (
    "https://api.ipify.org",
    "https://checkip.amazonaws.com",
    "https://ifconfig.me/ip",
)

_original_create_connection = socket.create_connection


def _install_child_source_port_binding(port_start: int, port_end: int) -> None:
    """Bind outgoing TCP connections in this child process to [port_start, port_end].

    Uses a thread-safe rotating port pool (without SO_REUSEPORT) so concurrent
    worker threads and sequential test phases never collide on the same 4-tuple
    in router NAT/conntrack TIME_WAIT tables.
    """
    if port_start <= 0 or port_end < port_start:
        return

    port_pool = list(range(port_start, port_end + 1))
    random.shuffle(port_pool)
    pool_lock = threading.Lock()
    pool_idx = [0]

    def _next_ports() -> list[int]:
        n = len(port_pool)
        with pool_lock:
            start = pool_idx[0] % n
            pool_idx[0] += 1
        return port_pool[start:] + port_pool[:start]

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
        ports = _next_ports()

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

    def _new_conn() -> http.client.HTTPConnection:
        if is_https:
            return http.client.HTTPSConnection(
                host, port, timeout=_LATENCY_PROBE_TIMEOUT_S
            )
        return http.client.HTTPConnection(
            host, port, timeout=_LATENCY_PROBE_TIMEOUT_S
        )

    conn: http.client.HTTPConnection | None = None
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

        for i in range(samples):
            path = f"{base_path}/latency.txt?x={int(time.time() * 1000)}_{i}"
            try:
                t0 = time.perf_counter()
                conn.request("GET", path, headers=headers)
                resp = conn.getresponse()
                resp.read()
                dt_ms = (time.perf_counter() - t0) * 1000.0
                if 200 <= resp.status < 400:
                    latencies.append(dt_ms)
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


def _run_speedtest_ookla(timeout: float) -> dict[str, Any]:
    """Execute a full speedtest via Ookla speedtest-cli."""
    import speedtest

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


def _join_url_path(base_path: str, rel: str) -> str:
    base = base_path.rstrip("/")
    rel_clean = rel.lstrip("/")
    return f"{base}/{rel_clean}" if base else f"/{rel_clean}"


def _open_http_conn(
    host: str, port: int, is_https: bool, timeout: float, ssl_ctx: ssl.SSLContext
) -> http.client.HTTPConnection:
    if is_https:
        return http.client.HTTPSConnection(host, port, timeout=timeout, context=ssl_ctx)
    return http.client.HTTPConnection(host, port, timeout=timeout)


def _fetch_librespeed_servers(timeout: float) -> list[dict[str, Any]]:
    """Fetch public LibreSpeed server directory with built-in fallback."""
    try:
        req = urllib.request.Request(
            _LIBRESPEED_SERVERS_URL, headers={"User-Agent": _LATENCY_USER_AGENT}
        )
        with urllib.request.urlopen(req, timeout=min(timeout, 5.0)) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            if isinstance(data, list) and data:
                return data
    except Exception:  # noqa: BLE001
        pass
    return list(_LIBRESPEED_FALLBACK_SERVERS)


def _select_best_librespeed_server(
    servers: list[dict[str, Any]],
) -> tuple[dict[str, Any], str]:
    """Select the lowest-RTT reachable LibreSpeed server via parallel TCP probes."""

    def _probe_one(srv: dict[str, Any]) -> tuple[float, dict[str, Any], str]:
        parsed = urlparse(str(srv.get("server", "")))
        host = parsed.hostname
        if not host:
            return float("inf"), srv, ""
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        sock: socket.socket | None = None
        try:
            infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
            ip = infos[0][4][0] if infos else host
            t0 = time.perf_counter()
            sock = socket.create_connection((ip, port), timeout=1.5)
            rtt = (time.perf_counter() - t0) * 1000.0
            return rtt, srv, ip
        except OSError:
            return float("inf"), srv, ""
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=min(8, max(1, len(servers)))
    ) as ex:
        candidates = list(ex.map(_probe_one, servers))

    valid = [c for c in candidates if c[0] < float("inf")]
    if not valid:
        raise RuntimeError("WAN unreachable: no LibreSpeed servers responded")
    valid.sort(key=lambda item: item[0])
    _, best_srv, best_ip = valid[0]
    return best_srv, best_ip


def _measure_tcp_latency(
    target_ip: str,
    port: int,
    samples: int = _LATENCY_PROBE_SAMPLES,
    timeout: float = _LATENCY_PROBE_TIMEOUT_S,
) -> dict[str, float | None]:
    """Measure avg/min/max network RTT, jitter, and loss via TCP connect probes."""
    empty: dict[str, float | None] = {
        "ping_avg_ms": None,
        "jitter": None,
        "ping_min_ms": None,
        "ping_max_ms": None,
        "packet_loss_pct": None,
    }
    latencies: list[float] = []
    failed = 0

    for _ in range(samples):
        sock: socket.socket | None = None
        try:
            t0 = time.perf_counter()
            sock = socket.create_connection((target_ip, port), timeout=timeout)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            latencies.append(dt_ms)
        except OSError:
            failed += 1
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        time.sleep(0.05)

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


_UNKNOWN_ISP_VALUES = {"", "unknown", "unknown isp", "n/a", "none", "null"}


def _clean_isp_name(raw: Any) -> str | None:
    """Normalize an ISP string, rejecting placeholder values and stripping ASN prefixes."""
    if not raw:
        return None
    text = str(raw).strip()
    if text.lower() in _UNKNOWN_ISP_VALUES:
        return None
    cleaned = re.sub(r"^AS\d+\s+", "", text, flags=re.IGNORECASE).strip()
    if cleaned.lower() in _UNKNOWN_ISP_VALUES:
        return None
    return cleaned


def _fetch_librespeed_client_info(
    host: str,
    port: int,
    is_https: bool,
    get_ip_path: str,
    ssl_ctx: ssl.SSLContext,
    timeout: float,
) -> dict[str, str | None]:
    """Fetch external IP and ISP from LibreSpeed getIP.php (with ipinfo.io fallback)."""
    info: dict[str, str | None] = {"external_ip": None, "isp": None, "country": None}

    try:
        conn = _open_http_conn(host, port, is_https, min(timeout, 5.0), ssl_ctx)
        try:
            conn.request(
                "GET",
                f"{get_ip_path}?isp=true",
                headers={"User-Agent": _LATENCY_USER_AGENT},
            )
            resp = conn.getresponse()
            body = resp.read().decode("utf-8", errors="ignore").strip()
            if 200 <= resp.status < 300 and body:
                try:
                    parsed = json.loads(body)
                    raw_str = str(parsed.get("processedString") or "")
                    if " - " in raw_str:
                        ip_part, isp_part = raw_str.split(" - ", 1)
                        info["external_ip"] = ip_part.strip() or None
                        info["isp"] = _clean_isp_name(isp_part)
                    raw_isp = parsed.get("rawIspInfo")
                    if isinstance(raw_isp, dict):
                        if not info["external_ip"] and raw_isp.get("ip"):
                            info["external_ip"] = str(raw_isp["ip"]).strip()
                        if not info["isp"]:
                            info["isp"] = _clean_isp_name(raw_isp.get("org"))
                        if raw_isp.get("country"):
                            info["country"] = str(raw_isp["country"])
                except json.JSONDecodeError:
                    if " - " in body:
                        ip_part, isp_part = body.split(" - ", 1)
                        info["external_ip"] = ip_part.strip() or None
                        info["isp"] = _clean_isp_name(isp_part)
                    else:
                        info["external_ip"] = body.split()[0]
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        pass

    if not info["external_ip"] or not info["isp"]:
        try:
            req = urllib.request.Request(
                "https://ipinfo.io/json", headers={"User-Agent": _LATENCY_USER_AGENT}
            )
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                if not info["external_ip"] and data.get("ip"):
                    info["external_ip"] = str(data["ip"]).strip()
                if not info["isp"]:
                    info["isp"] = _clean_isp_name(data.get("org"))
                if not info["country"] and data.get("country"):
                    info["country"] = str(data["country"])
        except Exception:  # noqa: BLE001
            pass

    return info


def _run_librespeed_download(
    host: str,
    port: int,
    is_https: bool,
    dl_path: str,
    ssl_ctx: ssl.SSLContext,
    timeout: float,
) -> tuple[int, float]:
    """Run multi-stream HTTP/HTTPS download from LibreSpeed garbage.php."""
    req_timeout = min(timeout, 12.0)
    barrier = threading.Barrier(_LIBRESPEED_THREADS)
    start_holder: list[float] = []
    start_lock = threading.Lock()
    phase_deadline: list[float] = []

    def _worker(idx: int) -> tuple[int, float]:
        conn = _open_http_conn(host, port, is_https, req_timeout, ssl_ctx)
        total = 0
        t_end = 0.0
        try:
            conn.connect()
            try:
                barrier.wait(timeout=4.0)
            except threading.BrokenBarrierError:
                pass
            with start_lock:
                if not start_holder:
                    now = time.perf_counter()
                    start_holder.append(now)
                    phase_deadline.append(now + _LIBRESPEED_PHASE_DEADLINE_S)
            deadline = phase_deadline[0]
            conn.request(
                "GET",
                f"{dl_path}?ckSize={_LIBRESPEED_DL_CHUNKS_MB}&r={random.random()}&s={idx}",
                headers={"User-Agent": _LATENCY_USER_AGENT, "Cache-Control": "no-cache"},
            )
            resp = conn.getresponse()
            if resp.status != 200:
                return 0, 0.0
            while True:
                if time.perf_counter() >= deadline:
                    break
                chunk = resp.read(_LIBRESPEED_CHUNK_SIZE)
                if not chunk:
                    break
                total += len(chunk)
            t_end = time.perf_counter()
        except Exception:  # noqa: BLE001
            if total > 0:
                t_end = time.perf_counter()
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
        return total, t_end

    with concurrent.futures.ThreadPoolExecutor(max_workers=_LIBRESPEED_THREADS) as ex:
        results = list(ex.map(_worker, range(_LIBRESPEED_THREADS)))

    bytes_recv = sum(b for b, _ in results)
    t0 = start_holder[0] if start_holder else time.perf_counter()
    ends = [te for b, te in results if b > 0 and te > t0]
    elapsed = max((max(ends) - t0) if ends else (time.perf_counter() - t0), 0.05)
    return bytes_recv, elapsed


def _run_librespeed_upload(
    host: str,
    port: int,
    is_https: bool,
    ul_path: str,
    ssl_ctx: ssl.SSLContext,
    timeout: float,
) -> tuple[int, float]:
    """Run multi-stream HTTP/HTTPS upload to LibreSpeed empty.php."""
    req_timeout = min(timeout, 12.0)
    payload_chunk = b"0" * _LIBRESPEED_CHUNK_SIZE
    barrier = threading.Barrier(_LIBRESPEED_THREADS)
    start_holder: list[float] = []
    start_lock = threading.Lock()

    def _worker(idx: int) -> tuple[int, float]:
        conn = _open_http_conn(host, port, is_https, req_timeout, ssl_ctx)
        sent = 0
        try:
            conn.connect()
            try:
                barrier.wait(timeout=4.0)
            except threading.BrokenBarrierError:
                pass
            with start_lock:
                if not start_holder:
                    start_holder.append(time.perf_counter())
            conn.putrequest("POST", f"{ul_path}?r={random.random()}&s={idx}")
            conn.putheader("User-Agent", _LATENCY_USER_AGENT)
            conn.putheader("Content-Type", "application/octet-stream")
            conn.putheader("Content-Length", str(_LIBRESPEED_UL_BYTES_PER_THREAD))
            conn.endheaders()

            remaining = _LIBRESPEED_UL_BYTES_PER_THREAD
            while remaining > 0:
                to_send = (
                    payload_chunk
                    if remaining >= _LIBRESPEED_CHUNK_SIZE
                    else payload_chunk[:remaining]
                )
                conn.send(to_send)
                sent += len(to_send)
                remaining -= len(to_send)

            resp = conn.getresponse()
            resp.read()
            if resp.status >= 400:
                return 0, 0.0
            return sent, time.perf_counter()
        except Exception:  # noqa: BLE001
            return 0, 0.0
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    with concurrent.futures.ThreadPoolExecutor(max_workers=_LIBRESPEED_THREADS) as ex:
        results = list(ex.map(_worker, range(_LIBRESPEED_THREADS)))

    bytes_sent = sum(b for b, _ in results)
    t0 = start_holder[0] if start_holder else time.perf_counter()
    ends = [te for b, te in results if b > 0 and te > t0]
    elapsed = max((max(ends) - t0) if ends else (time.perf_counter() - t0), 0.05)
    return bytes_sent, elapsed


def _run_speedtest_librespeed(timeout: float) -> dict[str, Any]:
    """Execute a full LibreSpeed multi-stream speedtest and latency quality burst."""
    t_start = time.monotonic()
    ssl_ctx = ssl.create_default_context()

    servers = _fetch_librespeed_servers(timeout)
    server, server_ip = _select_best_librespeed_server(servers)

    parsed = urlparse(str(server["server"]))
    host = parsed.hostname
    if not host:
        raise RuntimeError("Invalid LibreSpeed server URL")
    is_https = parsed.scheme == "https"
    port = parsed.port or (443 if is_https else 80)

    dl_path = _join_url_path(parsed.path, str(server.get("dlURL", "garbage.php")))
    ul_path = _join_url_path(parsed.path, str(server.get("ulURL", "empty.php")))
    ip_path = _join_url_path(parsed.path, str(server.get("getIpURL", "getIP.php")))

    client_info = _fetch_librespeed_client_info(
        host, port, is_https, ip_path, ssl_ctx, timeout
    )
    latency_quality = _measure_tcp_latency(server_ip, port)

    bytes_recv, dl_elapsed = _run_librespeed_download(
        host, port, is_https, dl_path, ssl_ctx, timeout
    )
    if bytes_recv <= 0:
        raise RuntimeError("Download test failed: 0 bytes received")

    bytes_sent, ul_elapsed = _run_librespeed_upload(
        host, port, is_https, ul_path, ssl_ctx, timeout
    )

    test_duration_s = round(time.monotonic() - t_start, 1)
    down_mbps = round((bytes_recv * 8) / (dl_elapsed * 1_000_000), 2)
    up_mbps = (
        round((bytes_sent * 8) / (ul_elapsed * 1_000_000), 2)
        if bytes_sent > 0
        else 0.0
    )
    ping_ms = latency_quality["ping_avg_ms"] or 0.0

    server_name = str(server.get("name") or host)
    server_country: str | None = None
    if "," in server_name:
        parsed_country = re.sub(
            r"\s*\([^)]*\)", "", server_name.rsplit(",", 1)[-1]
        ).strip()
        if parsed_country:
            server_country = parsed_country

    return {
        "down_mbps": down_mbps,
        "up_mbps": up_mbps,
        "ping": ping_ms,
        "jitter": latency_quality["jitter"],
        "ping_min_ms": latency_quality["ping_min_ms"],
        "ping_max_ms": latency_quality["ping_max_ms"],
        "packet_loss_pct": latency_quality["packet_loss_pct"],
        "external_ip": client_info["external_ip"],
        "isp": client_info["isp"] or "Unknown",
        "server": server_name,
        "server_sponsor": str(server.get("sponsorName") or "LibreSpeed"),
        "server_id": str(server.get("id")) if server.get("id") is not None else None,
        "server_country": server_country,
        "server_distance_km": None,
        "test_duration_s": test_duration_s,
        "last_test_data_mb": round((bytes_recv + bytes_sent) / (1024 * 1024), 2),
        "bytes_received_mb": round(bytes_recv / (1024 * 1024), 2),
        "bytes_sent_mb": round(bytes_sent / (1024 * 1024), 2),
    }


def _run_speedtest(
    port_start: int,
    port_end: int,
    timeout: float,
    backend: str = "ookla",
) -> dict[str, Any]:
    """Execute a full speedtest and latency quality burst using the chosen backend."""
    _install_child_source_port_binding(port_start, port_end)

    if backend == "librespeed":
        return _run_speedtest_librespeed(timeout)
    if backend == "ookla":
        return _run_speedtest_ookla(timeout)
    raise ValueError(f"Unsupported speedtest backend: {backend}")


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
            raise ValueError(
                "Usage: speedtest_worker.py <speedtest|probe> <start> <end> <timeout> [backend|user_agent]"
            )
        mode = argv[1]
        port_start = int(argv[2])
        port_end = int(argv[3])
        timeout = float(argv[4])

        if mode == "speedtest":
            backend = argv[5] if len(argv) > 5 else "ookla"
            data = _run_speedtest(port_start, port_end, timeout, backend=backend)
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
