"""Constants for the Librevee integration."""

from __future__ import annotations

DOMAIN = "librevee"

CARD_ASSET_BASE = "/librevee"
CARD_URL = f"{CARD_ASSET_BASE}/librevee-heater-card.js"
CARD_LIGHT_URL = f"{CARD_ASSET_BASE}/librevee-light-card.js"

CONF_ENABLE_MQTT_HUB = "enable_mqtt_hub"
CONF_MQTT_HOST = "mqtt_host"
CONF_MQTT_PORT = "mqtt_port"
CONF_ENABLE_OTA_ENDPOINT = "enable_ota_endpoint"

DEFAULT_ENABLE_MQTT_HUB = True
DEFAULT_MQTT_HOST = "0.0.0.0"
DEFAULT_MQTT_PORT = 18883
DEFAULT_ENABLE_OTA_ENDPOINT = True

SIGNAL_DEVICE_NEW = f"{DOMAIN}_device_new"
SIGNAL_DEVICE_UPDATE = f"{DOMAIN}_device_update"

MODE_AUTO = "auto"
MODE_LOW = "low"
MODE_MEDIUM = "medium"
MODE_HIGH = "high"
MODE_FAN_ONLY = "fan_only"

VALID_MODES: tuple[str, ...] = (
    MODE_AUTO,
    MODE_LOW,
    MODE_MEDIUM,
    MODE_HIGH,
    MODE_FAN_ONLY,
)

PRESET_AUTO = "Auto"
PRESET_LOW = "Low"
PRESET_MEDIUM = "Medium"
PRESET_HIGH = "High"
PRESET_FAN = "Fan"

PRESET_MODES: list[str] = [
    PRESET_AUTO,
    PRESET_LOW,
    PRESET_MEDIUM,
    PRESET_HIGH,
    PRESET_FAN,
]

MODE_TO_PRESET: dict[str, str] = {
    MODE_AUTO: PRESET_AUTO,
    MODE_LOW: PRESET_LOW,
    MODE_MEDIUM: PRESET_MEDIUM,
    MODE_HIGH: PRESET_HIGH,
    MODE_FAN_ONLY: PRESET_FAN,
}

PRESET_TO_MODE: dict[str, str] = {v: k for k, v in MODE_TO_PRESET.items()}

MIN_TEMP_F = 41
MAX_TEMP_F = 86
TEMP_STEP_F = 1

STATUS_POLL_INTERVAL_S = 60.0
POST_COMMAND_REFRESH_DELAY_S = 0.5
DEFAULT_CLIENT_TIMEOUT_S = 150.0

# --- Govee LAN lamps (H6072, H60B0) -------------------------------------------------
CONF_HOST = "host"
CONF_DEVICE_ID = "device_id"
CONF_SKU = "sku"
CONF_LAMP_NAME = "name"
CONF_VERSIONS = "versions"
CONF_MIGRATION = "migration"
CONF_POLL_INTERVAL = "poll_interval"
CONF_SEGMENT_COUNT = "segment_count"
CONF_TRANSPORT = "transport"
CONF_ESPHOME_PORT = "esphome_port"
CONF_ESPHOME_NOISE_PSK = "esphome_noise_psk"
CONF_UDP_STREAM = "udp_stream"
# Hardware identity of an ESPHome-mode lamp, learned from the lamp itself; the integration only
# follows it to a new address when a device there proves to have this MAC.
CONF_MAC = "mac"
CONF_ESPHOME_NAME = "esphome_name"

TRANSPORT_LAN = "lan"
TRANSPORT_ESPHOME = "esphome"
DEFAULT_TRANSPORT = TRANSPORT_LAN
DEFAULT_ESPHOME_PORT = 6053
DEFAULT_UDP_STREAM = True

DEFAULT_LAMP_POLL_INTERVAL_S = 30
DEFAULT_H6072_SEGMENTS = 8

SIGNAL_LAMP_UPDATE = f"{DOMAIN}_lamp_update"
SIGNAL_LAMP_CATALOGUE = f"{DOMAIN}_lamp_catalogue"

GOVEE_DOMAIN = "govee"

# AI looks (docs/ai-effects.md): one optional "Librevee AI" config entry
CONF_AI = "ai"
CONF_AI_KIND = "ai_kind"  # "ai_task", "conversation" or "openai"
CONF_AI_BASE_URL = "ai_base_url"
CONF_AI_MODEL = "ai_model"
CONF_AI_API_KEY = "ai_api_key"
CONF_AI_ENTITY = "ai_entity"  # an ai_task.* or conversation.* entity
CONF_AI_LOCAL = "ai_local"  # the agent runs on the user's own network: no request limit
CONF_AI_TIMEOUT = "ai_timeout"
CONF_AI_JSON_MODE = "ai_json_mode"
CONF_AI_VISION = "ai_vision"
AI_KIND_OPENAI = "openai"
AI_KIND_TASK = "ai_task"
AI_KIND_CONVERSATION = "conversation"
AI_UNIQUE_ID = "librevee_ai"
DEFAULT_AI_TIMEOUT_S = 25
