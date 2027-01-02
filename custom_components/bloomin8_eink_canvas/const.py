"""Constants for the BLOOMIN8 E-Ink Canvas integration."""

from typing import TypeGuard
import re
from ipaddress import IPv4Address, IPv4Network

DOMAIN = "bloomin8_eink_canvas"
RIPPLE_NAME = re.compile(r"[A-Za-z0-9_-]{1,32}")
MAX_RIPPLE_BYTES = 16 * 1024 * 1024

# API Endpoints - System APIs
ENDPOINT_STATUS = "/state"  # Endpoint for checking device status
ENDPOINT_DEVICE_INFO = "/deviceInfo"  # Endpoint for retrieving device information
ENDPOINT_SHOW = "/show"  # Endpoint for displaying images
ENDPOINT_SHOW_NEXT = "/showNext"  # Endpoint for showing the next image
ENDPOINT_SLEEP = "/sleep"  # Endpoint for putting device to sleep
ENDPOINT_REBOOT = "/reboot"  # Endpoint for rebooting device
ENDPOINT_CLEAR_SCREEN = "/clearScreen"  # Endpoint for clearing screen
ENDPOINT_SETTINGS = "/settings"  # Endpoint for writing settings
ENDPOINT_WHISTLE = "/whistle"  # Endpoint for keep-alive

# API Endpoints - Image APIs
ENDPOINT_UPLOAD = "/upload"  # Endpoint for uploading images
ENDPOINT_UPLOAD_MULTI = "/image/uploadMulti"  # Endpoint for uploading multiple images
ENDPOINT_DATA_UPLOAD = "/image/dataUpload"  # Endpoint for uploading dithered image data
ENDPOINT_DELETE_IMAGE = "/image/delete"  # Endpoint for deleting images

# API Endpoints - Gallery APIs
ENDPOINT_GALLERY_LIST = "/gallery/list"  # Endpoint for listing all galleries
ENDPOINT_GALLERY = "/gallery"  # Endpoint for gallery operations (GET/PUT/DELETE)

# API Endpoints - Playlist APIs
ENDPOINT_PLAYLIST_LIST = "/playlist/list"  # Endpoint for listing all playlists
ENDPOINT_PLAYLIST = "/playlist"  # Endpoint for playlist operations (GET/PUT/DELETE)

# Default Values
DEFAULT_NAME = "BLOOMIN8 Canvas"  # Default name for the device

# Image Settings
# Note: Resolution is now detected dynamically from device info (width/height fields)
# Supported resolutions:
#   7.3" Canvas: 480x800
#   13.3" Canvas: 1200x1600
#   28.5" Canvas: 2160x3060
SUPPORTED_FORMATS = ("JPEG", "PNG", "GIF", "BMP", "WEBP")

# Configuration
CONF_NAME = "name"
CONF_ORIENTATION = "orientation"
CONF_FILL_MODE = "fill_mode"
CONF_CONTAIN_COLOR = "contain_color"

CONF_MAC_ADDRESS = "mac_address"
CONF_BLUETOOTH_REACHED = "bluetooth_reached"
CONF_BLUETOOTH_PRESENCE = "bluetooth_presence"

# The frame logs USER for every wake that it did not start itself.
WAKE_REASONS = {
    "ALARM": "alarm", "LOWPOWER": "low_battery", "PLAYTICK": "playlist", "POWERON": "power_on", "USER": "external",
}

_PRIVATE_NETWORKS = tuple(IPv4Network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def firmware_version(version: object) -> tuple[int, ...]:
    if not isinstance(version, str) or not re.fullmatch(r"\d{1,9}\.\d{1,9}\.\d{1,9}", version):
        return ()
    return tuple(map(int, version.split(".")))


def supports_playlist_fixes(info: dict[str, object] | None) -> bool:
    return bool(
        info and info.get("screen_model") == "EL285TW2"
        and firmware_version(info.get("version")) >= (0, 3, 4)
    )


def is_private_frame_ip(host: str) -> bool:
    try:
        address = IPv4Address(host)
    except ValueError:
        return False
    return any(address in network for network in _PRIVATE_NETWORKS)


def normalize_bt_mac(address: str | None) -> str | None:
    if not isinstance(address, str):
        return None
    address = address.strip()
    pair = r"[0-9A-Fa-f]{2}"
    if not any(re.fullmatch(separator.join([pair] * 6), address) for separator in ("", ":", "-")):
        return None
    compact = address.replace(":", "").replace("-", "").upper()
    return ":".join(compact[i : i + 2] for i in range(0, 12, 2))


# Dispatcher signal base for notifying entities that cached runtime data changed.

# Confirmed BLE details from reverse engineering (mistrsoft/bloomin8_bt_wake)
BLE_SERVICE_UUID = "0000f000-0000-1000-8000-00805f9b34fb"
BLE_CHAR_UUID = "0000f001-0000-1000-8000-00805f9b34fb"
# Newer reverse engineering indicates wake behaves like a short "pulse":
# write 0x01 (assert) and then 0x00 (release).
BLE_WAKE_PAYLOAD_ON = b"\x01"
BLE_WAKE_PAYLOAD_OFF = b"\x00"
BLE_WAKE_PULSE: tuple[bytes, bytes] = (BLE_WAKE_PAYLOAD_ON, BLE_WAKE_PAYLOAD_OFF)
# Small gap between the two writes. Mirrors the mobile/desktop reference
# implementations which use a 1ms gap with `withoutResponse` writes.
BLE_WAKE_PULSE_GAP_SECONDS = 0.001

# Backwards compatibility: older call sites may still import BLE_WAKE_PAYLOAD.
BLE_WAKE_PAYLOAD = BLE_WAKE_PAYLOAD_ON

# 0xFFF0 is the device's communication GATT service. We use it only for
# advertisement discovery — it is not a wake target.
BLE_ALT_SERVICE_UUID = "0000fff0-0000-1000-8000-00805f9b34fb"

# Manufacturer / company identifier observed in advertisements (little-endian in
# raw bytes). Example: 0x013F == 319.
BLE_MANUFACTURER_ID = 0x013F

# Candidates used for discovery and wake attempts.
BLE_SERVICE_UUIDS: tuple[str, ...] = (BLE_SERVICE_UUID, BLE_ALT_SERVICE_UUID)
# Wake writes go ONLY to 0xF001. 0xFFF1 is a notify char; never write to it.
BLE_WAKE_CHAR_UUIDS: tuple[str, ...] = (BLE_CHAR_UUID,)

# Image processing options
ORIENTATION_PORTRAIT = "portrait"
ORIENTATION_LANDSCAPE = "landscape"

FILL_MODE_CONTAIN = "contain"
FILL_MODE_COVER = "cover"
FILL_MODE_AUTO = "auto"

# Default image processing settings
DEFAULT_ORIENTATION = ORIENTATION_PORTRAIT
DEFAULT_FILL_MODE = FILL_MODE_AUTO
DEFAULT_CONTAIN_COLOR = "white"

# Background colors for contain mode (key must be lowercase alphanumeric for HA translations)
CONTAIN_COLORS = {
    "white": "#FFFFFF",
    "black": "#000000",
}

# Error messages
ERROR_CANNOT_CONNECT = "cannot_connect"
ERROR_INVALID_AUTH = "invalid_auth"
ERROR_UNKNOWN = "unknown"

# Service targeting attributes
ATTR_DEVICE_ID = "device_id"
ATTR_ENTITY_ID = "entity_id"

# List of all services (for registration/cleanup)
SERVICE_NAMES = [
    "upload_image_url",
    "upload_image_data",
    "upload_images_multi",
    "upload_dithered_image_data",
    "delete_image",
]


def is_path_segment(value: object) -> TypeGuard[str]:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and value.isprintable()
        and value not in (".", "..")
        and not any(char in value for char in "/\\%?#\x00")
    )
