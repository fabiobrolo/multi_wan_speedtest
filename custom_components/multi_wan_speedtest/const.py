"""Constants for the Multi WAN Speedtest & DDNS integration."""
from __future__ import annotations

from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "multi_wan_speedtest"
INTEGRATION_VERSION: Final = "1.3.4"

PLATFORMS: Final[list[Platform]] = [
    Platform.SENSOR,
    Platform.BUTTON,
    Platform.BINARY_SENSOR,
]

# Configuration Keys
CONF_WAN_COUNT: Final = "wan_count"
CONF_TEST_INTERVAL_MINUTES: Final = "test_interval_minutes"
CONF_SPEEDTEST_BACKEND: Final = "speedtest_backend"
CONF_GATEWAY_DEVICE_ID: Final = "gateway_device_id"
CONF_NOIP_USERNAME: Final = "noip_username"
CONF_NOIP_PASSWORD: Final = "noip_password"

# Speedtest Backends
SPEEDTEST_BACKEND_OOKLA: Final = "ookla"
SPEEDTEST_BACKEND_LIBRESPEED: Final = "librespeed"
SPEEDTEST_BACKENDS: Final[list[str]] = [
    SPEEDTEST_BACKEND_OOKLA,
    SPEEDTEST_BACKEND_LIBRESPEED,
]
DEFAULT_SPEEDTEST_BACKEND: Final = SPEEDTEST_BACKEND_OOKLA

CONF_ID: Final = "id"
CONF_FRIENDLY_NAME: Final = "friendly_name"
CONF_NOIP_HOSTNAME: Final = "noip_hostname"
CONF_PORT_START: Final = "port_start"
CONF_PORT_END: Final = "port_end"
CONF_CONTRACTED_DOWNLOAD: Final = "contracted_download_mbps"
CONF_CONTRACTED_UPLOAD: Final = "contracted_upload_mbps"

# DDNS Configuration
CONF_DDNS_PROVIDER: Final = "ddns_provider"
CONF_DDNS_HOSTNAME: Final = "ddns_hostname"
CONF_DDNS_USERNAME: Final = "ddns_username"
CONF_DDNS_TOKEN: Final = "ddns_token"
CONF_DDNS_CUSTOM_URL: Final = "ddns_custom_url"

DDNS_PROVIDER_NONE: Final = "none"
DDNS_PROVIDER_DUCKDNS: Final = "duckdns"
DDNS_PROVIDER_CLOUDFLARE: Final = "cloudflare"
DDNS_PROVIDER_NOIP: Final = "noip"
DDNS_PROVIDER_DYNU: Final = "dynu"
DDNS_PROVIDER_CUSTOM: Final = "custom"

DDNS_PROVIDERS: Final[list[str]] = [
    DDNS_PROVIDER_NONE,
    DDNS_PROVIDER_DUCKDNS,
    DDNS_PROVIDER_CLOUDFLARE,
    DDNS_PROVIDER_NOIP,
    DDNS_PROVIDER_DYNU,
    DDNS_PROVIDER_CUSTOM,
]

# Defaults & Operational Bounds
DEFAULT_WAN_COUNT: Final = 2
MIN_WAN_COUNT: Final = 1
MAX_WAN_COUNT: Final = 5
DEFAULT_TEST_INTERVAL_MINUTES: Final = 30
MIN_TEST_INTERVAL_MINUTES: Final = 5
MAX_TEST_INTERVAL_MINUTES: Final = 1440
DEFAULT_PORT_BASE: Final = 51000
DEFAULT_PORT_RANGE_OFFSET: Final = 99
MIN_PORT: Final = 1024
MAX_PORT: Final = 65535
DEFAULT_CONTRACTED_DOWNLOAD: Final = 400
DEFAULT_CONTRACTED_UPLOAD: Final = 200

# Reliability & Concurrency
MAX_CONSECUTIVE_FAILURES: Final = 3
SPEEDTEST_MAX_RETRIES: Final = 2
SPEEDTEST_TIMEOUT_SECONDS: Final = 40
REFRESH_DEBOUNCE_SECONDS: Final = 1.0

# Services
SERVICE_RUN_SPEEDTEST: Final = "run_speedtest"
ATTR_WAN_ID: Final = "wan_id"
ATTR_ENTRY_ID: Final = "entry_id"

# Storage
STORAGE_VERSION: Final = 1
STORAGE_KEY_PREFIX: Final = "multi_wan_speedtest"

