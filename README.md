# Multi WAN Speedtest & DDNS for Home Assistant

<p align="center">
  <img src="https://raw.githubusercontent.com/fabiobrolo/multi_wan_speedtest/main/custom_components/multi_wan_speedtest/brand/logo.png" alt="Multi WAN Speedtest & DDNS" width="320"/>
</p>

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/hacs/default)
[![Version](https://img.shields.io/badge/version-1.3.1-blue.svg)](https://github.com/fabiobrolo/multi_wan_speedtest/releases)
[![Home Assistant](https://img.shields.io/badge/home--assistant-2024.4%2B-brightgreen.svg)](https://www.home-assistant.io)

[🇺🇸 English](README.md) | [🇧🇷 Português](README.pt-BR.md)

---

A high-reliability custom **Home Assistant** integration designed to perform individual, accurate speed tests across multiple WAN connections (dual-WAN, multi-WAN) using **Source-Port Policy-Based Routing (PBR)** and manage per-WAN Dynamic DNS (DDNS) from a single Home Assistant host.

Built following **Home Assistant Platinum-tier architectural standards (HA 2024.4+ / 2026.x / Python 3.14)**, featuring strict PEP 695 typing (`type MultiWanConfigEntry = ConfigEntry[MultiWanData]` via `entry.runtime_data`), typed `DataUpdateCoordinator[MultiWanRuntimeState]`, `EntityDescription` dataclasses across all platforms, 100% dynamic gateway discovery (`via_device_id`), native `reconfigure` and `reauth` flows, transient failure tolerance (`_consecutive_failures < 3`), and non-blocking shielded action execution fully compatible with `mode: restart` scripts.

---

## Table of Contents
- [Recent Architectural Upgrades (v1.3.0)](#-recent-architectural-upgrades-v130)
- [Tested Hardware Compatibility Matrix](#-tested-hardware-compatibility-matrix)
- [Prerequisites: Dedicated User / API Token & Permissions](#-prerequisites-dedicated-user--api-token--permissions-recommended)
- [How It Works](#how-it-works)
- [Key Features](#key-features)
- [Optional Multi-Provider Dynamic DNS (DDNS)](#optional-multi-provider-dynamic-dns-ddns)
  - [Supported DDNS Providers](#supported-ddns-providers)
  - [Dynamic Step-by-Step UI Flow](#dynamic-step-by-step-ui-flow)
  - [Smart IP Change Detection](#smart-ip-change-detection)
- [Gateway Configuration Guide (Policy-Based Routing)](#gateway-configuration-guide)
  - [Step 1: Set a Static IP for Home Assistant](#step-1-set-a-static-ip-for-home-assistant)
  - [Step 2: Define Source Port Ranges](#step-2-define-source-port-ranges)
  - [Step 3: Create Policy-Based Routing (PBR) Rules](#step-3-create-policy-based-routing-pbr-rules)
  - [Firewall & Router Compatibility Notes](#firewall--router-compatibility-notes)
- [Installation](#-installation)
- [Configuration](#configuration)
- [Entities & Attributes](#entities--attributes)
- [Actions / Services](#actions--services)
- [Example Automations](#example-automations)
- [Lovelace Dashboard Card Examples](#lovelace-dashboard-card-examples)

---

## 🚀 Recent Architectural Upgrades (v1.3.0)

1. **Platinum-Tier Home Assistant Architecture:**
   * Strict PEP 695 typing (`type MultiWanConfigEntry = ConfigEntry[MultiWanData]`) stored in `entry.runtime_data` and structured `WanLinkState(TypedDict)` in `DataUpdateCoordinator`.
   * Standardized `EntityDescription` dataclasses (`SensorEntityDescription`, `BinarySensorEntityDescription`, `ButtonEntityDescription`) across all platforms.
   * Native `reconfigure` and `reauth` flows in `config_flow.py`, allowing seamless updates to the number of WAN interfaces, port ranges, test intervals, or DDNS credentials directly from the Home Assistant UI.
   * Proper exception routing (`ConfigEntryAuthFailed`, `ConfigEntryNotReady`, `ServiceValidationError`, and `UpdateFailed`) with full `translation_domain` and `translation_key` localization.

2. **Reliability Hardening & Race-Condition Protection:**
   * **Transient Failure Tolerance:** `_async_update_data` tracks consecutive failures (`_consecutive_failures < 3`) and preserves the last valid state before raising `UpdateFailed`, keeping entities available during brief network blips.
   * **Non-Blocking Action Execution (`mode: restart` Safe):** Manual button presses (`button.wan_<id>_run_speedtest`) and service calls (`multi_wan_speedtest.run_speedtest`) schedule speed tests in a debounced background task protected by `asyncio.shield(...)` and per-WAN `asyncio.Lock()`, preventing `asyncio.CancelledError` from ever setting `last_update_success = False` or dropping entities to `unavailable`.
   * **Automatic Retry:** Each WAN speedtest automatically retries transient server failures before marking the link offline.

3. **100% Dynamic Gateway Discovery (Zero Hardcode):**
   * Dynamically discovers your network gateway device in the Home Assistant Device Registry and links the unified `Multi WAN Speedtest` device via `via_device_id`, inheriting real manufacturer, model, and firmware version metadata without any hardcoded MAC addresses, device names, or models.

4. **Complete Localization (i18n) & Brand Assets:**
   * 100% key parity across `strings.json`, `translations/en.json`, `translations/pt-BR.json`, and `translations/pt.json`.
   * Full Light & Dark mode brand assets (`icon.png`, `icon@2x.png`, `logo.png`, `logo@2x.png`, `dark_icon.png`, `dark_icon@2x.png`, `dark_logo.png`, `dark_logo@2x.png`) for Home Assistant 2026.3+ and HACS.

---

## 📊 Tested Hardware Compatibility Matrix

The table below lists verified multi-WAN gateway hardware, firmware version, and operational feature status:

| Gateway Model / Firmware | Source-Port PBR Routing | Per-WAN Speedtest (1–5 Links) | Contracted Speed Efficiency | Per-WAN Public IP Detection | Multi-Provider DDNS Sync | Connectivity Binary Sensor | Automatic Gateway Linking (`via_device_id`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **TP-Link ER605 v1.0**<br>`1.3.2 Build 20251030 Rel.16640` | ✅ Supported | ✅ Supported | ✅ Supported | ✅ Supported | ✅ Supported | ✅ Supported | ✅ Supported |

---

## 🔐 Prerequisites: Dedicated User / API Token & Permissions (Recommended)

Before configuring the integration in Home Assistant (and any companion gateway integration or DDNS provider), it is **strongly recommended** to create dedicated credentials/tokens specifically for Home Assistant:

1. **Why use dedicated credentials / API tokens?**
   * Prevents session conflicts, rate-limiting, and temporary IP or account lockouts (`HTTP 401` / security lockouts) when personal administrator accounts are accessed simultaneously via web consoles or mobile apps.
   * Isolates audit logs on your router/controller and DNS providers so automated Home Assistant updates are clearly distinguishable from manual administrative changes.
   * Allows revoking or rotating tokens via the native **Reauthenticate (`reauth`)** flow without impacting other services.

2. **Required Permissions:**
   * **Multi-WAN Gateway / Controller (e.g., TP-Link Omada Controller / Gateway):**
     * Configure **Policy-Based Routing (PBR)** rules on the gateway mapping each WAN's source port range (e.g., `51000–51099` for WAN 1, `51100–51199` for WAN 2) from the Home Assistant static IP to the corresponding physical WAN interface.
     * If using a companion router integration in Home Assistant (such as Omada Open API), use a dedicated API client/user with **Site / Device Read** permissions so the gateway device is registered in Home Assistant and automatically linked via `via_device_id`.
   * **DDNS Providers (When DDNS is Enabled):**
     * **Cloudflare**: Create a scoped **API Token** (instead of using the Global API Key) restricted strictly to your target zone with **`Zone -> DNS -> Edit`** permission.
     * **No-IP / Dynu**: Generate a dedicated **DDNS Key / Update Password** (or sub-account credential) scoped only to dynamic DNS hostname updates (`nic/update`), avoiding exposure of your master account password.
     * **DuckDNS / Custom Webhook**: Use the dedicated domain token or bearer token with update privileges for the target hostname.

---

## How It Works

Standard network speed tests originate from the host operating system's default route. In a multi-WAN environment, a multi-homed router or firewall distributes traffic according to load balancing or failover rules, preventing Home Assistant from selectively choosing an individual WAN link to test.

**Multi WAN Speedtest solves this through Source Port Routing:**
1. When running a speed test for a given WAN interface, it dynamically binds outgoing HTTP/TCP connections to a designated **source port range** unique to that WAN (e.g., `51000-51099` for WAN 1, `51100-51199` for WAN 2).
2. The network router or firewall evaluates the packet's **source port** against a **Policy-Based Routing (PBR)** rule and directs the traffic out through the corresponding physical WAN link.
3. Strict thread-level socket isolation (`threading.get_ident()`) ensures that **only** Speedtest threads are bound to these ports, leaving all other Home Assistant traffic (cloud services, integrations, local streaming) completely untouched.

```
+-------------------------------------------------------------+
|                     Home Assistant                          |
|                                                             |
|  Speedtest WAN 1 (Source Ports: 51000-51099) --------------\ |
|  Speedtest WAN 2 (Source Ports: 51100-51199) --------------\ |
|  Normal Traffic (Ephemeral / System Ports) ---------------\ | |
+------------------------------------------------------------\-\+
                                                              \ \
                                                    [ Multi-WAN Gateway ]
                                                               |
                     +-----------------------------------------+-----------------------------------------+
                     | Policy: Source 51000-51099 -> WAN 1     | Policy: Source 51100-51199 -> WAN 2     |
                     v                                         v                                         v
               [ WAN 1 Link ]                            [ WAN 2 Link ]                       [ Default Routing ]
```

---

## Key Features

- **Multi-WAN Support**: Monitor and test between 1 and 5 individual WAN links simultaneously.
- **Fast Startup (Zero Boot Delay)**: Restores prior test metrics instantly from persistent storage (`Store`) upon Home Assistant restart. Speed tests execute asynchronously in the background only after Home Assistant finishes booting.
- **Single Consolidated Device**: All entities are grouped under a single `Multi WAN Speedtest` device, automatically linked to your main gateway router via Home Assistant's `via_device_id` hierarchy.
- **Contracted Bandwidth Efficiency**: Automatically calculates and tracks percentage efficiency against contracted download and upload speeds.
- **Connectivity Binary Sensors**: Native `connectivity` binary sensors report `on`/`off` status for each link, making link outage detection simple and instant.
- **Dedicated Service Action**: Service `multi_wan_speedtest.run_speedtest` enables on-demand testing of specific WANs or all WANs via scripts, buttons, or automations.
- **Optional Multi-Provider DDNS**: Detects the distinct public IP address on each WAN interface and can independently update DDNS records across multiple major providers. Completely optional and disabled by default.
- **Dynamic Configuration, Options, Reconfigure & Reauth Flows**: When configuring DDNS, the setup wizard dynamically adapts to show only the relevant credential fields for the selected provider with friendly, translated labels and validation against port range overlaps.
- **Clean Dashboard with Hidden Diagnostic Sensors**: Internal telemetry (such as the selected DDNS provider and the last DDNS update timestamp) is exposed via standard diagnostic sensors that are **hidden/disabled by default**, preventing dashboard clutter while remaining accessible for auditing.

---

## Optional Multi-Provider Dynamic DNS (DDNS)

Because each WAN interface routes through its own distinct ISP, each link has a different external public IP address. This integration allows you to assign and maintain dynamic DNS records independently for each WAN connection.

### Supported DDNS Providers

| Provider | Supported Service | Required Parameters |
| :--- | :--- | :--- |
| **None (Disabled)** | DDNS disabled (default). No external requests made. | None |
| **DuckDNS** | Free subdomains (`yourdomain.duckdns.org`) | **DuckDNS Subdomain**, **Token** |
| **Cloudflare** | Custom domains managed on Cloudflare DNS (API v4) | **A Record Name** (e.g. `wan1.mydomain.com`), **Zone ID**, **API Token** *(needs `Zone.DNS:Edit`)* |
| **No-IP** | Free & paid No-IP hostnames | **Hostname**, **Username / Email**, **Password** |
| **Dynu** | Free & paid Dynu domains | **Hostname**, **Username**, **Password / API Key** |
| **Custom / Webhook** | Any custom dynamic DNS endpoint supporting URL templates | **Update URL** with `{ip}` placeholder (e.g. `https://dns.example.com/update?ip={ip}`) and optional **Token** / auth header |

### Dynamic Step-by-Step UI Flow
1. On each WAN configuration page, select the desired provider from the localized dropdown (`Disabled (None)`, `DuckDNS`, `Cloudflare`, `No-IP`, `Dynu`, or `Custom URL (Webhook)`).
2. If **Disabled (None)** is chosen, the flow skips DDNS setup completely and advances directly to the next WAN.
3. If a specific provider is chosen, a dedicated screen opens requesting **only** the exact credentials required for that service.
4. Passwords, API tokens, and secret keys are automatically masked using Home Assistant's secure `PASSWORD` text selector.

### Smart IP Change Detection
- **Rate-Limit Safe**: The integration tracks the last known public IP for each link in memory and persistent storage. DDNS update requests are **only transmitted when the public IP actually changes**, preventing IP blocking or account suspension by DDNS providers.
- **Non-Blocking Asynchronous Tasks**: DDNS updates are scheduled in background `asyncio` tasks using Home Assistant's shared `aiohttp` client session (`async_get_clientsession`), ensuring speed tests and UI interactions never freeze or block.

---

## Gateway Configuration Guide

To enable source-port routing, your multi-WAN router or firewall must be configured with Policy-Based Routing (PBR) rules that map Home Assistant's source port ranges to specific WAN gateways.

### Step 1: Set a Static IP for Home Assistant
Ensure your Home Assistant host always uses the same IP address on your local network:
1. In your router's management console, navigate to **DHCP Server** / **DHCP Reservations** / **Static Leases**.
2. Assign a reserved IP to the Home Assistant MAC address (e.g., `192.168.1.50`).

### Step 2: Define Source Port Ranges
Define service or port objects for each WAN connection:
- **WAN 1 Port Range**: Protocol `TCP/UDP` (or `ALL`), Source Port Range `51000 - 51099`, Destination Port Range `1 - 65535` (`Any`).
- **WAN 2 Port Range**: Protocol `TCP/UDP` (or `ALL`), Source Port Range `51100 - 51199`, Destination Port Range `1 - 65535` (`Any`).
- *(Optional WAN 3, 4, 5)*: Allocate increments of 100 ports (e.g., `51200-51299`, `51300-51399`).

### Step 3: Create Policy-Based Routing (PBR) Rules
Create routing policies on your router to direct outbound packets based on the source port:

#### Rule 1: Route WAN 1 Speedtests
- **Name**: `Speedtest_Route_WAN1`
- **Source IP / Subnet**: Home Assistant IP (e.g., `192.168.1.50`)
- **Source Port**: `51000 - 51099`
- **Destination IP / Port**: `Any` (`0.0.0.0/0`)
- **Outgoing Interface / Gateway**: Select **WAN 1** interface

#### Rule 2: Route WAN 2 Speedtests
- **Name**: `Speedtest_Route_WAN2`
- **Source IP / Subnet**: Home Assistant IP (e.g., `192.168.1.50`)
- **Source Port**: `51100 - 51199`
- **Destination IP / Port**: `Any` (`0.0.0.0/0`)
- **Outgoing Interface / Gateway**: Select **WAN 2** interface

### Firewall & Router Compatibility Notes
- **TP-Link Omada (ER605 / ER7206 / ER8411)**:
  - Go to **Settings** > **Transmission** > **Policy Routing** (and create the corresponding Port Groups under **Profiles** > **Groups**).
  - Map the Home Assistant IP and source port group (`51000-51099` -> `WAN1`, `51100-51199` -> `WAN/LAN1` or `WAN2`).
- **pfSense / OPNsense**:
  - Go to **Firewall** > **Rules** > **LAN**. Create pass rules for `51000-51099` (`Gateway: WAN1_GW`) and `51100-51199` (`Gateway: WAN2_GW`) above the general LAN rule.
- **Mikrotik RouterOS**:
  - Go to **IP** > **Firewall** > **Mangle** (`chain=prerouting src-address=<HA_IP> protocol=tcp src-port=51000-51099 action=mark-routing new-routing-mark=to_wan1`) and map routing marks in **IP** > **Routes**.
- **UniFi Gateways**:
  - Go to **Settings** > **Routing** > **Policy-Based Routing** and route traffic from Home Assistant matching the source port ranges to the desired WAN interface.

---

## 📦 Installation

### Via HACS (Recommended)
1. Ensure [HACS](https://hacs.xyz/) is installed in your Home Assistant instance.
2. Open **HACS** -> click the three dots in the top right corner -> select **Custom repositories**.
3. Enter repository URL: `https://github.com/fabiobrolo/multi_wan_speedtest`
4. Select category: **Integration**.
5. Click **Add**, locate **Multi WAN Speedtest & DDNS**, and click **Download**.
6. Restart Home Assistant.

### Manual Installation
1. Copy the `custom_components/multi_wan_speedtest` directory into your Home Assistant `<config>/custom_components/` directory.
2. Restart Home Assistant.

---

## Configuration

### Initial Setup (Config Flow)
1. Go to **Settings** > **Devices & Services**.
2. Click **Add Integration** and search for **Multi WAN Speedtest & DDNS**.
3. **Step 1: Global Settings**:
   - **Number of WAN interfaces**: Total number of WAN links to monitor (`1` to `5`).
   - **Test Interval (minutes)**: Background test schedule (`5` to `1440` minutes, default: `30`).
4. **Step 2: Per-WAN Configuration** (repeats for each WAN interface):
   - **Internal Identifier**: Unique identifier string (e.g., `wan1`, `wan2`).
   - **Friendly Display Name**: Human-readable name (e.g., `WAN 1 Fiber`, `WAN 2 Cable`).
   - **Source Port Start / End**: Non-overlapping port range matching the router's policy routing rule (`1024`–`65535`, e.g., `51000` to `51099`).
   - **Contracted Download / Upload (Mbps)**: Advertised ISP bandwidth used to compute speed efficiency.
   - **DDNS Provider** *(Optional)*: Select `none`, `duckdns`, `cloudflare`, `noip`, `dynu`, or `custom`.
   - **DDNS Credentials** *(Optional)*: If a provider is chosen, a dedicated configuration step requests only the fields required for that service.

### Editing Settings (Options & Reconfigure Flows)
Click **Configure** (or **Reconfigure** in the three-dots menu) on the integration card at any time to adjust the number of WANs, test intervals, port ranges, contracted speeds, or DDNS provider settings. Orphaned entities from removed WANs are automatically cleaned up.

---

## Entities & Attributes

### Primary Metric Sensors
| Sensor (`translation_key`) | Entity ID Format | Unit / Class | Description |
| :--- | :--- | :--- | :--- |
| `down_mbps` | `sensor.multi_wan_speedtest_<id>_download` | Mbit/s (`data_rate`) | Measured download speed |
| `up_mbps` | `sensor.multi_wan_speedtest_<id>_upload` | Mbit/s (`data_rate`) | Measured upload speed |
| `ping` | `sensor.multi_wan_speedtest_<id>_ping` | ms (`duration`) | Latency to the selected test server |
| `perf_down` | `sensor.multi_wan_speedtest_<id>_download_efficiency` | % | `(measured_download / contracted_download) * 100` |
| `perf_up` | `sensor.multi_wan_speedtest_<id>_upload_efficiency` | % | `(measured_upload / contracted_upload) * 100` |
| `last_updated` | `sensor.multi_wan_speedtest_<id>_last_updated` | `timestamp` | Date & time of the most recent completed speed test |

### Diagnostic & DDNS Sensors (Hidden by Default)
| Sensor (`translation_key`) | Category / Class | Default State | Description |
| :--- | :--- | :--- | :--- |
| `external_ip` | Diagnostic | Disabled | Public IPv4 detected on this WAN link |
| `isp` | Diagnostic | Disabled | ISP name reported by the Speedtest server |
| `server` | Diagnostic | Disabled | Location/name of the Speedtest server |
| `ddns_provider` | Diagnostic | Disabled | Configured DDNS provider (`none`, `duckdns`, `cloudflare`, etc.) |
| `ddns_last_update` | `timestamp` / Diagnostic | Disabled | Date and time (UTC) of the last successful DDNS IP update |

### Binary Sensors & Buttons
| Platform | `translation_key` | Description |
| :--- | :--- | :--- |
| `binary_sensor` | `connectivity` | `on` when the link responds to tests; `off` if the link encounters routing or network failure after retries. |
| `button` | `run_speedtest` | Triggers an immediate non-blocking speedtest exclusively for this specific WAN link. |

### Entity Attributes
All entities expose:
- `contracted_download_mbps`: Contracted download bandwidth.
- `contracted_upload_mbps`: Contracted upload bandwidth.
- `port_range`: Assigned source port range (e.g., `51000-51099`).
- Connectivity binary sensors additionally expose `isp`, `external_ip`, and `last_error`.

---

## Actions / Services

### `multi_wan_speedtest.run_speedtest`
Schedules an immediate non-blocking speed test without waiting for the periodic polling interval.

#### Parameters:
- `wan_id` *(optional)*: The internal ID of the WAN interface to test (e.g., `"wan1"`). If omitted, all configured WAN interfaces are tested sequentially.
- `entry_id` *(optional)*: Specific config entry ID when multiple instances are configured.

```yaml
action: multi_wan_speedtest.run_speedtest
data:
  wan_id: "wan1"
```

---

## Example Automations

### 1. Alert When a WAN Link Goes Offline
```yaml
alias: "Alert: WAN Connection Dropped"
trigger:
  - platform: state
    entity_id:
      - binary_sensor.multi_wan_speedtest_wan1_connectivity
      - binary_sensor.multi_wan_speedtest_wan2_connectivity
    to: "off"
    for:
      minutes: 2
action:
  - action: notify.persistent_notification
    data:
      title: "WAN Link Offline"
      message: >
        Link {{ trigger.to_state.name }} is offline!
        Last known IP: {{ trigger.to_state.attributes.external_ip }}
        Error: {{ trigger.to_state.attributes.last_error }}
```

### 2. Alert When WAN Public IP Changes and DDNS Updates
*(Requires enabling the `external_ip` diagnostic sensor)*
```yaml
alias: "Alert: WAN Public IP Changed (DDNS Updated)"
trigger:
  - platform: state
    entity_id:
      - sensor.multi_wan_speedtest_wan1_external_ip
      - sensor.multi_wan_speedtest_wan2_external_ip
condition:
  - condition: template
    value_template: >
      {{ trigger.from_state is not none and trigger.to_state is not none and
         trigger.from_state.state not in ['unavailable', 'unknown', ''] and
         trigger.to_state.state not in ['unavailable', 'unknown', ''] and
         trigger.from_state.state != trigger.to_state.state }}
action:
  - action: notify.persistent_notification
    data:
      title: "WAN IP Changed"
      message: >
        {{ trigger.to_state.name }} changed public IP from {{ trigger.from_state.state }} to {{ trigger.to_state.state }}.
        DDNS was automatically synchronized!
```

---

## Lovelace Dashboard Card Examples

```yaml
type: vertical-stack
cards:
  - type: entities
    title: Multi WAN Speedtest & DDNS
    entities:
      - entity: binary_sensor.multi_wan_speedtest_wan1_connectivity
        name: WAN 1 Status
      - entity: sensor.wan_wan1_download
        name: WAN 1 Download
      - entity: sensor.wan_wan1_upload
        name: WAN 1 Upload
      - entity: sensor.wan_wan1_ping
        name: WAN 1 Ping
      - entity: button.wan_wan1_run_speedtest
        name: Test WAN 1
      - type: divider
      - entity: binary_sensor.multi_wan_speedtest_wan2_connectivity
        name: WAN 2 Status
      - entity: sensor.wan_wan2_download
        name: WAN 2 Download
      - entity: sensor.wan_wan2_upload
        name: WAN 2 Upload
      - entity: sensor.wan_wan2_ping
        name: WAN 2 Ping
      - entity: button.wan_wan2_run_speedtest
        name: Test WAN 2
```

