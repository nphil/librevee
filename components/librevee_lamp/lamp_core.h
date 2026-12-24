#pragma once

// Portable core of the Librevee lamp firmware: the controller UART frame, the controller's reports,
// base64, and the Govee LAN request parser. No ESPHome or hardware dependency, so
// tests/firmware/sim_lamp_core.cpp builds this exact file on the host.
//
// Wire format (docs/devices/h6072-wifi.md section 1.1):  55 01 len(u32 LE) cmd payload sum8
// All incoming bytes are untrusted: every length is checked before it is used and nothing is
// allocated from a length that came off the wire.

#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

namespace esphome {
namespace librevee_lamp {
namespace core {

static constexpr uint8_t FRAME_HEAD0 = 0x55;
static constexpr uint8_t FRAME_HEAD1 = 0x01;
static constexpr size_t FRAME_HEADER_LEN = 7;       // 55 01 len[4] cmd
static constexpr uint32_t MAX_PAYLOAD = 1015;       // the stock receiver rejects len >= 0x3F8
static constexpr size_t MAX_FRAME = FRAME_HEADER_LEN + MAX_PAYLOAD + 1;
static constexpr uint32_t FRAME_TIMEOUT_MS = 500;   // measured from the start marker, not per byte
static constexpr size_t APP_FRAME_LEN = 20;         // one Govee app frame (the ptReal unit)
static constexpr size_t MAX_APP_FRAMES = 50;        // stock limit per 0x83 frame

// Wi-Fi chip -> controller commands
static constexpr uint8_t TX_IDENTITY_REQUEST = 0x81;
static constexpr uint8_t TX_STATE_REQUEST = 0x82;
static constexpr uint8_t TX_APP_FRAMES = 0x83;
static constexpr uint8_t TX_TURN = 0x86;
static constexpr uint8_t TX_BRIGHTNESS = 0x87;
static constexpr uint8_t TX_COLOR = 0x88;
static constexpr uint8_t TX_RAZER = 0x30;
static constexpr uint8_t TX_TIME_EPOCH = 0x23;
static constexpr uint8_t TX_VERSIONS = 0xA8;
static constexpr uint8_t TX_CLOCK = 0xAA;
static constexpr uint8_t TX_LINK_STATE = 0xAC;
static constexpr uint8_t TX_PING_REPLY = 0xAE;
static constexpr uint8_t TX_SERVICE_REPLY = 0xAF;

// Controller -> Wi-Fi chip commands
static constexpr uint8_t RX_PASSTHROUGH_BLOB = 0x03;
static constexpr uint8_t RX_TIME_REQUEST = 0x13;
static constexpr uint8_t RX_APP_REPLY = 0x63;
static constexpr uint8_t RX_APP_REPLY_UPLOAD = 0x64;
static constexpr uint8_t RX_IDENTITY = 0xC0;
static constexpr uint8_t RX_STATE = 0xC1;
static constexpr uint8_t RX_BRIGHTNESS = 0xC2;
static constexpr uint8_t RX_COLOR = 0xC3;
static constexpr uint8_t RX_WIFI_CONFIG = 0xC4;
static constexpr uint8_t RX_WIFI_JOB = 0xC5;
static constexpr uint8_t RX_FACTORY_RESET = 0xC6;
static constexpr uint8_t RX_TIMEZONE = 0xC7;
static constexpr uint8_t RX_VERSIONS_REQUEST = 0xC8;
static constexpr uint8_t RX_CLOCK_REQUEST = 0xCA;
static constexpr uint8_t RX_BASE_URL = 0xCB;
static constexpr uint8_t RX_LINK_REQUEST = 0xCC;
static constexpr uint8_t RX_PING = 0xCE;
static constexpr uint8_t RX_SERVICE_CONFIG = 0xCF;
static constexpr uint8_t RX_GID_CHUNK = 0xD0;
static constexpr uint8_t RX_MATTER_REQUEST = 0xD1;
static constexpr uint8_t RX_IGNORED = 0xD3;
static constexpr uint8_t RX_HTTP_UPLOAD = 0xF1;

// --- lamp profiles ---------------------------------------------------------------------------

/// What differs between the lamps on the same UART dialect. Everything else is shared.
struct Profile {
  const char *name;            // YAML `model:` value
  const char *sku;             // C0 SKU and LAN `sku`
  uint16_t min_kelvin;         // white range the controller takes in 0x88 / colorwc
  uint16_t max_kelvin;
  uint8_t razer_max_points;    // B0 colour count limit of the controller board
  uint8_t service_max_version; // highest 0xCF layout this profile accepts
  bool zones;                  // ripple / side / bottom zones with the two-of-three rule
  bool identity_first;         // boot order: 81 before 82 (Lyra); false: 82 + B3 query, then 81
  uint8_t music_mode;          // `33 05 <mode>` of the built-in music modes (0x16 is one on both lamps)
  const char *wifi_hard;       // default Wi-Fi hardware version told to the controller
  uint32_t flash_window_end;   // first flash offset after the stock updater's slot write window (boot guard bound)
};

// Lyra: docs/devices/h6072-wifi.md. Uplighter: docs/devices/h60b0-wifi.md and h60b0-light-controller.md.
// flash_window_end: the stock updater accepts slot writes only below it (H6072 0x1CC000, observed in
// FUN_9b029c8c; H60B0 0x3AC000, observed at 0x9b0322bc). User data starts there; the boot guard never writes at or above it.
static constexpr Profile PROFILE_H6072{"h6072", "H6072", 2000, 9000, 16, 3, false, true, 0x0F, "1.02.00", 0x1CC000};
static constexpr Profile PROFILE_H60B0{"h60b0", "H60B0", 2700, 6500, 9, 5, true, false, 0x13, "1.04.01", 0x3AC000};

/// The controller's own music modes read the audio buffer themselves; see MicControl.
inline bool is_music_mode(const Profile &profile, uint8_t mode) { return mode == profile.music_mode || mode == 0x16; }

/// True when an app-frame payload switches the lamp into a built-in music mode.
inline bool starts_music(const Profile &profile, const uint8_t *p, size_t len) {
  for (size_t i = 0; i + APP_FRAME_LEN <= len; i += APP_FRAME_LEN) {
    if (p[i] == 0x33 && p[i + 1] == 0x05 && is_music_mode(profile, p[i + 2]))
      return true;
  }
  return false;
}

inline const Profile *profile_by_name(const char *name) {
  if (name == nullptr)
    return nullptr;
  if (strcmp(name, PROFILE_H6072.name) == 0)
    return &PROFILE_H6072;
  if (strcmp(name, PROFILE_H60B0.name) == 0)
    return &PROFILE_H60B0;
  return nullptr;
}

inline uint8_t sum8(const uint8_t *data, size_t len) {
  uint8_t sum = 0;
  for (size_t i = 0; i < len; i++)
    sum = static_cast<uint8_t>(sum + data[i]);
  return sum;
}

/// Builds one frame into `out`. Returns its length, or 0 when the payload is too long or `cap` too small.
inline size_t build_frame(uint8_t cmd, const uint8_t *payload, size_t len, uint8_t *out, size_t cap) {
  if (len > MAX_PAYLOAD || cap < len + FRAME_HEADER_LEN + 1)
    return 0;
  out[0] = FRAME_HEAD0;
  out[1] = FRAME_HEAD1;
  out[2] = static_cast<uint8_t>(len);
  out[3] = static_cast<uint8_t>(len >> 8);
  out[4] = 0;
  out[5] = 0;
  out[6] = cmd;
  if (len != 0)
    memcpy(out + FRAME_HEADER_LEN, payload, len);
  out[FRAME_HEADER_LEN + len] = sum8(out, FRAME_HEADER_LEN + len);
  return len + FRAME_HEADER_LEN + 1;
}

/// Byte-at-a-time frame receiver with a fixed buffer. Partial frames survive split reads; a bad
/// length, bad checksum or a frame older than 500 ms drops only the first byte of the candidate,
/// so a real frame that starts inside the corrupt one (or right behind it) is still found.
class FrameParser {
 public:
  uint32_t frames_ok{0};
  uint32_t bad_length{0};
  uint32_t bad_checksum{0};
  uint32_t timeouts{0};
  uint32_t garbage_bytes{0};

  /// Feeds one byte. Returns true when a complete valid frame is ready (see cmd/payload/length).
  bool feed(uint8_t byte, uint32_t now_ms) {
    // Callers drain with `while (ready()) { use; consume(); }`; a frame left behind is discarded.
    if (this->ready_)
      this->consume();
    if (this->n_ >= MAX_FRAME)
      this->n_ = 0;
    if (this->n_ == 0)
      this->start_ms_ = now_ms;
    this->buf_[this->n_++] = byte;
    return this->evaluate_(now_ms);
  }

  /// Expires a partial frame that is older than the timeout. Returns true if that exposed a
  /// complete frame inside the stale bytes.
  bool tick(uint32_t now_ms) {
    if (this->ready_ || this->n_ == 0 || now_ms - this->start_ms_ <= FRAME_TIMEOUT_MS)
      return this->ready_;
    this->timeouts++;
    this->drop_first_(now_ms);
    return this->evaluate_(now_ms);
  }

  /// Removes the ready frame. Returns true when another complete frame was already buffered.
  bool consume() {
    if (!this->ready_)
      return false;
    size_t used = this->frame_len_;
    this->frames_ok++;
    this->ready_ = false;
    this->frame_len_ = 0;
    this->n_ -= used;
    if (this->n_ != 0)
      memmove(this->buf_, this->buf_ + used, this->n_);
    return this->n_ != 0 && this->evaluate_(this->start_ms_);
  }

  bool ready() const { return this->ready_; }
  uint8_t cmd() const { return this->buf_[6]; }
  const uint8_t *payload() const { return this->buf_ + FRAME_HEADER_LEN; }
  size_t length() const { return this->frame_len_ - FRAME_HEADER_LEN - 1; }

  void reset() {
    this->n_ = 0;
    this->ready_ = false;
    this->frame_len_ = 0;
  }

 protected:
  void drop_first_(uint32_t now_ms) {
    this->n_--;
    if (this->n_ != 0)
      memmove(this->buf_, this->buf_ + 1, this->n_);
    this->start_ms_ = now_ms;
  }

  bool evaluate_(uint32_t now_ms) {
    while (this->n_ != 0) {
      if (this->buf_[0] != FRAME_HEAD0 || (this->n_ >= 2 && this->buf_[1] != FRAME_HEAD1)) {
        this->garbage_bytes++;
        this->drop_first_(now_ms);
        continue;
      }
      if (this->n_ < 6)
        return false;
      uint32_t len = static_cast<uint32_t>(this->buf_[2]) | (static_cast<uint32_t>(this->buf_[3]) << 8) |
                     (static_cast<uint32_t>(this->buf_[4]) << 16) | (static_cast<uint32_t>(this->buf_[5]) << 24);
      // Compared as a plain u32 before anything is added to it, so it cannot wrap.
      if (len > MAX_PAYLOAD) {
        this->bad_length++;
        this->drop_first_(now_ms);
        continue;
      }
      size_t total = static_cast<size_t>(len) + FRAME_HEADER_LEN + 1;
      if (this->n_ < total)
        return false;
      if (sum8(this->buf_, total - 1) != this->buf_[total - 1]) {
        this->bad_checksum++;
        this->drop_first_(now_ms);
        continue;
      }
      this->frame_len_ = total;
      this->ready_ = true;
      return true;
    }
    return false;
  }

  uint8_t buf_[MAX_FRAME];
  size_t n_{0};
  size_t frame_len_{0};
  bool ready_{false};
  uint32_t start_ms_{0};
};

// --- controller reports -------------------------------------------------------------------

/// 0xC0: device id text (colons inserted every 2 characters, as the stock chip does), SKU and the
/// controller's own BLE versions. Strings are restricted to characters that need no JSON escaping.
struct Identity {
  bool valid{false};
  char device_id[32]{};
  char sku[9]{};
  char ble_soft[9]{};
  char ble_hard[9]{};
};

inline bool is_safe_char(uint8_t c) {
  return (c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || c == '.' || c == '-' ||
         c == '_';
}

inline bool copy_text(const uint8_t *src, size_t max, char *dst, size_t dst_size, bool allow_empty) {
  size_t n = 0;
  while (n < max && src[n] != 0) {
    if (!is_safe_char(src[n]) || n + 1 >= dst_size)
      return false;
    dst[n] = static_cast<char>(src[n]);
    n++;
  }
  dst[n] = 0;
  return allow_empty || n != 0;
}

inline bool decode_identity(const uint8_t *p, size_t len, Identity &out) {
  if (len < 44)
    return false;
  Identity id;
  char raw[21]{};
  if (!copy_text(p, 20, raw, sizeof(raw), false))
    return false;
  size_t o = 0;
  for (size_t i = 0; raw[i] != 0; i++) {
    if (i != 0 && i % 2 == 0)
      id.device_id[o++] = ':';
    id.device_id[o++] = raw[i];
  }
  id.device_id[o] = 0;
  if (!copy_text(p + 20, 8, id.sku, sizeof(id.sku), false))
    return false;
  if (!copy_text(p + 28, 8, id.ble_soft, sizeof(id.ble_soft), true))
    return false;
  if (!copy_text(p + 36, 8, id.ble_hard, sizeof(id.ble_hard), true))
    return false;
  id.valid = true;
  out = id;
  return true;
}

/// The light state the Wi-Fi chip caches from 0xC1/0xC2/0xC3 (turn, brightness, RGB, Kelvin).
struct LightState {
  bool valid{false};
  bool on{false};
  uint8_t brightness{0};
  uint8_t r{0}, g{0}, b{0};
  uint16_t kelvin{0};
  uint8_t mode{0};
  uint16_t pact_type{0};
  uint8_t pact_code{0};
};

/// 0xC1: [0]=header length H, [1]=report flag, [2]=turn, [3]=brightness, [4..5]=pactType BE,
/// [6]=pactCode, [7]=mode, [8..10]=RGB, [11..12]=Kelvin BE; the bytes from H on are app frames.
inline bool decode_state(const uint8_t *p, size_t len, LightState &out) {
  if (len < 13)
    return false;
  size_t h = p[0];
  if (h < 13 || h > len)
    return false;
  if ((len - h) % APP_FRAME_LEN != 0)
    return false;
  if (p[3] > 100)
    return false;
  out.valid = true;
  out.on = p[2] != 0;
  out.brightness = p[3];
  out.pact_type = static_cast<uint16_t>((p[4] << 8) | p[5]);
  out.pact_code = p[6];
  out.mode = p[7];
  out.r = p[8];
  out.g = p[9];
  out.b = p[10];
  out.kelvin = static_cast<uint16_t>((p[11] << 8) | p[12]);
  return true;
}

/// The lamp's mode from the `AA 05 <mode>` record a state report may carry after its header.
inline bool decode_lamp_mode(const uint8_t *p, size_t len, uint8_t &mode) {
  if (len < 13 || p[0] < 13)
    return false;
  for (size_t i = p[0]; i + APP_FRAME_LEN <= len; i += APP_FRAME_LEN) {
    if (p[i] == 0xAA && p[i + 1] == 0x05) {
      mode = p[i + 2];
      return true;
    }
  }
  return false;
}

/// 0xC2: [0]=report flag, [1]=brightness. Updates only its own field of a valid snapshot.
inline bool decode_brightness(const uint8_t *p, size_t len, LightState &state) {
  if (len < 2 || p[1] > 100)
    return false;
  if (state.valid)
    state.brightness = p[1];
  return true;
}

/// 0xC3: [0]=report flag, [1..3]=RGB, [4..5]=Kelvin BE.
inline bool decode_color(const uint8_t *p, size_t len, LightState &state) {
  if (len < 6)
    return false;
  if (state.valid) {
    state.r = p[1];
    state.g = p[2];
    state.b = p[3];
    state.kelvin = static_cast<uint16_t>((p[4] << 8) | p[5]);
  }
  return true;
}

/// 0xCF service request. Layouts are cumulative: v1 4 bytes, v2 6, v3 7, v4 8, v5 9 (v4 adds the
/// "subcontract 0x99" flag, v5 the "indexed 0x8C" flag). A profile accepts up to its own version.
struct ServiceConfig {
  uint8_t version{0};
  bool push_link_changes{false};
  bool wake_enable{false};
  uint8_t wake_pin_index{0};
  bool epoch_sync{false};
  bool subcontract_99{false};
  bool indexed_8c{false};
};

inline bool decode_service_config(const uint8_t *p, size_t len, ServiceConfig &out, uint8_t max_version = 3) {
  if (len < 1)
    return false;
  uint8_t version = p[0];
  size_t want = version == 1 ? 4 : version == 2 ? 6 : version == 3 ? 7 : version == 4 ? 8 : version == 5 ? 9 : 0;
  if (want == 0 || version > max_version || len != want)
    return false;
  if (p[1] > 1 || p[2] > 1 || p[3] > 7)
    return false;
  ServiceConfig cfg;
  cfg.version = version;
  cfg.push_link_changes = p[1] != 0;
  cfg.wake_enable = p[2] != 0;
  cfg.wake_pin_index = p[3];
  cfg.epoch_sync = version >= 3 && p[6] != 0;
  cfg.subcontract_99 = version >= 4 && p[7] != 0;
  cfg.indexed_8c = version >= 5 && p[8] != 0;
  out = cfg;
  return true;
}

// --- base64 -------------------------------------------------------------------------------

inline int b64_value(char c) {
  if (c >= 'A' && c <= 'Z')
    return c - 'A';
  if (c >= 'a' && c <= 'z')
    return c - 'a' + 26;
  if (c >= '0' && c <= '9')
    return c - '0' + 52;
  if (c == '+')
    return 62;
  if (c == '/')
    return 63;
  return -1;
}

/// Strict base64 (standard alphabet, padding required). Returns the decoded size, or -1 when the
/// text is malformed or would not fit `cap` bytes.
inline int base64_decode(const std::string &in, uint8_t *out, size_t cap) {
  size_t n = in.size();
  if (n == 0 || n % 4 != 0)
    return -1;
  size_t pad = 0;
  if (in[n - 1] == '=')
    pad = (n >= 2 && in[n - 2] == '=') ? 2 : 1;
  size_t decoded = n / 4 * 3 - pad;
  if (decoded > cap)
    return -1;
  size_t o = 0;
  for (size_t i = 0; i < n; i += 4) {
    int v[4];
    bool last = i + 4 == n;
    for (int k = 0; k < 4; k++) {
      char c = in[i + k];
      if (c == '=') {
        if (!last || k < 4 - static_cast<int>(pad))
          return -1;
        v[k] = 0;
      } else {
        v[k] = b64_value(c);
        if (v[k] < 0)
          return -1;
      }
    }
    uint32_t triple = (static_cast<uint32_t>(v[0]) << 18) | (static_cast<uint32_t>(v[1]) << 12) |
                      (static_cast<uint32_t>(v[2]) << 6) | static_cast<uint32_t>(v[3]);
    if (o < decoded)
      out[o++] = static_cast<uint8_t>(triple >> 16);
    if (o < decoded)
      out[o++] = static_cast<uint8_t>(triple >> 8);
    if (o < decoded)
      out[o++] = static_cast<uint8_t>(triple);
  }
  return static_cast<int>(decoded);
}

inline std::string base64_encode(const uint8_t *data, size_t len) {
  static const char TABLE[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  std::string out;
  out.reserve((len + 2) / 3 * 4);
  for (size_t i = 0; i < len; i += 3) {
    uint32_t v = static_cast<uint32_t>(data[i]) << 16;
    if (i + 1 < len)
      v |= static_cast<uint32_t>(data[i + 1]) << 8;
    if (i + 2 < len)
      v |= data[i + 2];
    out += TABLE[(v >> 18) & 63];
    out += TABLE[(v >> 12) & 63];
    out += i + 1 < len ? TABLE[(v >> 6) & 63] : '=';
    out += i + 2 < len ? TABLE[v & 63] : '=';
  }
  return out;
}

// --- Govee app frames and the razer stream ---------------------------------------------------

/// A 20-byte Govee app frame: 19 bytes plus the XOR of those 19.
inline bool app_frame_xor_ok(const uint8_t *f) {
  uint8_t x = 0;
  for (size_t i = 0; i < APP_FRAME_LEN - 1; i++)
    x ^= f[i];
  return x == f[APP_FRAME_LEN - 1];
}

/// Families Librevee sends through ptReal: 33 = settings, A3 = multipart data, AA = read queries.
/// Anything else (factory, motor, reset and update families) is refused at the LAN boundary.
inline bool app_frame_family_allowed(uint8_t first) { return first == 0x33 || first == 0xA3 || first == 0xAA; }

static constexpr size_t MAX_RAZER_PACKET = 410;  // up to 132 RGB points (5 + 2 + 396 = 403 B)
static constexpr uint8_t RAZER_B0 = 0xB0;        // [gradient, count, RGB x count]
static constexpr uint8_t RAZER_B1 = 0xB1;  // [0 exit / 1 enter]
static constexpr uint8_t RAZER_B3 = 0xB3;  // [0] state query

/// `BB len(u16 BE) op data[len] xor`: total size len + 5, XOR over everything before the last byte.
/// B0 colour data (1..max_points colours), B1 enter/exit stream mode, B3 state query; each op's data
/// layout is checked the way the controller checks it, so nothing malformed reaches the UART.
inline bool razer_packet_ok(const uint8_t *p, size_t n, uint8_t max_points) {
  if (n < 5 || n > MAX_RAZER_PACKET || p[0] != 0xBB)
    return false;
  size_t len = (static_cast<size_t>(p[1]) << 8) | p[2];
  if (n != len + 5)
    return false;
  const uint8_t *data = p + 4;
  switch (p[3]) {
    case RAZER_B0:
      if (len < 2 || data[0] > 1 || data[1] == 0 || data[1] > max_points || len != 2 + 3 * static_cast<size_t>(data[1]))
        return false;
      break;
    case RAZER_B1:
      if (len != 1 || data[0] > 1)
        return false;
      break;
    case RAZER_B3:
      if (len != 1 || data[0] != 0)
        return false;
      break;
    default:
      return false;
  }
  uint8_t x = 0;
  for (size_t i = 0; i + 1 < n; i++)
    x ^= p[i];
  return x == p[n - 1];
}

// --- Govee LAN request parser -------------------------------------------------------------------

enum class LanCmd : uint8_t {
  UNKNOWN,
  SCAN,
  DEV_STATUS,
  STATUS,
  ONLINE,
  TURN,
  BRIGHTNESS,
  COLORWC,
  PT_REAL,
  RAZER,
};

/// Everything the LAN API reads from one datagram. `ok` means the whole document was well-formed
/// JSON of the shape {"msg":{"cmd":...,"data":{...}}}; the field checks belong to the caller.
struct LanRequest {
  bool ok{false};
  LanCmd cmd{LanCmd::UNKNOWN};
  bool has_data{false};
  bool has_value{false};
  bool value_is_int{false};
  int64_t value{0};
  bool has_r{false}, has_g{false}, has_b{false}, has_kelvin{false};
  bool color_is_int{true};
  int64_t r{0}, g{0}, b{0}, kelvin{0};
  bool has_command{false};
  std::vector<std::string> command;
  bool has_pt{false};
  std::string pt;
};

/// Small strict JSON reader for the fixed LAN schema. It validates the entire document (so a
/// truncated or trailing-garbage datagram is refused) and records only the paths the API uses.
class LanParser {
 public:
  static constexpr size_t MAX_DOCUMENT = 1024;
  static constexpr int MAX_DEPTH = 6;

  static bool parse(const char *text, size_t len, LanRequest &out) {
    if (len == 0 || len > MAX_DOCUMENT)
      return false;
    LanParser p(text, len, out);
    p.skip_ws_();
    bool ok = p.value_("");
    p.skip_ws_();
    if (!ok || p.pos_ != len || p.failed_)
      return false;
    if (!p.seen_cmd_ || !out.has_data)
      return false;
    out.ok = true;
    return true;
  }

 protected:
  LanParser(const char *text, size_t len, LanRequest &req) : s_(text), n_(len), req_(req) {}

  const char *s_;
  size_t n_;
  size_t pos_{0};
  LanRequest &req_;
  bool failed_{false};
  bool seen_cmd_{false};
  bool seen_msg_{false};
  int depth_{0};

  void skip_ws_() {
    while (this->pos_ < this->n_ && (this->s_[this->pos_] == ' ' || this->s_[this->pos_] == '\t' ||
                                     this->s_[this->pos_] == '\r' || this->s_[this->pos_] == '\n'))
      this->pos_++;
  }

  bool fail_() {
    this->failed_ = true;
    return false;
  }

  bool string_(std::string &out) {
    if (this->pos_ >= this->n_ || this->s_[this->pos_] != '"')
      return this->fail_();
    this->pos_++;
    out.clear();
    while (this->pos_ < this->n_) {
      unsigned char c = static_cast<unsigned char>(this->s_[this->pos_++]);
      if (c == '"')
        return true;
      if (c < 0x20)
        return this->fail_();
      if (c == '\\') {
        if (this->pos_ >= this->n_)
          return this->fail_();
        char e = this->s_[this->pos_++];
        switch (e) {
          case '"': out += '"'; break;
          case '\\': out += '\\'; break;
          case '/': out += '/'; break;
          case 'n': out += '\n'; break;
          case 't': out += '\t'; break;
          case 'r': out += '\r'; break;
          case 'b': out += '\b'; break;
          case 'f': out += '\f'; break;
          default: return this->fail_();  // \uXXXX never appears in the LAN API
        }
      } else {
        out += static_cast<char>(c);
      }
      if (out.size() > MAX_DOCUMENT)
        return this->fail_();
    }
    return this->fail_();
  }

  // Number token. `is_int` is false for fractions and exponents; the value is only meaningful
  // for integers. Integers are limited to 15 digits so they cannot overflow int64.
  bool number_(int64_t &value, bool &is_int) {
    bool neg = false;
    if (this->pos_ < this->n_ && this->s_[this->pos_] == '-') {
      neg = true;
      this->pos_++;
    }
    size_t digits_start = this->pos_;
    int64_t v = 0;
    while (this->pos_ < this->n_ && this->s_[this->pos_] >= '0' && this->s_[this->pos_] <= '9') {
      if (this->pos_ - digits_start < 15)
        v = v * 10 + (this->s_[this->pos_] - '0');
      this->pos_++;
    }
    size_t digits = this->pos_ - digits_start;
    if (digits == 0 || digits > 15 || (digits > 1 && this->s_[digits_start] == '0'))
      return this->fail_();
    is_int = true;
    if (this->pos_ < this->n_ && (this->s_[this->pos_] == '.' || this->s_[this->pos_] == 'e' ||
                                  this->s_[this->pos_] == 'E')) {
      is_int = false;
      this->pos_++;
      while (this->pos_ < this->n_ &&
             ((this->s_[this->pos_] >= '0' && this->s_[this->pos_] <= '9') || this->s_[this->pos_] == '+' ||
              this->s_[this->pos_] == '-' || this->s_[this->pos_] == 'e' || this->s_[this->pos_] == 'E' ||
              this->s_[this->pos_] == '.'))
        this->pos_++;
    }
    value = neg ? -v : v;
    return true;
  }

  bool literal_(const char *word) {
    size_t l = strlen(word);
    if (this->pos_ + l > this->n_ || memcmp(this->s_ + this->pos_, word, l) != 0)
      return this->fail_();
    this->pos_ += l;
    return true;
  }

  static bool path_is(const std::string &path, const char *want) { return path == want; }

  // A scalar at `path`. Unknown paths are accepted and ignored (extra keys never change behaviour).
  bool scalar_(const std::string &path, int kind, const std::string &str, int64_t num, bool is_int) {
    LanRequest &r = this->req_;
    // kind: 0 string, 1 number, 2 other literal
    if (path_is(path, "msg.cmd")) {
      if (kind != 0 || this->seen_cmd_)
        return this->fail_();
      this->seen_cmd_ = true;
      r.cmd = str == "scan"         ? LanCmd::SCAN
              : str == "devStatus"  ? LanCmd::DEV_STATUS
              : str == "status"     ? LanCmd::STATUS
              : str == "online"     ? LanCmd::ONLINE
              : str == "turn"       ? LanCmd::TURN
              : str == "brightness" ? LanCmd::BRIGHTNESS
              : str == "colorwc"    ? LanCmd::COLORWC
              : str == "ptReal"     ? LanCmd::PT_REAL
              : str == "razer"      ? LanCmd::RAZER
                                    : LanCmd::UNKNOWN;
    } else if (path_is(path, "msg.data.value")) {
      if (r.has_value)
        return this->fail_();
      r.has_value = true;
      r.value_is_int = kind == 1 && is_int;
      r.value = num;
    } else if (path_is(path, "msg.data.color.r") || path_is(path, "msg.data.color.g") ||
               path_is(path, "msg.data.color.b")) {
      char ch = path.back();
      bool &has = ch == 'r' ? r.has_r : ch == 'g' ? r.has_g : r.has_b;
      int64_t &dst = ch == 'r' ? r.r : ch == 'g' ? r.g : r.b;
      if (has)
        return this->fail_();
      has = true;
      if (kind != 1 || !is_int)
        r.color_is_int = false;
      dst = num;
    } else if (path_is(path, "msg.data.colorTemInKelvin")) {
      if (r.has_kelvin)
        return this->fail_();
      r.has_kelvin = true;
      if (kind != 1 || !is_int)
        r.color_is_int = false;
      r.kelvin = num;
    } else if (path_is(path, "msg.data.command[]")) {
      if (kind != 0 || r.command.size() >= MAX_APP_FRAMES)
        return this->fail_();
      r.command.push_back(str);
    } else if (path_is(path, "msg.data.pt")) {
      if (kind != 0 || r.has_pt)
        return this->fail_();
      r.has_pt = true;
      r.pt = str;
    }
    return true;
  }

  bool value_(const std::string &path) {
    this->skip_ws_();
    if (this->pos_ >= this->n_)
      return this->fail_();
    char c = this->s_[this->pos_];
    if (c == '{')
      return this->object_(path);
    if (c == '[')
      return this->array_(path);
    if (c == '"') {
      std::string s;
      if (!this->string_(s))
        return false;
      return this->scalar_(path, 0, s, 0, false);
    }
    if (c == 't')
      return this->literal_("true") && this->scalar_(path, 2, "", 0, false);
    if (c == 'f')
      return this->literal_("false") && this->scalar_(path, 2, "", 0, false);
    if (c == 'n')
      return this->literal_("null") && this->scalar_(path, 2, "", 0, false);
    int64_t v = 0;
    bool is_int = false;
    if (!this->number_(v, is_int))
      return false;
    return this->scalar_(path, 1, "", v, is_int);
  }

  bool object_(const std::string &path) {
    if (++this->depth_ > MAX_DEPTH)
      return this->fail_();
    this->pos_++;  // {
    if (path == "msg.data")
      this->req_.has_data = true;
    this->skip_ws_();
    if (this->pos_ < this->n_ && this->s_[this->pos_] == '}') {
      this->pos_++;
      this->depth_--;
      return true;
    }
    for (;;) {
      this->skip_ws_();
      std::string key;
      if (!this->string_(key))
        return false;
      this->skip_ws_();
      if (this->pos_ >= this->n_ || this->s_[this->pos_] != ':')
        return this->fail_();
      this->pos_++;
      std::string child = path.empty() ? key : path + "." + key;
      if (child == "msg" && this->seen_msg_)
        return this->fail_();
      if (child == "msg")
        this->seen_msg_ = true;
      if (!this->value_(child))
        return false;
      this->skip_ws_();
      if (this->pos_ >= this->n_)
        return this->fail_();
      char c = this->s_[this->pos_++];
      if (c == '}') {
        this->depth_--;
        return true;
      }
      if (c != ',')
        return this->fail_();
    }
  }

  bool array_(const std::string &path) {
    if (++this->depth_ > MAX_DEPTH)
      return this->fail_();
    this->pos_++;  // [
    this->skip_ws_();
    if (this->pos_ < this->n_ && this->s_[this->pos_] == ']') {
      this->pos_++;
      this->depth_--;
      if (path == "msg.data.command")
        this->req_.has_command = true;
      return true;
    }
    if (path == "msg.data.command")
      this->req_.has_command = true;
    for (;;) {
      if (!this->value_(path + "[]"))
        return false;
      this->skip_ws_();
      if (this->pos_ >= this->n_)
        return this->fail_();
      char c = this->s_[this->pos_++];
      if (c == ']') {
        this->depth_--;
        return true;
      }
      if (c != ',')
        return this->fail_();
    }
  }
};

// --- LAN command -> controller frames --------------------------------------------------------------

/// One controller frame ready to send: command byte and payload.
struct Outgoing {
  uint8_t cmd{0};
  std::vector<uint8_t> payload;
};

/// Why a LAN write was refused (for the diagnostics counters and the log).
enum class Reject : uint8_t {
  NONE,
  MALFORMED,
  VALUE,
  COLOR,
  FRAMES,
  RAZER,
  NOT_A_WRITE,
};

/// Validates a parsed LAN write and turns it into controller frames (0x86, 0x87, 0x88, 0x83, 0x30).
/// No range is passed on unchecked: the stock chip forwards whatever integer it was given. The
/// profile sets the Kelvin range and the razer colour limit of the lamp model; `razer_max_override`
/// allows a patched controller (e.g. H6072 with 132 pixels) to accept more B0 points when routing
/// directly to E0.
inline Reject translate_write(const LanRequest &req, std::vector<Outgoing> &out,
                              const Profile &profile = PROFILE_H6072, uint8_t razer_max_override = 0) {
  out.clear();
  switch (req.cmd) {
    case LanCmd::TURN: {
      if (!req.has_value || !req.value_is_int || (req.value != 0 && req.value != 1))
        return Reject::VALUE;
      Outgoing o;
      o.cmd = TX_TURN;
      o.payload.push_back(static_cast<uint8_t>(req.value));
      out.push_back(std::move(o));
      return Reject::NONE;
    }
    case LanCmd::BRIGHTNESS: {
      // Power off is not brightness 0: the app range is 1..100.
      if (!req.has_value || !req.value_is_int || req.value < 1 || req.value > 100)
        return Reject::VALUE;
      Outgoing o;
      o.cmd = TX_BRIGHTNESS;
      o.payload.push_back(static_cast<uint8_t>(req.value));
      out.push_back(std::move(o));
      return Reject::NONE;
    }
    case LanCmd::COLORWC: {
      if (!req.color_is_int || (!req.has_r && !req.has_g && !req.has_b && !req.has_kelvin))
        return Reject::COLOR;
      int64_t k = req.has_kelvin ? req.kelvin : 0;
      bool any_rgb = req.r != 0 || req.g != 0 || req.b != 0;
      if (req.r < 0 || req.r > 255 || req.g < 0 || req.g > 255 || req.b < 0 || req.b > 255)
        return Reject::COLOR;
      // White uses zero RGB, colour uses zero Kelvin; a mix, or all zero (black), is refused.
      if (k != 0 && (k < profile.min_kelvin || k > profile.max_kelvin))
        return Reject::COLOR;
      if ((k != 0 && any_rgb) || (k == 0 && !any_rgb))
        return Reject::COLOR;
      Outgoing o;
      o.cmd = TX_COLOR;
      o.payload = {static_cast<uint8_t>(req.r), static_cast<uint8_t>(req.g), static_cast<uint8_t>(req.b),
                   static_cast<uint8_t>(k >> 8), static_cast<uint8_t>(k)};
      out.push_back(std::move(o));
      return Reject::NONE;
    }
    case LanCmd::PT_REAL: {
      if (!req.has_command || req.command.empty() || req.command.size() > MAX_APP_FRAMES)
        return Reject::FRAMES;
      Outgoing o;
      o.cmd = TX_APP_FRAMES;
      o.payload.resize(req.command.size() * APP_FRAME_LEN);
      for (size_t i = 0; i < req.command.size(); i++) {
        uint8_t *f = o.payload.data() + i * APP_FRAME_LEN;
        // Exactly one 20-byte record per string: no padding, no short frames.
        if (base64_decode(req.command[i], f, APP_FRAME_LEN) != static_cast<int>(APP_FRAME_LEN))
          return Reject::FRAMES;
        if (!app_frame_xor_ok(f) || !app_frame_family_allowed(f[0]))
          return Reject::FRAMES;
      }
      out.push_back(std::move(o));
      return Reject::NONE;
    }
    case LanCmd::RAZER: {
      if (!req.has_pt)
        return Reject::RAZER;
      uint8_t buf[MAX_RAZER_PACKET];
      int n = base64_decode(req.pt, buf, sizeof(buf));
      uint8_t max_pts = razer_max_override != 0 ? razer_max_override : profile.razer_max_points;
      if (n < 0 || !razer_packet_ok(buf, static_cast<size_t>(n), max_pts))
        return Reject::RAZER;
      Outgoing o;
      o.cmd = TX_RAZER;
      o.payload.assign(buf, buf + n);
      out.push_back(std::move(o));
      return Reject::NONE;
    }
    default:
      return Reject::NOT_A_WRITE;
  }
}

// --- LAN replies -----------------------------------------------------------------------------------

inline size_t format_scan_reply(char *buf, size_t cap, const char *ip, const Identity &id, const char *wifi_hard,
                                const char *wifi_soft) {
  int n = snprintf(buf, cap,
                   "{\"msg\":{\"cmd\":\"scan\",\"data\":{\"ip\":\"%s\",\"device\":\"%s\",\"sku\":\"%s\","
                   "\"bleVersionHard\":\"%s\",\"bleVersionSoft\":\"%s\",\"wifiVersionHard\":\"%s\","
                   "\"wifiVersionSoft\":\"%s\"}}}",
                   ip, id.device_id, id.sku, id.ble_hard, id.ble_soft, wifi_hard, wifi_soft);
  return (n < 0 || static_cast<size_t>(n) >= cap) ? 0 : static_cast<size_t>(n);
}

inline size_t format_dev_status_reply(char *buf, size_t cap, const LightState &s) {
  int n = snprintf(buf, cap,
                   "{\"msg\":{\"cmd\":\"devStatus\",\"data\":{\"onOff\":%d,\"brightness\":%u,"
                   "\"color\":{\"r\":%u,\"g\":%u,\"b\":%u},\"colorTemInKelvin\":%u}}}",
                   s.on ? 1 : 0, s.brightness, s.r, s.g, s.b, s.kelvin);
  return (n < 0 || static_cast<size_t>(n) >= cap) ? 0 : static_cast<size_t>(n);
}

inline size_t format_status_reply(char *buf, size_t cap, const LightState &s, const std::string &pt_b64) {
  int n = snprintf(buf, cap,
                   "{\"msg\":{\"cmd\":\"status\",\"data\":{\"onOff\":%d,\"brightness\":%u,\"pt\":\"%s\"}}}",
                   s.on ? 1 : 0, s.brightness, pt_b64.c_str());
  return (n < 0 || static_cast<size_t>(n) >= cap) ? 0 : static_cast<size_t>(n);
}

/// LAN UDP API mode (UDP 4001/4003). `STREAM_ONLY` keeps discovery, status and low-latency
/// Razer streaming open while refusing unauthenticated power/colour/ptReal writes.
/// (Uses `DISABLED` rather than `OFF` because Realtek AmebaZ2's `basic_types.h` defines `#define OFF 0`.)
enum class LanApiMode : uint8_t { DISABLED = 0, STREAM_ONLY = 1, FULL = 2 };

inline size_t format_online_reply(char *buf, size_t cap) {
  int n = snprintf(buf, cap, "{\"msg\":{\"cmd\":\"online\",\"data\":{}}}");
  return (n < 0 || static_cast<size_t>(n) >= cap) ? 0 : static_cast<size_t>(n);
}

/// Zone state from the `AA 42` record in the C1 tail (docs/devices/h60b0-light-controller.md section 3):
/// byte 0 bits 7..4 = master, ripple, side, bottom power; bytes 1-2 ripple Kelvin (BE), byte 3 ripple
/// speed, bytes 4-5 bottom Kelvin (BE), byte 6 bottom brightness. The bottom zone is white only.
struct Zones {
  bool valid{false};
  bool master{false};
  bool ripple{false};
  bool side{false};
  bool bottom{false};
  uint16_t ripple_kelvin{0};
  uint8_t ripple_speed{0};
  uint16_t bottom_kelvin{0};
  uint8_t bottom_brightness{0};
};

/// Ripple motor state reported by a patched H60B0 controller in its `E6` reply:
/// `[mode (0=stock, 1=fwd, 2=rev, 3=oscillate), freq_hz, osc_period_s, cur_dir]`.
struct MotorState {
  bool valid{false};
  uint8_t mode{0};
  uint8_t freq_hz{0};
  uint8_t osc_period_s{0};
  uint8_t dir{0};
};

/// Home Assistant rejects (and logs an error for) any entity state longer than this.
static constexpr size_t MAX_TEXT_STATE = 255;

/// What a too long `state_json` gives up, each step keeping the ones before it. Nothing before
/// `OMIT_NUM_PIXELS` is read by the integration, and the last two are also in `Controller Patch`.
enum StateJsonOmit : unsigned {
  OMIT_ZEROS = 1 << 0,        // zone and motor values the integration assumes anyway
  OMIT_PT = 1 << 1,
  OMIT_MODE = 1 << 2,
  OMIT_COLOUR = 1 << 3,       // zone lamp: its zones are read, not r/g/b/kelvin
  OMIT_DARK_BOTTOM = 1 << 4,  // white settings of an unlit bottom light
  OMIT_MOTOR_DIR = 1 << 5,
  OMIT_NUM_PIXELS = 1 << 6,
  OMIT_PATCH = 1 << 7,
};
static constexpr unsigned STATE_JSON_LEVELS = 8;

/// One rendering of the state snapshot; 0 when it does not fit `cap`.
inline size_t format_state_json_omitting(unsigned omit, char *buf, size_t cap, const LightState &s,
                                         const std::string &pt_b64, bool patched, uint8_t patch_caps,
                                         uint8_t num_pixels, const Zones *zones, const MotorState *motor,
                                         uint8_t power_budget) {
  size_t pos = 0;
  bool ok = true;
  auto put = [&](const char *text) {
    const size_t len = strlen(text);
    if (!ok || pos + len >= cap) {
      ok = false;
      return;
    }
    memcpy(buf + pos, text, len + 1);
    pos += len;
  };
  const char *sep = "{";
  auto number = [&](const char *key, unsigned value) {
    char item[40];
    snprintf(item, sizeof(item), "%s\"%s\":%u", sep, key, value);
    sep = ",";
    put(item);
  };
  // A zone or motor value; with OMIT_ZEROS not sent when it is what an absent key means.
  auto setting = [&](const char *key, unsigned value, unsigned absent) {
    if ((omit & OMIT_ZEROS) == 0 || value != absent)
      number(key, value);
  };
  const bool live_zones = zones != nullptr && zones->valid;

  number("onOff", s.on ? 1 : 0);
  number("brightness", s.brightness);
  if (!live_zones || (omit & OMIT_COLOUR) == 0) {
    number("r", s.r);
    number("g", s.g);
    number("b", s.b);
    number("kelvin", s.kelvin);
  }
  if ((omit & OMIT_MODE) == 0)
    number("mode", s.mode);
  if ((omit & OMIT_PT) == 0) {
    put(",\"pt\":\"");
    put(pt_b64.c_str());
    put("\"");
  }
  if (patched && (omit & OMIT_PATCH) == 0) {
    number("patched", 1);
    number("patch_caps", patch_caps);
    if ((omit & OMIT_NUM_PIXELS) == 0)
      number("num_pixels", num_pixels);
  }
  if (live_zones) {
    put(",\"zones\":");
    sep = "{";
    setting("ripple", zones->ripple ? 1 : 0, 0);
    setting("side", zones->side ? 1 : 0, 0);
    setting("bottom", zones->bottom ? 1 : 0, 0);
    setting("ripple_kelvin", zones->ripple_kelvin, 0);
    setting("ripple_speed", zones->ripple_speed, 0);
    if (zones->bottom || (omit & OMIT_DARK_BOTTOM) == 0) {
      setting("bottom_kelvin", zones->bottom_kelvin, 0);
      setting("bottom_brightness", zones->bottom_brightness, 0);
    }
    put(sep[0] == '{' ? "{}" : "}");
    sep = ",";
  }
  if (motor != nullptr && motor->valid) {
    put(",\"motor\":");
    sep = "{";
    setting("mode", motor->mode, 0);
    setting("freq_hz", motor->freq_hz, 0);
    setting("osc_period_s", motor->osc_period_s, 6);
    if ((omit & OMIT_MOTOR_DIR) == 0)
      setting("dir", motor->dir, 0);
    put(sep[0] == '{' ? "{}" : "}");
    sep = ",";
  }
  // Absent means 100 to the integration.
  if (power_budget >= 100 && power_budget <= 150)
    setting("power_budget", power_budget, 100);
  put("}");
  return ok ? pos : 0;
}

/// Compact structured state snapshot pushed over the ESPHome API whenever the controller reports
/// 0xC1 / 0xC2 / 0xC3 / 0x03 / 0xE6. Matches the devStatus keys plus controller mode and cached pt
/// blob, includes patched-controller metadata once E3 has confirmed a patched controller, includes
/// H60B0 live `AA 42` zone state whenever `zones->valid` is true (omitted on H6072), and includes
/// H60B0 Patch 2 motor state whenever `motor->valid` is true. Never longer than MAX_TEXT_STATE:
/// see StateJsonOmit for what goes first.
inline size_t format_state_json(char *buf, size_t cap, const LightState &s, const std::string &pt_b64,
                                bool patched = false, uint8_t patch_caps = 0, uint8_t num_pixels = 0,
                                const Zones *zones = nullptr, const MotorState *motor = nullptr,
                                uint8_t power_budget = 0) {
  if (cap > MAX_TEXT_STATE + 1)
    cap = MAX_TEXT_STATE + 1;
  for (unsigned level = 0; level <= STATE_JSON_LEVELS; level++) {
    const size_t len = format_state_json_omitting((1u << level) - 1, buf, cap, s, pt_b64, patched, patch_caps,
                                                  num_pixels, zones, motor, power_budget);
    if (len != 0)
      return len;
  }
  return 0;
}

/// Frames one `pt_reply` state holds: 8 x 28 characters plus commas fit MAX_TEXT_STATE.
static constexpr size_t MAX_PT_REPLY_FRAMES = 8;
/// Replies closer together than this are one burst and are published together.
static constexpr uint32_t PT_REPLY_BURST_MS = 250;

/// Encodes N x 20-byte controller app-reply frames (0x63 / 0x64) as comma-separated base64 strings
/// (the first MAX_PT_REPLY_FRAMES). Returns empty if len is not a non-zero multiple of 20.
inline std::string format_pt_reply_b64(const uint8_t *p, size_t len) {
  if (len == 0 || (len % 20) != 0)
    return "";
  size_t count = len / 20;
  if (count > MAX_PT_REPLY_FRAMES)
    count = MAX_PT_REPLY_FRAMES;
  std::string out;
  out.reserve(count * 29);
  for (size_t i = 0; i < count; i++) {
    if (i != 0)
      out.push_back(',');
    out += base64_encode(p + i * 20, 20);
  }
  return out;
}

/// ESPHome's API batches states and sends only the newest, so replies that arrive together (the
/// integration asks up to seven questions 40 ms apart) would be lost but the last. Appends
/// `reply` to the burst, dropping the oldest frames once it no longer fits one state.
inline void append_pt_reply(std::string &burst, const std::string &reply) {
  if (!burst.empty())
    burst.push_back(',');
  burst += reply;
  while (burst.size() > MAX_TEXT_STATE)
    burst.erase(0, burst.find(',') + 1);
}

/// Builds the 20-byte `33 A3 <0|1> ... xor` segment-blending (gradient) command frame verified on
/// both H6072 and H60B0 controllers.
inline void build_gradient_frame(bool on, uint8_t out[20]) {
  memset(out, 0, 20);
  out[0] = 0x33;
  out[1] = 0xA3;
  out[2] = on ? 1 : 0;
  uint8_t x = 0;
  for (size_t i = 0; i < 19; i++)
    x ^= out[i];
  out[19] = x;
}

// --- H60B0 zones ----------------------------------------------------------------------------------

static constexpr uint8_t ZONE_RIPPLE = 1;  // ids in `33 30 zone on`, the same ids the integration uses
static constexpr uint8_t ZONE_SIDE = 2;
static constexpr uint8_t ZONE_BOTTOM = 3;

/// Finds the `AA 42` record in the 20-byte records after the C1 header. Records must be XOR-checked;
/// anything else in the tail is skipped, so a profile without zones simply gets `valid == false`.
inline bool decode_zones(const uint8_t *p, size_t len, Zones &out) {
  if (len < 13)
    return false;
  size_t h = p[0];
  if (h < 13 || h > len)
    return false;
  for (size_t off = h; off + APP_FRAME_LEN <= len; off += APP_FRAME_LEN) {
    const uint8_t *r = p + off;
    if (r[0] != 0xAA || r[1] != 0x42 || !app_frame_xor_ok(r))
      continue;
    Zones z;
    z.valid = true;
    z.master = (r[2] & 0x80) != 0;
    z.ripple = (r[2] & 0x40) != 0;
    z.side = (r[2] & 0x20) != 0;
    z.bottom = (r[2] & 0x10) != 0;
    z.ripple_kelvin = static_cast<uint16_t>((r[3] << 8) | r[4]);
    z.ripple_speed = r[5];
    z.bottom_kelvin = static_cast<uint16_t>((r[6] << 8) | r[7]);
    z.bottom_brightness = r[8];
    out = z;
    return true;
  }
  return false;
}

/// The lamp's own "two of three zones" rule for an enable request. Switching ripple or side on while
/// the other two are lit turns bottom off; switching bottom on turns ripple off. Switching a zone off
/// touches only that zone. This is what the lamp is expected to report afterwards, so tests and the
/// mismatch counter can compare it with the real report. Unknown zone ids change nothing.
inline void zones_after_write(Zones &z, uint8_t zone, bool on) {
  bool *self = zone == ZONE_RIPPLE ? &z.ripple : zone == ZONE_SIDE ? &z.side : zone == ZONE_BOTTOM ? &z.bottom : nullptr;
  if (self == nullptr)
    return;
  if (!on) {
    *self = false;
    return;
  }
  bool others = zone == ZONE_RIPPLE ? (z.side && z.bottom) : zone == ZONE_SIDE ? (z.ripple && z.bottom) : (z.ripple && z.side);
  if (others) {
    if (zone == ZONE_BOTTOM)
      z.ripple = false;
    else
      z.bottom = false;
  }
  *self = true;
}

/// The app frame `33 30 zone on`, padded and XOR-checked; false for an unknown zone id.
inline bool build_zone_frame(uint8_t zone, bool on, uint8_t out[APP_FRAME_LEN]) {
  if (zone < ZONE_RIPPLE || zone > ZONE_BOTTOM)
    return false;
  memset(out, 0, APP_FRAME_LEN);
  out[0] = 0x33;
  out[1] = 0x30;
  out[2] = zone;
  out[3] = on ? 1 : 0;
  uint8_t x = 0;
  for (size_t i = 0; i < APP_FRAME_LEN - 1; i++)
    x ^= out[i];
  out[APP_FRAME_LEN - 1] = x;
  return true;
}

// --- boot order --------------------------------------------------------------------------------------

enum class HsAction : uint8_t { NONE, VERSIONS, IDENTITY, STATE, STATE_QUERY };

/// Which controller request goes out when, from boot. Reads only, one action per poll.
///   Lyra (identity_first): A8 at 1 s, 81 from 2 s, 82 only once the identity is known.
///   Uplighter: A8 at 1 s, 82 from 2 s, one B3 razer-state query after the first 82, 81 from 3 s.
/// Retry pacing backs off after a few unanswered requests so a silent controller is not flooded.
class Handshake {
 public:
  void start(const Profile *profile, uint32_t now) {
    *this = Handshake();
    profile_ = profile;
    start_ms_ = now;
  }

  HsAction poll(uint32_t now, bool identity_ok, bool state_ok, uint32_t state_age_ms, uint32_t poll_ms) {
    uint32_t elapsed = now - start_ms_;
    if (!versions_sent_ && elapsed >= 1000) {
      versions_sent_ = true;
      return HsAction::VERSIONS;
    }
    if (profile_->identity_first) {
      if (!identity_ok)
        return identity_due_(now, elapsed, 2000, 2000, 15, 30000) ? HsAction::IDENTITY : HsAction::NONE;
      return state_due_(now, elapsed, 0, state_ok, state_age_ms, poll_ms, 500, 10000) ? HsAction::STATE : HsAction::NONE;
    }
    if (state_due_(now, elapsed, 2000, state_ok, state_age_ms, poll_ms, 1000, 10000))
      return HsAction::STATE;
    if (state_attempts_ > 0 && !query_sent_) {
      query_sent_ = true;
      return HsAction::STATE_QUERY;
    }
    if (!identity_ok && identity_due_(now, elapsed, 3000, 1000, 8, 30000))
      return HsAction::IDENTITY;
    return HsAction::NONE;
  }

  uint16_t identity_attempts() const { return id_attempts_; }
  uint16_t state_attempts() const { return state_attempts_; }

 private:
  bool identity_due_(uint32_t now, uint32_t elapsed, uint32_t first_ms, uint32_t fast_ms, uint16_t fast_tries,
                     uint32_t slow_ms) {
    uint32_t interval = id_attempts_ < fast_tries ? fast_ms : slow_ms;
    if (elapsed < first_ms || (id_attempts_ != 0 && now - last_id_ms_ < interval))
      return false;
    id_attempts_++;
    last_id_ms_ = now;
    return true;
  }
  bool state_due_(uint32_t now, uint32_t elapsed, uint32_t first_ms, bool state_ok, uint32_t state_age_ms,
                  uint32_t poll_ms, uint32_t fast_ms, uint32_t mid_ms) {
    bool due;
    if (!state_ok) {
      uint32_t interval = state_attempts_ < 3 ? fast_ms : state_attempts_ < 8 ? mid_ms : 60000;
      due = elapsed >= first_ms && (state_attempts_ == 0 || now - last_state_ms_ >= interval);
    } else {
      due = poll_ms != 0 && state_age_ms >= poll_ms && now - last_state_ms_ >= poll_ms;
    }
    if (!due)
      return false;
    if (!state_ok)
      state_attempts_++;
    last_state_ms_ = now;
    return true;
  }

  const Profile *profile_{&PROFILE_H6072};
  uint32_t start_ms_{0};
  bool versions_sent_{false};
  bool query_sent_{false};
  uint16_t id_attempts_{0};
  uint16_t state_attempts_{0};
  uint32_t last_id_ms_{0};
  uint32_t last_state_ms_{0};
};

// --- patched controller (E commands) ----------------------------------------------------------------
//
// docs/devices/custom-controller-firmware.md sections 11 and 15. The patched controller adds E0 direct
// frames, E1/E2 microphone reports and an E3 identification query. A stock controller drops unknown
// commands, so nothing in the E range may be sent until E3 has been answered with protocol >= 2.
// Every E builder below takes the PatchGate and refuses when it has not seen that answer.

static constexpr uint8_t TX_E_STREAM = 0xE0;
static constexpr uint8_t RX_E_MIC_REPORT = 0xE1;
static constexpr uint8_t TXRX_E_MIC_CONTROL = 0xE2;
static constexpr uint8_t TXRX_E_PROBE = 0xE3;
static constexpr uint8_t TXRX_E_BAUD = 0xE4;
static constexpr uint8_t RX_E_RF_KEY = 0xE5;
static constexpr uint8_t TXRX_E_MOTOR = 0xE6;
static constexpr uint8_t TXRX_E_POWER_BUDGET = 0xE7;
static constexpr uint8_t PATCH_CAP_STREAM = 0x01;
static constexpr uint8_t PATCH_CAP_MIC = 0x02;
static constexpr uint8_t PATCH_CAP_EFFECT_GATE = 0x04;
static constexpr uint8_t PATCH_CAP_BAUD_SWITCH = 0x08;
static constexpr uint8_t PATCH_CAP_RF_PUSH = 0x10;
static constexpr uint8_t PATCH_CAP_MOTOR_CTRL = 0x20;
static constexpr uint8_t PATCH_CAP_POWER_BUDGET = 0x40;
static constexpr uint8_t PATCH_MIN_PROTOCOL = 2;
static constexpr size_t STREAM_PAYLOAD_LEN = 32;

// H60B0 Patch 2 (patch_id >= 4, 8-LED ring + PC6 ripple RGB + dual-white ripple & bottom, 24 W cap).
// Exact per-zone limits & 512-unit zone weights match tools/controller_patch.py (`Lcmd_e0`):
//   - ring per-pixel sum <= 150 (total max 1200 -> 512 units)
//   - ripple RGB sum <= 204, ripple ww+cw <= 255, hybrid ripple RGB+W <= 512 units
//   - bottom ww+cw <= 255 (-> 512 units)
//   - combined w_ring + w_ripple_rgb + w_ripple_w + w_bottom <= (budget_pct << 10) / 100
//     (default 100% = 1024 units = factory 24 W 2-of-3 limit; opt-in up to 150% = 1536 via E7).
static constexpr uint8_t H60B0_PATCH_V2_ID = 4;
static constexpr uint8_t H60B0_NUM_PIXELS = 8;
static constexpr size_t H60B0_RING_BYTES = H60B0_NUM_PIXELS * 3;  // 24
static constexpr size_t H60B0_STREAM_V2_PAYLOAD_LEN = 35;
static constexpr uint32_t H60B0_RING_PIXEL_CAP = 150u;
static constexpr uint32_t H60B0_RING_TOTAL_MAX = H60B0_NUM_PIXELS * H60B0_RING_PIXEL_CAP;  // 1200
static constexpr uint32_t H60B0_RIPPLE_RGB_CAP = 204u;
static constexpr uint32_t H60B0_WHITE_PAIR_MAX = 255u;
static constexpr uint32_t H60B0_ZONE_UNIT_MAX = 512u;
static constexpr uint32_t H60B0_PSU_CAP_UNITS = 1024u;

static constexpr uint8_t MOTOR_MODE_STOCK = 0;
static constexpr uint8_t MOTOR_MODE_FWD = 1;
static constexpr uint8_t MOTOR_MODE_REV = 2;
static constexpr uint8_t MOTOR_MODE_OSCILLATE = 3;
static constexpr uint8_t MOTOR_MODE_MAX = 3;
static constexpr uint8_t MOTOR_FREQ_MIN = 15;
static constexpr uint8_t MOTOR_FREQ_MAX = 180;
static constexpr uint8_t MOTOR_OSC_MIN_S = 3;
static constexpr uint8_t MOTOR_OSC_MAX_S = 60;
static constexpr uint8_t MOTOR_OSC_DEFAULT_S = 6;
static constexpr size_t MOTOR_TX_LEN = 3;
static constexpr size_t MOTOR_RX_LEN = 4;
static constexpr uint8_t POWER_BUDGET_MIN_PCT = 100;
static constexpr uint8_t POWER_BUDGET_MAX_PCT = 150;
static constexpr size_t POWER_BUDGET_LEN = 1;

// H6072 Patch 2 (132-LED RGB + dual-white PWM) E0 constants (tools/controller_patch_h6072.py).
static constexpr uint8_t H6072_NUM_PIXELS = 132;
static constexpr size_t H6072_RGB_BYTES = H6072_NUM_PIXELS * 3;          // 396
static constexpr size_t H6072_STREAM_PAYLOAD_LEN = 8 + H6072_RGB_BYTES;  // 404
static constexpr uint16_t H6072_RGB_PIXEL_CAP = 490;
static constexpr uint16_t H6072_WHITE_CH_CAP = 2399;
static constexpr uint16_t H6072_WHITE_SUM_CAP = 3118;
static constexpr uint32_t H6072_RGB_TOTAL_MAX = H6072_NUM_PIXELS * H6072_RGB_PIXEL_CAP;  // 64680
static constexpr uint32_t H6072_PSU_CAP_UNITS = 1024;

class PatchGate {
 public:
  enum class State : uint8_t { UNKNOWN, PROBING, STOCK, PATCHED };

  /// Link came up (or the controller changed): forget everything and probe again.
  void restart(uint32_t now) {
    *this = PatchGate();
    state_ = State::PROBING;
    start_ms_ = now;
  }
  /// Link lost: the controller may have reset or been replaced, so nothing is known.
  void reset() { *this = PatchGate(); }

  /// True when an E3 probe should go out now: at 0, 1 and 3 s after `restart`. After the last try
  /// and 2 s of silence the controller is declared stock; a late answer still upgrades it.
  bool probe_due(uint32_t now) {
    if (state_ != State::PROBING)
      return false;
    static constexpr uint32_t AT[PROBE_TRIES] = {0, 1000, 3000};
    uint32_t elapsed = now - start_ms_;
    if (tries_ < PROBE_TRIES) {
      if (elapsed < AT[tries_])
        return false;
      tries_++;
      return true;
    }
    if (elapsed >= AT[PROBE_TRIES - 1] + 2000)
      state_ = State::STOCK;
    return false;
  }

  /// E3 reply: `proto, patch_id, caps, max_lease_ms (u16 LE)` plus optional non-zero `num_pixels`
  /// (byte 5, e.g. 132 on H6072). Only an answer to our own probe counts, and only protocol >= 2
  /// with a non-zero lease limit turns the gate on.
  bool on_probe_reply(const uint8_t *p, size_t len) {
    if (state_ == State::UNKNOWN)
      return false;
    if ((len != 5 && len != 6) || (len == 6 && p[5] == 0)) {
      malformed_++;
      return false;
    }
    uint16_t lease = static_cast<uint16_t>(p[3] | (p[4] << 8));
    if (p[0] < PATCH_MIN_PROTOCOL || lease == 0) {
      malformed_++;
      return false;
    }
    protocol_ = p[0];
    patch_id_ = p[1];
    caps_ = p[2];
    max_lease_ms_ = lease;
    num_pixels_ = (len == 6) ? p[5] : 0;
    state_ = State::PATCHED;
    return true;
  }

  State state() const { return state_; }
  bool patched() const { return state_ == State::PATCHED; }
  bool stream_ok() const { return patched() && (caps_ & PATCH_CAP_STREAM) != 0; }
  bool mic_ok() const { return patched() && (caps_ & PATCH_CAP_MIC) != 0; }
  bool baud_switch_ok() const { return patched() && (caps_ & PATCH_CAP_BAUD_SWITCH) != 0; }
  bool rf_push_ok() const { return patched() && (caps_ & PATCH_CAP_RF_PUSH) != 0; }
  bool motor_ctrl_ok() const { return patched() && (caps_ & PATCH_CAP_MOTOR_CTRL) != 0; }
  bool power_budget_ok() const { return patched() && (caps_ & PATCH_CAP_POWER_BUDGET) != 0; }
  bool h60b0_stream_v2_ok() const {
    return stream_ok() && patch_id_ >= H60B0_PATCH_V2_ID && num_pixels_ != H6072_NUM_PIXELS;
  }
  uint8_t protocol() const { return protocol_; }
  uint8_t patch_id() const { return patch_id_; }
  uint8_t caps() const { return caps_; }
  uint16_t max_lease_ms() const { return max_lease_ms_; }
  uint8_t num_pixels() const { return num_pixels_; }
  uint16_t malformed() const { return malformed_; }

 private:
  static constexpr uint8_t PROBE_TRIES = 3;
  State state_{State::UNKNOWN};
  uint32_t start_ms_{0};
  uint8_t tries_{0};
  uint8_t protocol_{0};
  uint8_t patch_id_{0};
  uint8_t caps_{0};
  uint16_t max_lease_ms_{0};
  uint8_t num_pixels_{0};
  uint16_t malformed_{0};
};

/// One E0 frame's outputs: 8 ring pixels (RGB), two ripple channels, warm and cold white. The ripple
/// channel meaning is unverified on hardware (see docs/devices/custom-controller-firmware.md section 15).
struct StreamFrame {
  uint8_t ring[24]{};
  uint8_t ripple_a{0};
  uint8_t ripple_b{0};
  uint8_t warm{0};
  uint8_t cold{0};
};

inline void limit_pair(uint8_t &a, uint8_t &b) {
  unsigned sum = static_cast<unsigned>(a) + b;
  if (sum > 255) {  // the controller caps each pair at 255 total; keep the ratio
    a = static_cast<uint8_t>(a * 255u / sum);
    b = static_cast<uint8_t>(b * 255u / sum);
  }
}

/// E0 payload: seq (u16 LE), lease_ms (u16 LE), ring 8 x RGB, ripple_a, ripple_b, warm, cold.
/// lease 0 ends the lease. Refuses unless the gate has seen a patched answer with the stream cap.
inline bool build_stream_payload(const PatchGate &gate, const StreamFrame &f, uint16_t seq, uint16_t lease_ms,
                                 std::vector<uint8_t> &out) {
  out.clear();
  if (!gate.stream_ok())
    return false;
  if (lease_ms > gate.max_lease_ms())
    lease_ms = gate.max_lease_ms();
  StreamFrame c = f;
  limit_pair(c.ripple_a, c.ripple_b);
  limit_pair(c.warm, c.cold);
  out.resize(STREAM_PAYLOAD_LEN);
  out[0] = static_cast<uint8_t>(seq);
  out[1] = static_cast<uint8_t>(seq >> 8);
  out[2] = static_cast<uint8_t>(lease_ms);
  out[3] = static_cast<uint8_t>(lease_ms >> 8);
  memcpy(&out[4], c.ring, sizeof(c.ring));
  out[28] = c.ripple_a;
  out[29] = c.ripple_b;
  out[30] = c.warm;
  out[31] = c.cold;
  return true;
}

/// One H60B0 Patch 2 (`patch_id >= 4`) E0 frame: 8 side-ring pixels (PD6, 24 B RGB), PC6 ripple RGB
/// (3 B), PB7/PB6 ripple warm/cold white, and PD1/PD0 bottom warm/cold white.
struct H60B0StreamFrameV2 {
  uint8_t ring[H60B0_RING_BYTES]{};
  uint8_t ripple_r{0};
  uint8_t ripple_g{0};
  uint8_t ripple_b{0};
  uint8_t ripple_ww{0};
  uint8_t ripple_cw{0};
  uint8_t bottom_ww{0};
  uint8_t bottom_cw{0};
};

/// H60B0 Patch 2 (`patch_id >= 4`) 35-byte E0 payload:
///   [0..1]   seq (u16 LE)
///   [2..3]   lease_ms (u16 LE; 0 releases active E0 lease and restores stock)
///   [4..27]  ring_rgb[24] (8 x RGB on PD6)
///   [28..30] ripple_rgb[3] (PC6 RGB)
///   [31]     ripple_ww (PB7/PWM3)
///   [32]     ripple_cw (PB6/PWM2)
///   [33]     bottom_ww (PD1/PWM1)
///   [34]     bottom_cw (PD0/PWM0)
/// Enforces the exact same per-zone limits (`ring` pixel <= 150, `ripple_rgb` <= 204, `ripple_ww+cw`
/// <= 255, hybrid ripple RGB+W <= 512 units, `bottom_ww+cw` <= 255) and equal 512-unit zone PSU
/// budget `<= (budget_pct << 10) / 100` as `tools/controller_patch.py` (`Lcmd_e0`) so Wi-Fi and
/// controller agree 100% with zero double-truncation or zone distortion.
inline bool build_h60b0_stream_v2_payload(const PatchGate &gate, const H60B0StreamFrameV2 &f, uint16_t seq,
                                          uint16_t lease_ms, std::vector<uint8_t> &out,
                                          uint8_t budget_pct = POWER_BUDGET_MIN_PCT) {
  out.clear();
  if (!gate.h60b0_stream_v2_ok())
    return false;
  if (lease_ms > gate.max_lease_ms())
    lease_ms = gate.max_lease_ms();

  out.assign(H60B0_STREAM_V2_PAYLOAD_LEN, 0);
  out[0] = static_cast<uint8_t>(seq);
  out[1] = static_cast<uint8_t>(seq >> 8);
  out[2] = static_cast<uint8_t>(lease_ms);
  out[3] = static_cast<uint8_t>(lease_ms >> 8);
  if (lease_ms == 0)
    return true;

  H60B0StreamFrameV2 c = f;

  // 1. Ring per-pixel cap (<= 150 per pixel, matching stock Board[1] ch[0] limiter)
  uint32_t ring_sum = 0;
  for (size_t i = 0; i < H60B0_RING_BYTES; i += 3) {
    uint32_t r = c.ring[i];
    uint32_t g = c.ring[i + 1];
    uint32_t b = c.ring[i + 2];
    uint32_t s = r + g + b;
    if (s > H60B0_RING_PIXEL_CAP) {
      r = (r * H60B0_RING_PIXEL_CAP) / s;
      g = (g * H60B0_RING_PIXEL_CAP) / s;
      b = (b * H60B0_RING_PIXEL_CAP) / s;
      s = r + g + b;
    }
    c.ring[i] = static_cast<uint8_t>(r);
    c.ring[i + 1] = static_cast<uint8_t>(g);
    c.ring[i + 2] = static_cast<uint8_t>(b);
    ring_sum += s;
  }

  // 2. Ripple RGB cap (<= 204, matching stock Board[1] ch[1] limiter)
  uint32_t rr = c.ripple_r;
  uint32_t rg = c.ripple_g;
  uint32_t rb = c.ripple_b;
  uint32_t rip_rgb_sum = rr + rg + rb;
  if (rip_rgb_sum > H60B0_RIPPLE_RGB_CAP) {
    rr = (rr * H60B0_RIPPLE_RGB_CAP) / rip_rgb_sum;
    rg = (rg * H60B0_RIPPLE_RGB_CAP) / rip_rgb_sum;
    rb = (rb * H60B0_RIPPLE_RGB_CAP) / rip_rgb_sum;
    rip_rgb_sum = rr + rg + rb;
  }
  c.ripple_r = static_cast<uint8_t>(rr);
  c.ripple_g = static_cast<uint8_t>(rg);
  c.ripple_b = static_cast<uint8_t>(rb);

  // 3. Ripple white pair cap (<= 255) & hybrid ripple RGB+W zone ceiling (<= 512 units)
  limit_pair(c.ripple_ww, c.ripple_cw);
  uint32_t w_rip_rgb = (rip_rgb_sum << 9) / H60B0_RIPPLE_RGB_CAP;
  uint32_t w_rip_w = ((static_cast<uint32_t>(c.ripple_ww) + c.ripple_cw) << 9) / H60B0_WHITE_PAIR_MAX;
  uint32_t rip_zone = w_rip_rgb + w_rip_w;
  if (rip_zone > H60B0_ZONE_UNIT_MAX) {
    c.ripple_r = static_cast<uint8_t>((static_cast<uint32_t>(c.ripple_r) << 9) / rip_zone);
    c.ripple_g = static_cast<uint8_t>((static_cast<uint32_t>(c.ripple_g) << 9) / rip_zone);
    c.ripple_b = static_cast<uint8_t>((static_cast<uint32_t>(c.ripple_b) << 9) / rip_zone);
    rip_rgb_sum = static_cast<uint32_t>(c.ripple_r) + c.ripple_g + c.ripple_b;
    c.ripple_ww = static_cast<uint8_t>((static_cast<uint32_t>(c.ripple_ww) << 9) / rip_zone);
    c.ripple_cw = static_cast<uint8_t>((static_cast<uint32_t>(c.ripple_cw) << 9) / rip_zone);
    w_rip_rgb = (rip_rgb_sum << 9) / H60B0_RIPPLE_RGB_CAP;
    w_rip_w = ((static_cast<uint32_t>(c.ripple_ww) + c.ripple_cw) << 9) / H60B0_WHITE_PAIR_MAX;
  }

  // 4. Bottom white pair cap (<= 255)
  limit_pair(c.bottom_ww, c.bottom_cw);

  // 5. Whole-lamp combined PSU budget: equal 512-unit zones <= (budget_pct << 10) / 100
  uint8_t pct = POWER_BUDGET_MIN_PCT;
  if (gate.power_budget_ok()) {
    pct = budget_pct < POWER_BUDGET_MIN_PCT   ? POWER_BUDGET_MIN_PCT
          : budget_pct > POWER_BUDGET_MAX_PCT ? POWER_BUDGET_MAX_PCT
                                              : budget_pct;
  }
  uint32_t psu_cap = (static_cast<uint32_t>(pct) << 10) / 100u;
  uint32_t w_ring = (ring_sum << 9) / H60B0_RING_TOTAL_MAX;
  uint32_t w_bottom = ((static_cast<uint32_t>(c.bottom_ww) + c.bottom_cw) << 9) / H60B0_WHITE_PAIR_MAX;
  uint32_t total_load = w_ring + w_rip_rgb + w_rip_w + w_bottom;

  if (total_load > psu_cap) {
    for (size_t i = 0; i < H60B0_RING_BYTES; i++)
      c.ring[i] = static_cast<uint8_t>((static_cast<uint32_t>(c.ring[i]) * psu_cap) / total_load);
    c.ripple_r = static_cast<uint8_t>((static_cast<uint32_t>(c.ripple_r) * psu_cap) / total_load);
    c.ripple_g = static_cast<uint8_t>((static_cast<uint32_t>(c.ripple_g) * psu_cap) / total_load);
    c.ripple_b = static_cast<uint8_t>((static_cast<uint32_t>(c.ripple_b) * psu_cap) / total_load);
    c.ripple_ww = static_cast<uint8_t>((static_cast<uint32_t>(c.ripple_ww) * psu_cap) / total_load);
    c.ripple_cw = static_cast<uint8_t>((static_cast<uint32_t>(c.ripple_cw) * psu_cap) / total_load);
    c.bottom_ww = static_cast<uint8_t>((static_cast<uint32_t>(c.bottom_ww) * psu_cap) / total_load);
    c.bottom_cw = static_cast<uint8_t>((static_cast<uint32_t>(c.bottom_cw) * psu_cap) / total_load);
  }

  memcpy(&out[4], c.ring, sizeof(c.ring));
  out[28] = c.ripple_r;
  out[29] = c.ripple_g;
  out[30] = c.ripple_b;
  out[31] = c.ripple_ww;
  out[32] = c.ripple_cw;
  out[33] = c.bottom_ww;
  out[34] = c.bottom_cw;
  return true;
}

/// Paces E0 frames: at most 50 per second, newest frame wins, each frame carries a short lease so the
/// controller returns to its own effect by itself when the stream stalls, and `stop` ends it at once.
/// Emits legacy 32-byte payloads when `gate.patch_id() < 4` and 35-byte V2 payloads when `>= 4`.
class StreamPlanner {
 public:
  static constexpr uint32_t MIN_INTERVAL_MS = 20;  // 50 frames per second
  static constexpr uint16_t DEFAULT_LEASE_MS = 300;
  enum class Submit : uint8_t { ACCEPTED, NOT_PATCHED, NOT_READY };

  void set_lease(uint16_t ms) { lease_ms_ = ms; }
  void set_power_budget_pct(uint8_t pct) {
    budget_pct_ = pct < POWER_BUDGET_MIN_PCT   ? POWER_BUDGET_MIN_PCT
                  : pct > POWER_BUDGET_MAX_PCT ? POWER_BUDGET_MAX_PCT
                                               : pct;
  }
  uint8_t power_budget_pct() const { return budget_pct_; }

  /// `ready` = identity known, state valid, link ok and the lamp reported on.
  Submit submit(const PatchGate &gate, bool ready, const StreamFrame &f) {
    if (!gate.stream_ok()) {
      rejected_stock_++;
      return Submit::NOT_PATCHED;
    }
    if (!ready) {
      rejected_not_ready_++;
      return Submit::NOT_READY;
    }
    if (pending_)
      coalesced_++;
    pending_ = true;
    stop_pending_ = false;
    lease_override_ = 0;
    if (gate.h60b0_stream_v2_ok()) {
      H60B0StreamFrameV2 v2;
      memcpy(v2.ring, f.ring, sizeof(v2.ring));
      v2.ripple_ww = f.ripple_a;
      v2.ripple_cw = f.ripple_b;
      v2.bottom_ww = f.warm;
      v2.bottom_cw = f.cold;
      frame_v2_ = v2;
      v2_pending_ = true;
    } else {
      frame_ = f;
      v2_pending_ = false;
    }
    return Submit::ACCEPTED;
  }

  /// Submits a 35-byte H60B0 Patch 2 frame (ring + PC6 ripple RGB + ripple/bottom white).
  Submit submit_v2(const PatchGate &gate, bool ready, const H60B0StreamFrameV2 &f, uint16_t lease_override = 0) {
    if (!gate.h60b0_stream_v2_ok()) {
      rejected_stock_++;
      return Submit::NOT_PATCHED;
    }
    if (!ready) {
      rejected_not_ready_++;
      return Submit::NOT_READY;
    }
    if (pending_)
      coalesced_++;
    pending_ = true;
    stop_pending_ = false;
    v2_pending_ = true;
    frame_v2_ = f;
    lease_override_ = lease_override;
    return Submit::ACCEPTED;
  }

  /// Ends the stream: drops any waiting frame and, if a lease may be open, sends one lease-0 frame.
  void stop() {
    pending_ = false;
    if (lease_open_)
      stop_pending_ = true;
  }

  /// Called when the controller itself already exited E0 (e.g. physical H60B0 button press).
  void on_controller_released() {
    pending_ = false;
    stop_pending_ = false;
    lease_open_ = false;
  }

  /// Link lost or controller replaced: nothing can be sent, the controller's lease lapses by itself.
  void reset() {
    pending_ = false;
    stop_pending_ = false;
    lease_open_ = false;
    v2_pending_ = false;
    budget_pct_ = POWER_BUDGET_MIN_PCT;
  }

  /// The controller drops the stream by itself once the last frame's lease has run out. Forget the open
  /// lease then, so a producer that vanished (Home Assistant crashed, Wi-Fi lost) does not keep
  /// `active_or_pending()` true and hold the UART at fast baud with keepalives forever.
  void expire(uint32_t now) {
    if (lease_open_ && !pending_ && !stop_pending_ && now - last_send_ms_ >= last_lease_ms_)
      lease_open_ = false;
  }

  /// Fills `out` with the next E0 payload when one is due.
  bool poll(const PatchGate &gate, uint32_t now, std::vector<uint8_t> &out) {
    if (!pending_ && !stop_pending_)
      return false;
    if (!gate.stream_ok()) {
      reset();
      return false;
    }
    if (ever_sent_ && now - last_send_ms_ < MIN_INTERVAL_MS)
      return false;
    bool use_v2 = gate.h60b0_stream_v2_ok();
    if (stop_pending_) {
      bool ok;
      if (use_v2) {
        H60B0StreamFrameV2 zero;
        ok = build_h60b0_stream_v2_payload(gate, zero, seq_++, 0, out);
      } else {
        StreamFrame zero;
        ok = build_stream_payload(gate, zero, seq_++, 0, out);
      }
      if (!ok)
        return false;
      stop_pending_ = false;
      lease_open_ = false;
      stops_++;
    } else {
      uint16_t lease = lease_override_ != 0 ? lease_override_ : lease_ms_;
      bool ok;
      if (use_v2) {
        ok = build_h60b0_stream_v2_payload(gate, frame_v2_, seq_++, lease, out, budget_pct_);
      } else {
        ok = build_stream_payload(gate, frame_, seq_++, lease, out);
      }
      if (!ok)
        return false;
      pending_ = false;
      lease_open_ = true;
      last_lease_ms_ = lease;
      sent_++;
    }
    ever_sent_ = true;
    last_send_ms_ = now;
    return true;
  }

  bool lease_open() const { return lease_open_; }
  bool active_or_pending() const { return pending_ || stop_pending_ || lease_open_; }
  uint32_t sent() const { return sent_; }
  uint32_t stops() const { return stops_; }
  uint32_t coalesced() const { return coalesced_; }
  uint32_t rejected_stock() const { return rejected_stock_; }
  uint32_t rejected_not_ready() const { return rejected_not_ready_; }

 private:
  StreamFrame frame_;
  H60B0StreamFrameV2 frame_v2_;
  bool v2_pending_{false};
  bool pending_{false};
  bool stop_pending_{false};
  bool lease_open_{false};
  bool ever_sent_{false};
  uint16_t lease_ms_{DEFAULT_LEASE_MS};
  uint16_t lease_override_{0};
  uint16_t last_lease_ms_{0};
  uint8_t budget_pct_{POWER_BUDGET_MIN_PCT};
  uint16_t seq_{0};
  uint32_t last_send_ms_{0};
  uint32_t sent_{0}, stops_{0}, coalesced_{0}, rejected_stock_{0}, rejected_not_ready_{0};
};

/// The lamp is off, or the controller itself left the stream: a lease frame still waiting to be sent
/// would light it again. Lease-0 frames stay. Returns the payload bytes removed.
template<typename Queue> inline size_t drop_queued_leases(Queue &queue) {
  size_t freed = 0;
  for (auto it = queue.begin(); it != queue.end();) {
    if (it->cmd == TX_E_STREAM && it->payload.size() > 3 && (it->payload[2] | it->payload[3]) != 0) {
      freed += it->payload.size();
      it = queue.erase(it);
    } else {
      ++it;
    }
  }
  return freed;
}

/// Maps a validated razer B0 packet onto the 8 ring pixels: with 8 or 9 colours the first 8 are used
/// (a 9th has no known target); with fewer, they are spread over the ring, stepped when gradient is
/// 0 and linearly blended when it is 1. Ripple and white channels stay 0.
inline bool razer_to_stream(const uint8_t *pkt, size_t n, const Profile &profile, StreamFrame &out) {
  if (!razer_packet_ok(pkt, n, profile.razer_max_points) || pkt[3] != RAZER_B0)
    return false;
  bool gradient = pkt[4] != 0;
  unsigned count = pkt[5];
  const uint8_t *col = pkt + 6;
  StreamFrame f;
  for (unsigned i = 0; i < 8; i++) {
    for (unsigned c = 0; c < 3; c++) {
      unsigned v;
      if (count >= 8) {
        v = col[i * 3 + c];
      } else if (!gradient || count == 1) {
        v = col[(i * count / 8) * 3 + c];
      } else {
        unsigned pos = i * (count - 1);  // 0 .. 7 * (count - 1), blended over 7 steps
        unsigned lo = pos / 7, frac = pos % 7;
        unsigned hi = lo + 1 < count ? lo + 1 : lo;
        v = (col[lo * 3 + c] * (7 - frac) + col[hi * 3 + c] * frac) / 7;
      }
      f.ring[i * 3 + c] = static_cast<uint8_t>(v);
    }
  }
  out = f;
  return true;
}

/// Maps a validated razer B0 packet (1..9 points) onto an H60B0 Patch 2 frame: points 0..7 fill the
/// 8-pixel side ring (stepped or linearly blended when < 8 points), and point 8 (when present) maps
/// directly onto the PC6 ripple RGB channel. White channels stay 0.
inline bool razer_to_h60b0_stream_v2(const uint8_t *pkt, size_t n, const Profile &profile, H60B0StreamFrameV2 &out) {
  StreamFrame legacy;
  if (!razer_to_stream(pkt, n, profile, legacy))
    return false;
  H60B0StreamFrameV2 f;
  memcpy(f.ring, legacy.ring, sizeof(f.ring));
  unsigned count = pkt[5];
  if (count >= 9) {
    const uint8_t *p8 = pkt + 6 + 8 * 3;
    f.ripple_r = p8[0];
    f.ripple_g = p8[1];
    f.ripple_b = p8[2];
  }
  out = f;
  return true;
}

// --- E6 H60B0 ripple motor control -------------------------------------------------------------------

/// Builds a 3-byte `E6` motor control payload `[mode, freq_hz, osc_period_s]`.
/// Strictly gated on `gate.motor_ctrl_ok()`. `mode` must be 0..3 (0=stock, 1=fwd, 2=rev, 3=oscillate).
/// `freq_hz` is 0 (stop) or clamped to 15..180 Hz; `osc_period_s == 0` maps to default 6 s (matching
/// `tools/controller_patch.py`), otherwise clamped to 3..60 s.
inline bool build_motor_payload(const PatchGate &gate, int32_t mode, int32_t freq_hz, int32_t osc_period_s,
                                std::vector<uint8_t> &out) {
  out.clear();
  if (!gate.motor_ctrl_ok())
    return false;
  if (mode < 0 || mode > MOTOR_MODE_MAX || freq_hz < 0 || freq_hz > 255 || osc_period_s < 0 || osc_period_s > 255)
    return false;
  uint8_t freq = 0;
  if (freq_hz > 0) {
    if (freq_hz < MOTOR_FREQ_MIN)
      freq = MOTOR_FREQ_MIN;
    else if (freq_hz > MOTOR_FREQ_MAX)
      freq = MOTOR_FREQ_MAX;
    else
      freq = static_cast<uint8_t>(freq_hz);
  }
  uint8_t osc = osc_period_s == 0 ? MOTOR_OSC_DEFAULT_S : static_cast<uint8_t>(osc_period_s);
  if (osc < MOTOR_OSC_MIN_S)
    osc = MOTOR_OSC_MIN_S;
  else if (osc > MOTOR_OSC_MAX_S)
    osc = MOTOR_OSC_MAX_S;
  out.resize(MOTOR_TX_LEN);
  out[0] = static_cast<uint8_t>(mode);
  out[1] = freq;
  out[2] = osc;
  return true;
}

/// Decodes a 4-byte `E6` motor state reply `[mode, freq_hz, osc_period_s, cur_dir]`.
/// Strictly gated on `gate.motor_ctrl_ok()`.
inline bool decode_motor_reply(const PatchGate &gate, const uint8_t *p, size_t len, MotorState &out) {
  if (!gate.motor_ctrl_ok() || len != MOTOR_RX_LEN)
    return false;
  if (p[0] > MOTOR_MODE_MAX || p[3] > 2)
    return false;
  out.valid = true;
  out.mode = p[0];
  out.freq_hz = p[1];
  out.osc_period_s = p[2];
  out.dir = p[3];
  return true;
}

// --- E7 opt-in combined 3-zone power budget (100..150%) ----------------------------------------------

/// Builds a 1-byte `E7` power budget payload `[percent]` (clamped to 100..150%).
/// Strictly gated on `gate.power_budget_ok()`. Boot default is always 100%; never auto-raises.
inline bool build_power_budget_payload(const PatchGate &gate, int32_t percent, std::vector<uint8_t> &out) {
  out.clear();
  if (!gate.power_budget_ok() || percent < 0 || percent > 255)
    return false;
  uint8_t pct = percent < POWER_BUDGET_MIN_PCT   ? POWER_BUDGET_MIN_PCT
                : percent > POWER_BUDGET_MAX_PCT ? POWER_BUDGET_MAX_PCT
                                                 : static_cast<uint8_t>(percent);
  out.assign(POWER_BUDGET_LEN, pct);
  return true;
}

/// Decodes a 1-byte `E7` power budget reply `[percent]` (`100..150`).
/// Strictly gated on `gate.power_budget_ok()`.
inline bool decode_power_budget_reply(const PatchGate &gate, const uint8_t *p, size_t len, uint8_t &pct_out) {
  if (!gate.power_budget_ok() || len != POWER_BUDGET_LEN)
    return false;
  if (p[0] < POWER_BUDGET_MIN_PCT || p[0] > POWER_BUDGET_MAX_PCT)
    return false;
  pct_out = p[0];
  return true;
}

/// E1 report from a patched controller, only while the microphone is on: `level, beat, peak`.
struct MicReport {
  uint8_t level{0};
  bool beat{false};
  uint8_t peak{0};
};

/// Microphone switch state. The switch is the user's choice and defaults to off; E2 is sent only when
/// what the controller confirmed differs from what it should be and the gate allows the microphone.
///
/// Reports must be off while a built-in music mode runs: the patch empties the audio buffer the
/// H6072's music code waits on, and an H60B0 that was told "on" during music stays silent after it.
/// Modes started at the lamp itself are not reported, so the state is asked for while the switch is on.
///
/// Reports come about ten times a second, in silence too. Leaving music mode also stops the H60B0's
/// audio analysis: it then stays silent although it says "on", and only off and on again restarts it.
/// So silence while confirmed on re-arms it (E2 0, then E2 1), less often each time.
class MicControl {
 public:
  static constexpr uint32_t RETRY_MS = 2000;
  static constexpr uint8_t MAX_TRIES = 5;
  static constexpr uint32_t SILENT_MS = 2500;
  static constexpr uint32_t REARM_MAX_MS = 60000;
  static constexpr uint32_t STATE_QUERY_MS = 2500;
  static constexpr uint32_t SETTLE_MS = 500;  // from a mode command to asking what it did

  void set_wanted(bool on) {
    wanted_ = on;
    restart_();
  }
  /// Controller reset or link loss: reports are off after a reset, so confirm again if still wanted.
  void reset() {
    confirmed_ = false;
    music_ = false;
    restart_();
  }
  /// Whether a built-in music mode is running, from a state report or the command that starts one.
  void set_music(bool music) {
    if (music != music_) {
      music_ = music;
      restart_();
    }
  }
  /// Something that may change the lamp's mode happened: look again shortly.
  void nudge(uint32_t now) {
    nudged_ = true;
    nudge_ms_ = now;
  }
  /// True when the lamp's state should be asked for now.
  bool state_due(const PatchGate &gate, uint32_t now) {
    if (!wanted_ || !gate.mic_ok())
      return false;
    if (nudged_ ? now - nudge_ms_ < SETTLE_MS : now - queried_ms_ < STATE_QUERY_MS)
      return false;
    nudged_ = false;
    queried_ms_ = now;
    return true;
  }
  bool poll(const PatchGate &gate, uint32_t now, std::vector<uint8_t> &out) {
    if (!gate.mic_ok())
      return false;
    if (wanted_ && !music_ && confirmed_ && now - heard_ms_ >= silent_ms_) {
      rearming_ = true;
      tries_ = 0;
      heard_ms_ = now;
      silent_ms_ = silent_ms_ * 2 < REARM_MAX_MS ? silent_ms_ * 2 : REARM_MAX_MS;
    }
    const bool on = wanted_ && !music_ && !rearming_;
    // A re-arm asks once; its back-off is the retry.
    if (on == confirmed_ || tries_ >= (rearming_ ? 1 : MAX_TRIES))
      return false;
    if (tries_ != 0 && now - last_ms_ < RETRY_MS)
      return false;
    tries_++;
    last_ms_ = now;
    out.assign(1, on ? 1 : 0);
    return true;
  }
  /// E2 reply: `flags (bit 0 = reports on), max_reports_per_s`.
  bool on_reply(const PatchGate &gate, uint32_t now, const uint8_t *p, size_t len) {
    if (!gate.mic_ok() || len != 2)
      return false;
    confirmed_ = (p[0] & 1) != 0;
    max_reports_per_s_ = p[1];
    tries_ = 0;
    if (confirmed_)
      heard_ms_ = now;  // the first report is due from now
    else
      rearming_ = false;
    return true;
  }
  bool decode_report(const PatchGate &gate, uint32_t now, const uint8_t *p, size_t len, MicReport &out) {
    if (!gate.mic_ok() || !(wanted_ || confirmed_) || len != 3 || p[1] > 1)
      return false;
    out.level = p[0];
    out.beat = p[1] != 0;
    out.peak = p[2];
    heard_ms_ = now;
    silent_ms_ = SILENT_MS;
    rearming_ = false;
    return true;
  }
  bool wanted() const { return wanted_; }
  bool confirmed() const { return confirmed_; }
  /// Turning the reports on went unanswered, a full retry interval after the last try.
  bool gave_up(uint32_t now) const {
    return wanted_ && !music_ && !confirmed_ && tries_ >= MAX_TRIES && now - last_ms_ >= RETRY_MS;
  }
  uint8_t max_reports_per_s() const { return max_reports_per_s_; }

 private:
  void restart_() {
    tries_ = 0;
    rearming_ = false;
    silent_ms_ = SILENT_MS;
  }

  bool wanted_{false};
  bool confirmed_{false};
  bool music_{false};
  bool rearming_{false};
  bool nudged_{false};
  uint8_t tries_{0};
  uint8_t max_reports_per_s_{0};
  uint32_t last_ms_{0};
  uint32_t heard_ms_{0};
  uint32_t silent_ms_{SILENT_MS};
  uint32_t queried_ms_{0};
  uint32_t nudge_ms_{0};
};

// --- H6072 Patch 2: 132-LED + dual-white E0 stream, E4 baud switch, E5 RF remote push ----------------

/// One H6072 Patch 2 E0 frame: 132 RGB pixels (396 bytes, R/G/B order) plus warm & cold white PWM
/// (0..2399 each). Hardware caps match tools/controller_patch_h6072.py (`Lcmd_e0`).
struct H6072StreamFrame {
  uint8_t pixels[H6072_RGB_BYTES]{};
  uint16_t ww{0};
  uint16_t cw{0};
};

/// H6072 Patch 2 E0 payload (404 bytes):
///   [0..1]   seq (u16 LE)
///   [2..3]   lease_ms (u16 LE; 0 releases active E0 lease and restores stock)
///   [4..5]   ww (u16 LE, 0..2399 warm white PWM)
///   [6..7]   cw (u16 LE, 0..2399 cold white PWM)
///   [8..403] pixels (132 x RGB = 396 bytes)
/// Strictly gated on `gate.stream_ok() && gate.num_pixels() == 132`. Enforces the exact same
/// per-pixel RGB cap (490), dual-white channel/sum caps (2399 / 3118), and combined PSU cap (1024)
/// as the controller firmware so Wi-Fi and controller always agree on safe power limits.
inline bool build_h6072_stream_payload(const PatchGate &gate, const uint8_t *pixels_rgb, uint16_t ww, uint16_t cw,
                                       uint16_t seq, uint16_t lease_ms, std::vector<uint8_t> &out) {
  out.clear();
  if (!gate.stream_ok() || gate.num_pixels() != H6072_NUM_PIXELS)
    return false;
  if (lease_ms > gate.max_lease_ms())
    lease_ms = gate.max_lease_ms();

  out.assign(H6072_STREAM_PAYLOAD_LEN, 0);
  out[0] = static_cast<uint8_t>(seq);
  out[1] = static_cast<uint8_t>(seq >> 8);
  out[2] = static_cast<uint8_t>(lease_ms);
  out[3] = static_cast<uint8_t>(lease_ms >> 8);
  if (lease_ms == 0)
    return true;
  if (pixels_rgb == nullptr) {
    out.clear();
    return false;
  }

  uint32_t w_warm = ww > H6072_WHITE_CH_CAP ? H6072_WHITE_CH_CAP : ww;
  uint32_t w_cold = cw > H6072_WHITE_CH_CAP ? H6072_WHITE_CH_CAP : cw;
  uint32_t w_sum = w_warm + w_cold;
  if (w_sum > H6072_WHITE_SUM_CAP) {
    w_warm = (w_warm * H6072_WHITE_SUM_CAP) / w_sum;
    w_cold = (w_cold * H6072_WHITE_SUM_CAP) / w_sum;
  }

  uint8_t *dst = &out[8];
  uint32_t rgb_total = 0;
  for (size_t i = 0; i < H6072_RGB_BYTES; i += 3) {
    uint32_t r = pixels_rgb[i];
    uint32_t g = pixels_rgb[i + 1];
    uint32_t b = pixels_rgb[i + 2];
    uint32_t s = r + g + b;
    if (s > H6072_RGB_PIXEL_CAP) {
      r = (r * H6072_RGB_PIXEL_CAP) / s;
      g = (g * H6072_RGB_PIXEL_CAP) / s;
      b = (b * H6072_RGB_PIXEL_CAP) / s;
      s = r + g + b;
    }
    dst[i] = static_cast<uint8_t>(r);
    dst[i + 1] = static_cast<uint8_t>(g);
    dst[i + 2] = static_cast<uint8_t>(b);
    rgb_total += s;
  }

  uint32_t load_rgb = (rgb_total << 10) / H6072_RGB_TOTAL_MAX;
  uint32_t load_w = ((w_warm + w_cold) << 10) / H6072_WHITE_SUM_CAP;
  uint32_t total_load = load_rgb + load_w;
  if (total_load > H6072_PSU_CAP_UNITS) {
    w_warm = (w_warm << 10) / total_load;
    w_cold = (w_cold << 10) / total_load;
    for (size_t i = 0; i < H6072_RGB_BYTES; i++)
      dst[i] = static_cast<uint8_t>((static_cast<uint32_t>(dst[i]) << 10) / total_load);
  }

  out[4] = static_cast<uint8_t>(w_warm);
  out[5] = static_cast<uint8_t>(w_warm >> 8);
  out[6] = static_cast<uint8_t>(w_cold);
  out[7] = static_cast<uint8_t>(w_cold >> 8);
  return true;
}

inline bool build_h6072_stream_payload(const PatchGate &gate, const H6072StreamFrame &f, uint16_t seq,
                                       uint16_t lease_ms, std::vector<uint8_t> &out) {
  return build_h6072_stream_payload(gate, f.pixels, f.ww, f.cw, seq, lease_ms, out);
}

/// Maps a validated razer B0 packet (1..132 points + optional gradient flag) smoothly onto all 132
/// H6072 pixels. White channels stay 0. With 132 points it copies 1:1; with fewer, stepped when
/// gradient == 0 and linearly interpolated across 131 steps when gradient == 1.
inline bool razer_to_h6072_stream(const uint8_t *pkt, size_t n, H6072StreamFrame &out) {
  if (!razer_packet_ok(pkt, n, H6072_NUM_PIXELS) || pkt[3] != RAZER_B0)
    return false;
  bool gradient = pkt[4] != 0;
  unsigned count = pkt[5];
  const uint8_t *col = pkt + 6;
  out.ww = 0;
  out.cw = 0;
  if (count == H6072_NUM_PIXELS) {
    memcpy(out.pixels, col, H6072_RGB_BYTES);
    return true;
  }
  constexpr unsigned LAST = H6072_NUM_PIXELS - 1;  // 131
  for (unsigned i = 0; i < H6072_NUM_PIXELS; i++) {
    for (unsigned c = 0; c < 3; c++) {
      unsigned v;
      if (!gradient || count == 1) {
        v = col[(i * count / H6072_NUM_PIXELS) * 3 + c];
      } else {
        unsigned pos = i * (count - 1);
        unsigned lo = pos / LAST;
        unsigned frac = pos % LAST;
        unsigned hi = lo + 1 < count ? lo + 1 : lo;
        v = (col[lo * 3 + c] * (LAST - frac) + col[hi * 3 + c] * frac + LAST / 2) / LAST;
      }
      out.pixels[i * 3 + c] = static_cast<uint8_t>(v);
    }
  }
  return true;
}

/// Paces H6072 404-byte E0 frames according to the active UART baud rate:
///   - 115200 baud: 412 B wire time = 35.8 ms -> min interval 40 ms (25 fps)
///   - 230400 baud: 412 B wire time = 17.9 ms -> min interval 25 ms (40 fps)
///   - >= 460800 baud: 412 B wire time <= 8.9 ms -> min interval 20 ms (50 fps cap)
/// Newest frame wins while waiting; `stop()` emits one lease-0 frame to restore stock cleanly.
class H6072StreamPlanner {
 public:
  static constexpr uint32_t MIN_INTERVAL_SLOW_MS = 40;
  static constexpr uint32_t MIN_INTERVAL_MED_MS = 25;
  static constexpr uint32_t MIN_INTERVAL_FAST_MS = 20;
  static constexpr uint16_t DEFAULT_LEASE_MS = 300;
  enum class Submit : uint8_t { ACCEPTED, NOT_PATCHED, NOT_READY };

  static constexpr uint32_t min_interval_for_baud(uint32_t baud) {
    return baud >= 460800 ? MIN_INTERVAL_FAST_MS : baud >= 230400 ? MIN_INTERVAL_MED_MS : MIN_INTERVAL_SLOW_MS;
  }

  void set_lease(uint16_t ms) { lease_ms_ = ms; }
  void set_min_interval_ms(uint32_t ms) {
    min_interval_ms_ = ms < MIN_INTERVAL_FAST_MS ? MIN_INTERVAL_FAST_MS : ms;
  }
  uint32_t min_interval_ms() const { return min_interval_ms_; }

  Submit submit(const PatchGate &gate, bool ready, const H6072StreamFrame &f, uint16_t lease_override = 0) {
    if (!gate.stream_ok() || gate.num_pixels() != H6072_NUM_PIXELS) {
      rejected_stock_++;
      return Submit::NOT_PATCHED;
    }
    if (!ready) {
      rejected_not_ready_++;
      return Submit::NOT_READY;
    }
    if (pending_)
      coalesced_++;
    pending_ = true;
    stop_pending_ = false;
    frame_ = f;
    lease_override_ = lease_override;
    return Submit::ACCEPTED;
  }

  void stop() {
    pending_ = false;
    if (lease_open_)
      stop_pending_ = true;
  }

  /// Called when the controller itself already exited E0 (e.g. physical RF remote key press).
  void on_controller_released() {
    pending_ = false;
    stop_pending_ = false;
    lease_open_ = false;
  }

  void reset() {
    pending_ = false;
    stop_pending_ = false;
    lease_open_ = false;
  }

  /// See StreamPlanner::expire().
  void expire(uint32_t now) {
    if (lease_open_ && !pending_ && !stop_pending_ && now - last_send_ms_ >= last_lease_ms_)
      lease_open_ = false;
  }

  bool poll(const PatchGate &gate, uint32_t now, std::vector<uint8_t> &out) {
    if (!pending_ && !stop_pending_)
      return false;
    if (!gate.stream_ok() || gate.num_pixels() != H6072_NUM_PIXELS) {
      reset();
      return false;
    }
    if (ever_sent_ && now - last_send_ms_ < min_interval_ms_)
      return false;
    if (stop_pending_) {
      if (!build_h6072_stream_payload(gate, nullptr, 0, 0, seq_++, 0, out))
        return false;
      stop_pending_ = false;
      lease_open_ = false;
      stops_++;
    } else {
      uint16_t lease = lease_override_ != 0 ? lease_override_ : lease_ms_;
      if (!build_h6072_stream_payload(gate, frame_, seq_++, lease, out))
        return false;
      pending_ = false;
      lease_open_ = true;
      last_lease_ms_ = lease;
      sent_++;
    }
    ever_sent_ = true;
    last_send_ms_ = now;
    return true;
  }

  bool lease_open() const { return lease_open_; }
  bool active_or_pending() const { return pending_ || stop_pending_ || lease_open_; }
  bool idle_for(uint32_t now, uint32_t ms) const {
    return !pending_ && !stop_pending_ && (!ever_sent_ || now - last_send_ms_ >= ms);
  }
  uint32_t sent() const { return sent_; }
  uint32_t stops() const { return stops_; }
  uint32_t coalesced() const { return coalesced_; }
  uint32_t rejected_stock() const { return rejected_stock_; }
  uint32_t rejected_not_ready() const { return rejected_not_ready_; }

 private:
  H6072StreamFrame frame_;
  bool pending_{false};
  bool stop_pending_{false};
  bool lease_open_{false};
  bool ever_sent_{false};
  uint16_t lease_ms_{DEFAULT_LEASE_MS};
  uint16_t lease_override_{0};
  uint16_t last_lease_ms_{0};
  uint16_t seq_{0};
  uint32_t min_interval_ms_{MIN_INTERVAL_SLOW_MS};
  uint32_t last_send_ms_{0};
  uint32_t sent_{0}, stops_{0}, coalesced_{0}, rejected_stock_{0}, rejected_not_ready_{0};
};

// --- E4 high-speed UART0 baud switching --------------------------------------------------------------

/// Maps UART baud rate to the FR801xH ROM baud table index used by Patch 2 `E4`.
/// Returns 0 for unsupported rates.
inline uint8_t baud_to_e4_index(uint32_t baud) {
  switch (baud) {
    case 115200:
      return 8;
    case 230400:
      return 9;
    case 460800:
      return 10;
    case 921600:
      return 11;
    default:
      return 0;
  }
}

inline uint32_t e4_index_to_baud(uint8_t idx) {
  switch (idx) {
    case 8:
      return 115200;
    case 9:
      return 230400;
    case 10:
      return 460800;
    case 11:
      return 921600;
    default:
      return 0;
  }
}

/// On-demand UART0 baud rate coordinator for Patch 2 (`E4`).
/// Stays at 115200 while idle. When `want_fast` is true and `gate.baud_switch_ok()`, negotiates
/// `E4 [target_idx]` on 115200, switches local UART only after receiving the controller's `E4` ACK,
/// sends a lightweight `E3` keepalive every 500 ms while at fast baud (so two round-trips fit
/// inside the 1500 ms RX silence window), drops cleanly back to 115200 via `E4 [8]` after 500 ms
/// of idle, and forces an immediate local revert to 115200 if no controller frame is heard for
/// 1500 ms (safely before the controller's 2000 ms auto-revert) or if an E4 switch stalls unsent.
class BaudManager {
 public:
  static constexpr uint32_t BASE_BAUD = 115200;
  static constexpr uint8_t BASE_IDX = 8;
  static constexpr uint32_t SWITCH_UP_TIMEOUT_MS = 300;
  static constexpr uint32_t SWITCH_DOWN_TIMEOUT_MS = 200;
  static constexpr uint32_t QUEUE_TIMEOUT_MS = 500;
  static constexpr uint32_t IDLE_REVERT_MS = 500;
  static constexpr uint32_t KEEPALIVE_MS = 500;
  static constexpr uint32_t RX_SILENCE_REVERT_MS = 1500;
  static constexpr uint32_t COOLDOWN_MS = 5000;

  enum class State : uint8_t { BASE, SWITCHING_UP, FAST, SWITCHING_DOWN };
  enum class Action : uint8_t { NONE, SEND_E4, SEND_KEEPALIVE, APPLY_BAUD };

  /// Configures the optional target fast baud (0 or 115200 disables fast baud).
  void configure(uint32_t fast_baud) {
    uint8_t idx = baud_to_e4_index(fast_baud);
    if (idx > BASE_IDX) {
      target_baud_ = fast_baud;
      target_idx_ = idx;
    } else {
      target_baud_ = 0;
      target_idx_ = 0;
    }
  }

  bool enabled() const { return target_baud_ > BASE_BAUD; }
  State state() const { return state_; }
  uint32_t current_baud() const { return current_baud_; }
  uint32_t target_baud() const { return target_baud_; }
  bool is_fast() const { return state_ == State::FAST; }
  bool is_switching() const { return state_ == State::SWITCHING_UP || state_ == State::SWITCHING_DOWN; }
  bool e4_tx_sent() const { return e4_sent_; }

  void on_rx(uint32_t now) { last_rx_ms_ = now; }
  void on_e4_tx_sent(uint32_t now) {
    e4_sent_ = true;
    req_ms_ = now;
  }

  /// Called on link loss, identity conflict or shutdown: resets to BASE and tells caller whether
  /// local UART hardware must be reverted to 115200.
  bool force_base(uint32_t now) {
    bool need_apply = current_baud_ != BASE_BAUD;
    state_ = State::BASE;
    current_baud_ = BASE_BAUD;
    e4_sent_ = false;
    cooldown_active_ = true;
    cooldown_start_ms_ = now;
    if (need_apply)
      reverts_++;
    return need_apply;
  }

  /// Periodic step. Returns what the UART adapter should do right now.
  /// `tx_out` is populated with the 1-byte baud index when returning `Action::SEND_E4`.
  Action poll(const PatchGate &gate, uint32_t now, bool want_fast, std::vector<uint8_t> &tx_out) {
    tx_out.clear();
    if (!enabled() || !gate.baud_switch_ok()) {
      if (current_baud_ != BASE_BAUD) {
        force_base(now);
        return Action::APPLY_BAUD;
      }
      state_ = State::BASE;
      e4_sent_ = false;
      return Action::NONE;
    }

    switch (state_) {
      case State::BASE: {
        if (!want_fast)
          return Action::NONE;
        if (cooldown_active_ && now - cooldown_start_ms_ < COOLDOWN_MS)
          return Action::NONE;
        cooldown_active_ = false;
        state_ = State::SWITCHING_UP;
        e4_sent_ = false;
        req_ms_ = now;
        tx_out.assign(1, target_idx_);
        return Action::SEND_E4;
      }
      case State::SWITCHING_UP: {
        uint32_t limit = e4_sent_ ? SWITCH_UP_TIMEOUT_MS : QUEUE_TIMEOUT_MS;
        if (now - req_ms_ >= limit) {
          state_ = State::BASE;
          e4_sent_ = false;
          cooldown_active_ = true;
          cooldown_start_ms_ = now;
          failures_++;
        }
        return Action::NONE;
      }
      case State::FAST: {
        if (want_fast) {
          idle_since_valid_ = false;
        } else if (!idle_since_valid_) {
          idle_since_valid_ = true;
          idle_since_ms_ = now;
        }
        // Fail-safe: revert locally before the controller's 2000 ms auto-revert if controller went silent.
        if (now - last_rx_ms_ >= RX_SILENCE_REVERT_MS) {
          force_base(now);
          return Action::APPLY_BAUD;
        }
        // Clean idle drop back to 115200 once streaming has been idle for IDLE_REVERT_MS.
        if (idle_since_valid_ && now - idle_since_ms_ >= IDLE_REVERT_MS) {
          state_ = State::SWITCHING_DOWN;
          e4_sent_ = false;
          req_ms_ = now;
          tx_out.assign(1, BASE_IDX);
          return Action::SEND_E4;
        }
        // Periodic lightweight E3 ping keeps controller's 2000 ms timer & Wi-Fi's RX liveness fresh.
        if (now - last_keepalive_ms_ >= KEEPALIVE_MS) {
          last_keepalive_ms_ = now;
          return Action::SEND_KEEPALIVE;
        }
        return Action::NONE;
      }
      case State::SWITCHING_DOWN: {
        uint32_t limit = e4_sent_ ? SWITCH_DOWN_TIMEOUT_MS : QUEUE_TIMEOUT_MS;
        if (now - req_ms_ >= limit) {
          state_ = State::BASE;
          current_baud_ = BASE_BAUD;
          e4_sent_ = false;
          cooldown_active_ = true;
          cooldown_start_ms_ = now;
          reverts_++;
          return Action::APPLY_BAUD;
        }
        return Action::NONE;
      }
    }
    return Action::NONE;
  }

  /// Handles an incoming `E4` reply frame. Sets `apply_baud_out` to the new baud rate whenever
  /// local UART hardware must be reconfigured immediately (0 otherwise).
  bool on_reply(const PatchGate &gate, const uint8_t *p, size_t len, uint32_t now, uint32_t &apply_baud_out) {
    apply_baud_out = 0;
    if (!gate.baud_switch_ok() || len != 1)
      return false;
    uint8_t idx = p[0];
    if (state_ == State::SWITCHING_UP) {
      if (idx == target_idx_) {
        state_ = State::FAST;
        current_baud_ = target_baud_;
        e4_sent_ = false;
        idle_since_valid_ = false;
        last_rx_ms_ = now;
        last_keepalive_ms_ = now;
        switches_up_++;
        apply_baud_out = current_baud_;
        return true;
      }
      state_ = State::BASE;
      e4_sent_ = false;
      cooldown_active_ = true;
      cooldown_start_ms_ = now;
      failures_++;
      return true;
    }
    if (state_ == State::SWITCHING_DOWN) {
      state_ = State::BASE;
      current_baud_ = BASE_BAUD;
      e4_sent_ = false;
      if (idx == BASE_IDX)
        switches_down_++;
      else
        failures_++;
      apply_baud_out = BASE_BAUD;
      return true;
    }
    return false;
  }

  uint32_t switches_up() const { return switches_up_; }
  uint32_t switches_down() const { return switches_down_; }
  uint32_t reverts() const { return reverts_; }
  uint32_t failures() const { return failures_; }

 private:
  State state_{State::BASE};
  uint32_t target_baud_{0};
  uint8_t target_idx_{0};
  uint32_t current_baud_{BASE_BAUD};
  bool e4_sent_{false};
  bool idle_since_valid_{false};
  bool cooldown_active_{false};
  uint32_t req_ms_{0};
  uint32_t idle_since_ms_{0};
  uint32_t last_rx_ms_{0};
  uint32_t last_keepalive_ms_{0};
  uint32_t cooldown_start_ms_{0};
  uint32_t switches_up_{0}, switches_down_{0}, reverts_{0}, failures_{0};
};

// --- E5 RF remote key event push ---------------------------------------------------------------------

struct RfKeyEvent {
  uint8_t code{0};
  uint32_t seq{0};
  char name[20]{};
};

inline const char *rf_key_name(uint8_t code) {
  switch (code) {
    case 0x07:
      return "power";
    case 0x01:
      return "brightness_up";
    case 0x19:
      return "brightness_down";
    case 0x0F:
      return "cooler";
    case 0x1A:
      return "warmer";
    case 0x0C:
      return "color_cycle";
    case 0x09:
      return "music_cycle";
    default:
      return nullptr;
  }
}

/// Decodes a controller `E5 [key_code]` RF remote press. Refuses unless `gate.rf_push_ok()` and
/// `len == 1` with a non-zero key code. Increments `seq_counter` on every valid press so repeated
/// presses of the same key always produce a distinct event JSON.
inline bool decode_rf_key(const PatchGate &gate, const uint8_t *p, size_t len, uint32_t &seq_counter,
                          RfKeyEvent &out) {
  if (!gate.rf_push_ok() || len != 1 || p[0] == 0)
    return false;
  out.code = p[0];
  out.seq = ++seq_counter;
  const char *known = rf_key_name(p[0]);
  if (known != nullptr)
    snprintf(out.name, sizeof(out.name), "%s", known);
  else
    snprintf(out.name, sizeof(out.name), "0x%02X", static_cast<unsigned>(p[0]));
  return true;
}

inline size_t format_rf_event_json(char *buf, size_t cap, const RfKeyEvent &ev) {
  int n = snprintf(buf, cap, "{\"key\":\"%s\",\"code\":%u,\"seq\":%lu}", ev.name, static_cast<unsigned>(ev.code),
                   static_cast<unsigned long>(ev.seq));
  return (n < 0 || static_cast<size_t>(n) >= cap) ? 0 : static_cast<size_t>(n);
}

// --- E5 H60B0 physical button events (2-byte [btn_id, event_type]) -----------------------------------

struct ButtonEvent {
  uint8_t btn_id{0};
  uint8_t event_id{0};
  uint32_t seq{0};
  char button[16]{};
  char event[16]{};
};

inline const char *h60b0_button_name(uint8_t btn_id) {
  switch (btn_id) {
    case 1:
      return "power";
    case 2:
      return "mode";
    default:
      return nullptr;
  }
}

inline const char *h60b0_button_event_name(uint8_t event_id) {
  switch (event_id) {
    case 0:
      return "press";
    case 1:
      return "short";
    case 2:
      return "double";
    case 3:
      return "triple";
    case 4:
      return "long";
    case 5:
      return "hold";
    case 6:
      return "release";
    default:
      return nullptr;
  }
}

/// Decodes an H60B0 Patch 2 `E5 [btn_id, event_type]` physical button event (`PB1` = 1 power,
/// `PB5` = 2 mode; `event_type` 0..13). Strictly gated on `gate.rf_push_ok()` and `len == 2`,
/// leaving 1-byte H6072 `decode_rf_key` completely unchanged.
inline bool decode_button_event(const PatchGate &gate, const uint8_t *p, size_t len, uint32_t &seq_counter,
                                ButtonEvent &out) {
  if (!gate.rf_push_ok() || len != 2 || p[0] == 0 || p[1] > 13)
    return false;
  out.btn_id = p[0];
  out.event_id = p[1];
  out.seq = ++seq_counter;
  const char *bname = h60b0_button_name(p[0]);
  if (bname != nullptr)
    snprintf(out.button, sizeof(out.button), "%s", bname);
  else
    snprintf(out.button, sizeof(out.button), "btn_%u", static_cast<unsigned>(p[0]));
  const char *ename = h60b0_button_event_name(p[1]);
  if (ename != nullptr)
    snprintf(out.event, sizeof(out.event), "%s", ename);
  else
    snprintf(out.event, sizeof(out.event), "event_%u", static_cast<unsigned>(p[1]));
  return true;
}

inline size_t format_button_event_json(char *buf, size_t cap, const ButtonEvent &ev) {
  int n = snprintf(buf, cap, "{\"button\":\"%s\",\"event\":\"%s\",\"btn_id\":%u,\"event_id\":%u,\"seq\":%lu}",
                   ev.button, ev.event, static_cast<unsigned>(ev.btn_id), static_cast<unsigned>(ev.event_id),
                   static_cast<unsigned long>(ev.seq));
  return (n < 0 || static_cast<size_t>(n) >= cap) ? 0 : static_cast<size_t>(n);
}

// --- boot guard ------------------------------------------------------------------------------
//
// Counts boots that were never confirmed as healthy, in one sector of flash that belongs to the
// running slot. After max_failed such boots in a row it clears one bit of its OWN slot's image
// header (the type byte at +0xE8, the same byte LibreTiny's lt_ota_image_invalidate() clears), so
// the boot stage no longer sees a valid image there and picks the other slot (the stock firmware).
//
// Rules the code enforces, each covered by tests/test_lamp_core.py:
//   * It only ever writes (a) inside the counter sector, the last 4 KiB sector of the running slot
//     and above the image's end, and (b) the one type byte of the running slot's header. Everything
//     else is refused: the other slot, anything below the first slot or at/above the stock
//     updater's window end (this keeps the H60B0 factory data and the Wi-Fi/user records out of reach).
//   * Every write only clears bits (flash program without erase) and is checked against the old
//     contents first. Erase is used only on the counter sector.
//   * It does nothing (INERT) unless the ROM boot table agrees with the configured slot offsets and
//     marks both slots valid, and both headers carry the same key block. A guard that cannot help
//     never writes.
// Layout of the counter sector: word 0 magic, word 1 fingerprint of the running image (a new
// image starts a fresh count), then one word per boot: FREE (unused), STARTED (boot began),
// CONFIRMED (boot proved healthy; written over the STARTED word). Any other value counts as STARTED.

static constexpr uint32_t GUARD_SECTOR = 0x1000;
static constexpr uint32_t GUARD_WORDS = GUARD_SECTOR / 4;
static constexpr uint32_t GUARD_FIRST_ENTRY = 2;
static constexpr uint32_t GUARD_MAGIC = 0x4456474C;  // bytes "LGVD"
static constexpr uint32_t GUARD_FREE = 0xFFFFFFFFu;
static constexpr uint32_t GUARD_STARTED = 0xFFFFFFFEu;
static constexpr uint32_t GUARD_CONFIRMED = 0xFFFFFFFCu;
static constexpr uint8_t GUARD_MIN_FAILED = 2;
static constexpr uint8_t GUARD_MAX_FAILED = 20;

// AmebaZ2 image header geometry (docs/devices/esphome-lamps.md, "How the boot stage chooses a slot").
static constexpr uint32_t IMG_KEY_OFFSET = 0x20;   // 32-byte key block, identical in stock and ESPHome images
static constexpr uint32_t IMG_KEY_LEN = 32;
static constexpr uint32_t IMG_FIRST_HDR = 0xE0;    // first sub-image header
static constexpr uint32_t IMG_HDR_LEN = 0x60;
static constexpr uint32_t IMG_TYPE_OFFSET = 0xE8;  // 0x02 = valid image; LibreTiny clears it to invalidate
static constexpr uint32_t IMG_SERIAL_OFFSET = 0xF4;
static constexpr uint8_t IMG_TYPE_VALID = 0x02;
static constexpr uint32_t IMG_HASH_LEN = 32;
static constexpr uint32_t IMG_TAIL_MARGIN = 0x100;  // stock tail is 36 bytes; keep a wide margin
static constexpr int IMG_MAX_SUB = 8;

/// Flash access the guard needs. Reads and programs are byte exact; a program may only clear bits.
class FlashIo {
 public:
  virtual ~FlashIo() = default;
  virtual bool read(uint32_t offset, uint8_t *buf, size_t len) = 0;
  virtual bool program(uint32_t offset, const uint8_t *data, size_t len) = 0;
  virtual bool erase_sector(uint32_t offset) = 0;  // one 4 KiB sector, offset sector aligned
};

/// What the boot stage told the application (LibreTiny fw_img_info_tbl_query()). Index 1 or 2.
struct BootInfo {
  uint32_t start[3]{0, 0, 0};
  bool valid[3]{false, false, false};
  uint8_t loaded{0};
};

struct GuardConfig {
  uint8_t max_failed{12};
  uint32_t start[3]{0, 0, 0};   // configured slot offsets (yaml board_flash ota1 / ota2)
  uint32_t slot_len{0};
  uint32_t window_start{0xC000};
  uint32_t window_end{0};
};

enum class GuardState : uint8_t { NOT_RUN, INERT, ARMED, CONFIRMED, ROLLED_BACK, ERROR };
enum class GuardWhy : uint8_t { NONE, BAD_CONFIG, GEOMETRY, OWN_HEADER, NO_FALLBACK, IMAGE_LAYOUT, FLASH };

inline uint32_t le32(const uint8_t *p) {
  return static_cast<uint32_t>(p[0]) | static_cast<uint32_t>(p[1]) << 8 | static_cast<uint32_t>(p[2]) << 16 |
         static_cast<uint32_t>(p[3]) << 24;
}

inline void put_le32(uint8_t *p, uint32_t v) {
  p[0] = static_cast<uint8_t>(v);
  p[1] = static_cast<uint8_t>(v >> 8);
  p[2] = static_cast<uint8_t>(v >> 16);
  p[3] = static_cast<uint8_t>(v >> 24);
}

class BootGuard {
 public:
  BootGuard(FlashIo &io, const GuardConfig &cfg, const BootInfo &info) : io_(io), cfg_(cfg), info_(info) {}

  /// Once per boot, as early as possible. ROLLED_BACK means the caller must reset the chip now.
  GuardState run() {
    this->state_ = GuardState::INERT;
    const GuardConfig &c = this->cfg_;
    if (c.max_failed < GUARD_MIN_FAILED || c.max_failed > GUARD_MAX_FAILED || c.slot_len < 0x10000 ||
        c.slot_len % GUARD_SECTOR != 0 || c.start[1] % GUARD_SECTOR != 0 || c.start[2] % GUARD_SECTOR != 0 ||
        c.window_start % GUARD_SECTOR != 0 || c.window_end <= c.window_start)
      return this->inert_(GuardWhy::BAD_CONFIG);

    // The boot table must agree with the configured offsets, or our map of the flash is wrong.
    uint8_t loaded = this->info_.loaded;
    if ((loaded != 1 && loaded != 2) || this->info_.start[1] != c.start[1] || this->info_.start[2] != c.start[2])
      return this->inert_(GuardWhy::GEOMETRY);
    uint8_t other = static_cast<uint8_t>(3 - loaded);
    this->own_ = c.start[loaded];
    this->other_ = c.start[other];
    uint32_t other_start = this->other_;
    uint64_t own_end = static_cast<uint64_t>(this->own_) + c.slot_len;
    uint64_t other_end = static_cast<uint64_t>(other_start) + c.slot_len;
    bool inside = this->own_ >= c.window_start && own_end <= c.window_end && other_start >= c.window_start &&
                  other_end <= c.window_end;
    bool apart = own_end <= other_start || other_end <= this->own_;
    if (!inside || !apart)
      return this->inert_(GuardWhy::GEOMETRY);
    this->own_len_ = c.slot_len;

    if (!this->info_.valid[loaded])
      return this->inert_(GuardWhy::OWN_HEADER);
    if (!this->info_.valid[other])
      return this->inert_(GuardWhy::NO_FALLBACK);

    // Both headers: type byte 0x02 and the same key block (a stock image next to our own).
    uint8_t own_type = 0, other_type = 0;
    uint8_t own_key[IMG_KEY_LEN], other_key[IMG_KEY_LEN];
    if (!this->io_.read(this->own_ + IMG_TYPE_OFFSET, &own_type, 1) ||
        !this->io_.read(other_start + IMG_TYPE_OFFSET, &other_type, 1) ||
        !this->io_.read(this->own_ + IMG_KEY_OFFSET, own_key, IMG_KEY_LEN) ||
        !this->io_.read(other_start + IMG_KEY_OFFSET, other_key, IMG_KEY_LEN))
      return this->inert_(GuardWhy::FLASH);
    if (own_type != IMG_TYPE_VALID)
      return this->inert_(GuardWhy::OWN_HEADER);
    if (other_type != IMG_TYPE_VALID || memcmp(own_key, other_key, IMG_KEY_LEN) != 0)
      return this->inert_(GuardWhy::NO_FALLBACK);

    // The counter sector is the last sector of our slot and must lie above the image.
    uint32_t image_end = 0;
    if (!this->image_end_(image_end))
      return this->inert_(GuardWhy::IMAGE_LAYOUT);
    uint32_t counter = static_cast<uint32_t>(own_end) - GUARD_SECTOR;
    if (image_end > counter)
      return this->inert_(GuardWhy::IMAGE_LAYOUT);
    this->counter_ = counter;
    this->counter_set_ = true;

    uint8_t head[36];
    if (!this->io_.read(this->own_, head, 32) || !this->io_.read(this->own_ + IMG_SERIAL_OFFSET, head + 32, 4))
      return this->inert_(GuardWhy::FLASH);
    uint32_t fingerprint = 2166136261u;  // FNV-1a over the 32-byte signature and the serial
    for (uint8_t b : head)
      fingerprint = (fingerprint ^ b) * 16777619u;

    uint32_t frontier = 0, streak = 0;
    int scan = this->scan_(fingerprint, frontier, streak);
    if (scan < 0)
      return this->fail_(GuardWhy::FLASH);
    if (scan != SCAN_OK) {
      // Blank, foreign or damaged: start a new count. The sector is ours and above the image.
      streak = 0;
      if (!this->init_sector_(fingerprint, 0, frontier, scan != SCAN_BLANK))
        return this->fail_(GuardWhy::FLASH);
    }
    this->streak_ = streak + 1;
    if (this->streak_ >= c.max_failed)
      return this->roll_back_();

    if (frontier >= GUARD_WORDS) {
      // Full: erase and carry the open streak over so a crash loop is never forgotten.
      if (!this->init_sector_(fingerprint, streak, frontier, true))
        return this->fail_(GuardWhy::FLASH);
    }
    if (!this->put_word_(frontier, GUARD_STARTED))
      return this->fail_(GuardWhy::FLASH);
    this->last_ = frontier;
    this->state_ = GuardState::ARMED;
    return this->state_;
  }

  /// The boot proved healthy: mark it, so the count of unconfirmed boots restarts.
  bool confirm() {
    if (this->state_ != GuardState::ARMED)
      return false;
    if (!this->put_word_(this->last_, GUARD_CONFIRMED)) {
      this->fail_(GuardWhy::FLASH);
      return false;
    }
    this->streak_ = 0;
    this->state_ = GuardState::CONFIRMED;
    return true;
  }

  /// Explicit owner-triggered rollback to the verified fallback slot (clears only this slot's +0xE8 byte).
  /// Refuses unless run() verified the boot table, geometry and fallback, and re-verifies the fallback right
  /// before clearing +0xE8.
  bool rollback_now() {
    if (this->state_ != GuardState::ARMED && this->state_ != GuardState::CONFIRMED)
      return false;
    return this->roll_back_() == GuardState::ROLLED_BACK;
  }

  /// Checks whether it is safe to re-validate `loaded_slot` right after LibreTiny's `lt_ota_switch(false)`
  /// invalidated it during an ESPHome OTA, keeping the previous working firmware as an A/B rollback fallback.
  /// Strictly requires:
  ///   1. A serial-number-selecting bootloader (`is_serial_switch == true`).
  ///   2. Valid non-overlapping slot geometry inside `[window_start, window_end]`.
  ///   3. The newly written `target` slot is valid (`+0xE8 == 0x02`), matches `loaded`'s 32-byte key block,
  ///      has a valid sub-image chain fitting inside `slot_len`, and has `target_serial > loaded_serial`.
  ///   4. `loaded_slot` currently has `+0xE8 == 0x00` (just invalidated by `lt_ota_switch(false)`).
  static bool should_preserve_fallback(FlashIo &io, const GuardConfig &cfg, uint8_t loaded_slot,
                                       bool is_serial_switch) {
    if (!is_serial_switch || (loaded_slot != 1 && loaded_slot != 2))
      return false;
    if (cfg.slot_len < 0x10000 || cfg.slot_len % GUARD_SECTOR != 0 || cfg.start[1] % GUARD_SECTOR != 0 ||
        cfg.start[2] % GUARD_SECTOR != 0 || cfg.window_start % GUARD_SECTOR != 0 || cfg.window_end <= cfg.window_start)
      return false;
    uint8_t target_slot = static_cast<uint8_t>(3 - loaded_slot);
    uint32_t cur_off = cfg.start[loaded_slot];
    uint32_t tgt_off = cfg.start[target_slot];
    uint64_t cur_end = static_cast<uint64_t>(cur_off) + cfg.slot_len;
    uint64_t tgt_end = static_cast<uint64_t>(tgt_off) + cfg.slot_len;
    if (cur_off < cfg.window_start || cur_end > cfg.window_end || tgt_off < cfg.window_start ||
        tgt_end > cfg.window_end)
      return false;
    if (!(cur_end <= tgt_off || tgt_end <= cur_off))
      return false;

    uint8_t cur_type = 0, tgt_type = 0;
    uint8_t cur_key[IMG_KEY_LEN], tgt_key[IMG_KEY_LEN];
    uint8_t cur_sn_b[4], tgt_sn_b[4];
    if (!io.read(cur_off + IMG_TYPE_OFFSET, &cur_type, 1) || !io.read(tgt_off + IMG_TYPE_OFFSET, &tgt_type, 1) ||
        !io.read(cur_off + IMG_KEY_OFFSET, cur_key, IMG_KEY_LEN) ||
        !io.read(tgt_off + IMG_KEY_OFFSET, tgt_key, IMG_KEY_LEN) ||
        !io.read(cur_off + IMG_SERIAL_OFFSET, cur_sn_b, 4) || !io.read(tgt_off + IMG_SERIAL_OFFSET, tgt_sn_b, 4))
      return false;
    if (cur_type != 0x00 || tgt_type != IMG_TYPE_VALID)
      return false;
    if (memcmp(cur_key, tgt_key, IMG_KEY_LEN) != 0)
      return false;
    uint32_t cur_sn = le32(cur_sn_b);
    uint32_t tgt_sn = le32(tgt_sn_b);
    if (tgt_sn <= cur_sn)
      return false;

    // Verify target slot sub-image chain fits cleanly inside slot_len.
    uint32_t hdr = IMG_FIRST_HDR;
    for (int i = 0; i < IMG_MAX_SUB; i++) {
      uint8_t h[8];
      if (static_cast<uint64_t>(hdr) + IMG_HDR_LEN > cfg.slot_len || !io.read(tgt_off + hdr, h, 8))
        return false;
      uint32_t len = le32(h), next = le32(h + 4);
      uint64_t sub_end = static_cast<uint64_t>(hdr) + IMG_HDR_LEN + len + IMG_HASH_LEN;
      if (sub_end > cfg.slot_len)
        return false;
      if (next == 0 || next == 0xFFFFFFFFu)
        return true;
      if (static_cast<uint64_t>(hdr) + next <= hdr || static_cast<uint64_t>(hdr) + next >= 0xFFFFFFFFull)
        return false;
      hdr += next;
    }
    return false;
  }

  GuardState state() const { return this->state_; }
  GuardWhy why() const { return this->why_; }
  uint32_t unconfirmed_boots() const { return this->streak_; }
  uint8_t max_failed() const { return this->cfg_.max_failed; }

  /// One short line for the log and the status text sensor.
  void describe(char *out, size_t cap) const {
    switch (this->state_) {
      case GuardState::NOT_RUN:
        snprintf(out, cap, "not run");
        break;
      case GuardState::ARMED:
        snprintf(out, cap, "armed: unconfirmed boot %u of %u", static_cast<unsigned>(this->streak_),
                 static_cast<unsigned>(this->cfg_.max_failed));
        break;
      case GuardState::CONFIRMED:
        snprintf(out, cap, "armed: boot confirmed");
        break;
      case GuardState::ROLLED_BACK:
        snprintf(out, cap, "rolled back after %u unconfirmed boots", static_cast<unsigned>(this->streak_));
        break;
      case GuardState::ERROR:
        snprintf(out, cap, "error: %s", why_text(this->why_));
        break;
      default:
        snprintf(out, cap, "inactive: %s", why_text(this->why_));
        break;
    }
  }

  static const char *why_text(GuardWhy why) {
    switch (why) {
      case GuardWhy::BAD_CONFIG:
        return "bad configuration";
      case GuardWhy::GEOMETRY:
        return "flash map does not match the boot table";
      case GuardWhy::OWN_HEADER:
        return "running image header is not valid";
      case GuardWhy::NO_FALLBACK:
        return "no valid other image to fall back to";
      case GuardWhy::IMAGE_LAYOUT:
        return "image layout not understood or too large";
      case GuardWhy::FLASH:
        return "flash access failed";
      default:
        return "none";
    }
  }

 private:
  static constexpr int SCAN_OK = 0;
  static constexpr int SCAN_BLANK = 1;
  static constexpr int SCAN_STALE = 2;

  GuardState inert_(GuardWhy why) {
    this->why_ = why;
    this->state_ = GuardState::INERT;
    return this->state_;
  }

  GuardState fail_(GuardWhy why) {
    this->why_ = why;
    this->state_ = GuardState::ERROR;
    return this->state_;
  }

  /// The only two places the guard may write.
  bool allowed_(uint32_t offset, size_t len) const {
    if (!this->counter_set_ || len == 0)
      return false;
    uint64_t end = static_cast<uint64_t>(offset) + len;
    if (offset < this->cfg_.window_start || end > this->cfg_.window_end)
      return false;
    bool in_counter = offset >= this->counter_ && end <= static_cast<uint64_t>(this->counter_) + GUARD_SECTOR;
    bool is_type_byte = offset == this->own_ + IMG_TYPE_OFFSET && len == 1;
    return in_counter || is_type_byte;
  }

  bool program_(uint32_t offset, const uint8_t *data, size_t len) {
    if (!this->allowed_(offset, len))
      return false;
    uint8_t old[GUARD_SECTOR / 16];
    if (len > sizeof(old) || !this->io_.read(offset, old, len))
      return false;
    for (size_t i = 0; i < len; i++) {
      if ((old[i] & data[i]) != data[i])  // would need a 0 -> 1 change: only an erase can do that
        return false;
    }
    if (!this->io_.program(offset, data, len))
      return false;
    uint8_t back[GUARD_SECTOR / 16];
    return this->io_.read(offset, back, len) && memcmp(back, data, len) == 0;
  }

  bool erase_counter_() {
    if (!this->counter_set_ || this->counter_ < this->cfg_.window_start ||
        static_cast<uint64_t>(this->counter_) + GUARD_SECTOR > this->cfg_.window_end)
      return false;
    return this->io_.erase_sector(this->counter_);
  }

  bool put_word_(uint32_t index, uint32_t value) {
    uint8_t b[4];
    put_le32(b, value);
    return this->program_(this->counter_ + index * 4, b, 4);
  }

  /// Write the header plus `open` STARTED entries, erasing first unless the sector is already blank.
  /// `next` = first free entry.
  bool init_sector_(uint32_t fingerprint, uint32_t open, uint32_t &next, bool erase) {
    if (open > GUARD_MAX_FAILED || (erase && !this->erase_counter_()))
      return false;
    uint8_t b[4 * (GUARD_FIRST_ENTRY + GUARD_MAX_FAILED)];
    put_le32(b, GUARD_MAGIC);
    put_le32(b + 4, fingerprint);
    for (uint32_t i = 0; i < open; i++)
      put_le32(b + 4 * (GUARD_FIRST_ENTRY + i), GUARD_STARTED);
    if (!this->program_(this->counter_, b, 4 * (GUARD_FIRST_ENTRY + open)))
      return false;
    next = GUARD_FIRST_ENTRY + open;
    return true;
  }

  /// 0 valid log (frontier and streak set), 1 blank, 2 stale / foreign / damaged, -1 flash error.
  int scan_(uint32_t fingerprint, uint32_t &frontier, uint32_t &streak) {
    uint8_t chunk[256];
    bool all_free = true, magic_ok = false, fp_ok = false, seen_free = false, corrupt = false;
    frontier = GUARD_WORDS;
    streak = 0;
    for (uint32_t base = 0; base < GUARD_WORDS; base += sizeof(chunk) / 4) {
      if (!this->io_.read(this->counter_ + base * 4, chunk, sizeof(chunk)))
        return -1;
      for (uint32_t k = 0; k < sizeof(chunk) / 4; k++) {
        uint32_t idx = base + k;
        uint32_t v = le32(chunk + 4 * k);
        if (v != GUARD_FREE)
          all_free = false;
        if (idx == 0) {
          magic_ok = v == GUARD_MAGIC;
        } else if (idx == 1) {
          fp_ok = v == fingerprint;
        } else if (magic_ok && fp_ok) {
          if (v == GUARD_FREE) {
            if (!seen_free) {
              seen_free = true;
              frontier = idx;
            }
          } else if (seen_free) {
            corrupt = true;  // a used word after a free one: not a log this code wrote
          } else if (v == GUARD_CONFIRMED) {
            streak = 0;
          } else {
            streak++;
          }
        }
      }
    }
    if (all_free)
      return SCAN_BLANK;
    if (!magic_ok || !fp_ok || corrupt)
      return SCAN_STALE;
    return SCAN_OK;
  }

  /// End of the running image as a flash offset: the last sub-image's hash plus the tail, rounded
  /// up. Walks the header chain the way tools/prepare_esphome_ota.py does; anything unexpected refuses.
  bool image_end_(uint32_t &end) {
    uint32_t hdr = IMG_FIRST_HDR;
    for (int i = 0; i < IMG_MAX_SUB; i++) {
      uint8_t h[8];
      if (static_cast<uint64_t>(hdr) + IMG_HDR_LEN > this->own_len_ || !this->io_.read(this->own_ + hdr, h, 8))
        return false;
      uint32_t len = le32(h), next = le32(h + 4);
      uint64_t sub_end = static_cast<uint64_t>(hdr) + IMG_HDR_LEN + len + IMG_HASH_LEN;
      if (sub_end > this->own_len_)
        return false;
      if (next == 0 || next == 0xFFFFFFFFu) {
        uint64_t total = sub_end + IMG_TAIL_MARGIN;
        total = (total + GUARD_SECTOR - 1) / GUARD_SECTOR * GUARD_SECTOR;
        if (total > this->own_len_)
          return false;
        end = this->own_ + static_cast<uint32_t>(total);
        return true;
      }
      if (static_cast<uint64_t>(hdr) + next <= hdr || static_cast<uint64_t>(hdr) + next >= 0xFFFFFFFFull)
        return false;
      hdr += next;
    }
    return false;
  }

  GuardState roll_back_() {
    // Re-verify the fallback slot right before clearing our own header byte.
    uint8_t other_type = 0;
    uint8_t own_key[IMG_KEY_LEN], other_key[IMG_KEY_LEN];
    if (!this->io_.read(this->other_ + IMG_TYPE_OFFSET, &other_type, 1) ||
        !this->io_.read(this->own_ + IMG_KEY_OFFSET, own_key, IMG_KEY_LEN) ||
        !this->io_.read(this->other_ + IMG_KEY_OFFSET, other_key, IMG_KEY_LEN))
      return this->fail_(GuardWhy::FLASH);
    if (other_type != IMG_TYPE_VALID || memcmp(own_key, other_key, IMG_KEY_LEN) != 0)
      return this->fail_(GuardWhy::NO_FALLBACK);
    uint8_t zero = 0x00;
    if (!this->program_(this->own_ + IMG_TYPE_OFFSET, &zero, 1))
      return this->fail_(GuardWhy::FLASH);
    this->state_ = GuardState::ROLLED_BACK;
    return this->state_;
  }

  FlashIo &io_;
  GuardConfig cfg_;
  BootInfo info_;
  GuardState state_{GuardState::NOT_RUN};
  GuardWhy why_{GuardWhy::NONE};
  uint32_t own_{0};
  uint32_t other_{0};
  uint32_t own_len_{0};
  uint32_t counter_{0};
  bool counter_set_{false};
  uint32_t last_{0};
  uint32_t streak_{0};
};

// --- DDP (Distributed Display Protocol, UDP 4048) --------------------------------------------
//
// Standard DDP v1 receiver so WLED, Hyperion, SignalRGB, LedFX and xLights can stream pixel frames
// directly to the lamp Wi-Fi chip at up to 50 fps without going through Home Assistant.
//
// Wire header:
//   [0]    flags1: bits 7..6 = version (0x40 = v1), bit 4 = TIMECODE (14-byte header),
//                  bit 3 = STORAGE, bit 2 = REPLY, bit 1 = QUERY, bit 0 = PUSH
//   [1]    flags2 (sequence in low nibble)
//   [2]    data_type (0x00 unspecified, 0x01 RGB 8-bit, 0x0B RGB 8-bit)
//   [3]    id (1 = default display, 0xFA = JSON status query, 0xFB = JSON config query)
//   [4..7] offset (u32 BE, byte offset into display buffer)
//   [8..9] len (u16 BE, payload bytes following header)
//   [10..13] optional timecode when (flags1 & 0x10) != 0

static constexpr uint16_t DDP_PORT_DEFAULT = 4048;
static constexpr size_t DDP_HEADER_LEN = 10;
static constexpr size_t DDP_HEADER_TIMECODE_LEN = 14;
static constexpr size_t DDP_MAX_DATAGRAM = 1472;
static constexpr uint8_t DDP_VER_MASK = 0xC0;
static constexpr uint8_t DDP_VER1 = 0x40;
static constexpr uint8_t DDP_FLAG_PUSH = 0x01;
static constexpr uint8_t DDP_FLAG_QUERY = 0x02;
static constexpr uint8_t DDP_FLAG_REPLY = 0x04;
static constexpr uint8_t DDP_FLAG_STORAGE = 0x08;
static constexpr uint8_t DDP_FLAG_TIMECODE = 0x10;
static constexpr uint8_t DDP_REPLY_FLAGS1 = DDP_VER1 | DDP_FLAG_REPLY | DDP_FLAG_PUSH;  // 0x45
static constexpr uint8_t DDP_ID_STATUS = 0xFA;
static constexpr uint8_t DDP_ID_CONFIG = 0xFB;
static constexpr size_t DDP_H6072_MAX_BYTES = 400;  // 132 x RGB (396 B) + optional u16le ww, cw (4 B)
static constexpr size_t DDP_H60B0_MAX_BYTES = 31;   // 8 x RGB ring (24 B) + ripple RGB (3 B) + optional 4 white B
static constexpr size_t DDP_MAX_BUF = DDP_H6072_MAX_BYTES;
static constexpr uint16_t DDP_H6072_PIXELS = 132;
static constexpr uint16_t DDP_H60B0_PIXELS = 9;

inline bool ddp_data_type_supported(uint8_t dt) { return dt == 0x00 || dt == 0x01 || dt == 0x0B; }

inline size_t ddp_max_bytes_for_profile(const Profile &profile) {
  return strcmp(profile.sku, PROFILE_H60B0.sku) == 0 ? DDP_H60B0_MAX_BYTES : DDP_H6072_MAX_BYTES;
}

inline uint16_t ddp_pixels_for_profile(const Profile &profile) {
  return strcmp(profile.sku, PROFILE_H60B0.sku) == 0 ? DDP_H60B0_PIXELS : DDP_H6072_PIXELS;
}

/// Stateful DDP v1 packet parser and bounded multi-packet frame assembler.
class DdpReceiver {
 public:
  enum class Result : uint8_t { NONE, BUFFERED, PUSH, QUERY_REPLY, INVALID };

  explicit DdpReceiver(const Profile *profile = &PROFILE_H6072) { this->configure(profile); }

  void configure(const Profile *profile) {
    this->profile_ = profile != nullptr ? profile : &PROFILE_H6072;
    this->max_bytes_ = ddp_max_bytes_for_profile(*this->profile_);
    this->reset();
  }

  void reset() {
    memset(this->buf_, 0, sizeof(this->buf_));
    this->assembled_len_ = 0;
    this->frame_committed_ = false;
  }

  /// Processes one UDP datagram. On `QUERY_REPLY`, populates `reply_out` with a complete DDP reply
  /// packet (header + JSON). On `PUSH`, the assembled frame is readable via `frame_data()`/`frame_len()`.
  Result feed(const uint8_t *pkt, size_t pkt_len, std::vector<uint8_t> &reply_out) {
    reply_out.clear();
    this->rx++;
    if (pkt == nullptr || pkt_len < DDP_HEADER_LEN) {
      this->bad++;
      return Result::INVALID;
    }
    uint8_t flags1 = pkt[0];
    if ((flags1 & DDP_VER_MASK) != DDP_VER1) {
      this->bad++;
      return Result::INVALID;
    }
    size_t hdr_len = (flags1 & DDP_FLAG_TIMECODE) != 0 ? DDP_HEADER_TIMECODE_LEN : DDP_HEADER_LEN;
    if (pkt_len < hdr_len) {
      this->bad++;
      return Result::INVALID;
    }
    uint8_t data_type = pkt[2];
    uint8_t id = pkt[3];
    uint32_t offset = (static_cast<uint32_t>(pkt[4]) << 24) | (static_cast<uint32_t>(pkt[5]) << 16) |
                      (static_cast<uint32_t>(pkt[6]) << 8) | static_cast<uint32_t>(pkt[7]);
    uint16_t payload_len = static_cast<uint16_t>((static_cast<uint16_t>(pkt[8]) << 8) | pkt[9]);
    if (pkt_len < hdr_len + static_cast<size_t>(payload_len)) {
      this->bad++;
      return Result::INVALID;
    }

    // Handle QUERY packets (0xFA status, 0xFB config) before display data type checks.
    if ((flags1 & DDP_FLAG_QUERY) != 0) {
      if (id == DDP_ID_STATUS || id == DDP_ID_CONFIG) {
        if (this->build_query_reply_(id, reply_out)) {
          this->query++;
          return Result::QUERY_REPLY;
        }
      }
      return Result::NONE;
    }

    // Ignore unsolicited DDP replies.
    if ((flags1 & DDP_FLAG_REPLY) != 0)
      return Result::NONE;

    if (!ddp_data_type_supported(data_type)) {
      this->bad++;
      return Result::INVALID;
    }

    // Ignore non-display JSON control IDs (0xF6..0xFE) when QUERY is not set.
    if (id >= 0xF6 && id <= 0xFE)
      return Result::NONE;

    if (this->frame_committed_) {
      memset(this->buf_, 0, this->max_bytes_);
      this->assembled_len_ = 0;
      this->frame_committed_ = false;
    }

    if (payload_len > 0 && offset < this->max_bytes_) {
      size_t off = static_cast<size_t>(offset);
      size_t avail = this->max_bytes_ - off;
      size_t copy_n = payload_len < avail ? static_cast<size_t>(payload_len) : avail;
      memcpy(this->buf_ + off, pkt + hdr_len, copy_n);
      size_t end = off + copy_n;
      if (end > this->assembled_len_)
        this->assembled_len_ = end;
    }

    if ((flags1 & DDP_FLAG_PUSH) != 0) {
      this->frame_committed_ = true;
      this->push++;
      return Result::PUSH;
    }
    return Result::BUFFERED;
  }

  const uint8_t *frame_data() const { return this->buf_; }
  size_t frame_len() const { return this->assembled_len_; }
  size_t max_bytes() const { return this->max_bytes_; }

  uint32_t rx{0};
  uint32_t push{0};
  uint32_t bad{0};
  uint32_t query{0};

 private:
  bool build_query_reply_(uint8_t req_id, std::vector<uint8_t> &out) const {
    char jbuf[192];
    uint16_t px = ddp_pixels_for_profile(*this->profile_);
    int n = 0;
    if (req_id == DDP_ID_STATUS) {
      n = snprintf(jbuf, sizeof(jbuf),
                   "{\"status\":{\"man\":\"Librevee\",\"mod\":\"%s\",\"ver\":\"1.0\",\"pixels\":%u}}",
                   this->profile_->sku, static_cast<unsigned>(px));
    } else if (req_id == DDP_ID_CONFIG) {
      n = snprintf(jbuf, sizeof(jbuf),
                   "{\"config\":{\"man\":\"Librevee\",\"mod\":\"%s\","
                   "\"ports\":[{\"port\":0,\"ts\":0,\"l\":%u,\"ss\":0}]}}",
                   this->profile_->sku, static_cast<unsigned>(px));
    } else {
      return false;
    }
    if (n <= 0 || static_cast<size_t>(n) >= sizeof(jbuf))
      return false;
    size_t jlen = static_cast<size_t>(n);
    out.resize(DDP_HEADER_LEN + jlen);
    out[0] = DDP_REPLY_FLAGS1;  // 0x45: ver1 | reply | push
    out[1] = 0x00;
    out[2] = 0x00;
    out[3] = req_id;
    out[4] = 0x00;
    out[5] = 0x00;
    out[6] = 0x00;
    out[7] = 0x00;
    out[8] = static_cast<uint8_t>(jlen >> 8);
    out[9] = static_cast<uint8_t>(jlen & 0xFF);
    memcpy(out.data() + DDP_HEADER_LEN, jbuf, jlen);
    return true;
  }

  const Profile *profile_{&PROFILE_H6072};
  size_t max_bytes_{DDP_H6072_MAX_BYTES};
  uint8_t buf_[DDP_MAX_BUF]{};
  size_t assembled_len_{0};
  bool frame_committed_{false};
};

/// Converts an assembled DDP buffer into an H6072 Patch 2 132-LED + dual-white stream frame.
/// Maps up to 132 RGB pixels (reversing index `i -> 131 - i` when `reverse == true` so DDP pixel 0
/// is the top of the bar matching HA). Optional bytes 396..399 are decoded as u16le `ww`, `cw`
/// clamped to `0..2399` when `len >= 400`, else `0`.
inline bool ddp_to_h6072_stream(const uint8_t *buf, size_t len, bool reverse, uint16_t lease_ms,
                                H6072StreamFrame &out_frame) {
  (void) lease_ms;
  out_frame = H6072StreamFrame{};
  if (buf == nullptr || len == 0)
    return false;
  size_t rgb_bytes = len < H6072_RGB_BYTES ? len : H6072_RGB_BYTES;
  size_t num_px = rgb_bytes / 3;
  for (size_t i = 0; i < num_px; i++) {
    size_t dst = reverse ? (H6072_NUM_PIXELS - 1 - i) : i;
    out_frame.pixels[dst * 3 + 0] = buf[i * 3 + 0];
    out_frame.pixels[dst * 3 + 1] = buf[i * 3 + 1];
    out_frame.pixels[dst * 3 + 2] = buf[i * 3 + 2];
  }
  if (len >= DDP_H6072_MAX_BYTES) {
    uint16_t ww = static_cast<uint16_t>(buf[396] | (static_cast<uint16_t>(buf[397]) << 8));
    uint16_t cw = static_cast<uint16_t>(buf[398] | (static_cast<uint16_t>(buf[399]) << 8));
    out_frame.ww = ww > H6072_WHITE_CH_CAP ? H6072_WHITE_CH_CAP : ww;
    out_frame.cw = cw > H6072_WHITE_CH_CAP ? H6072_WHITE_CH_CAP : cw;
  }
  return true;
}

/// Converts an assembled DDP buffer into an H60B0 Patch 2 v2 3-zone hybrid stream frame.
/// Bytes `0..23` -> 8-LED side ring RGB, bytes `24..26` -> `ripple_r/g/b`, optional bytes `27..30`
/// -> `ripple_ww, ripple_cw, bottom_ww, bottom_cw` (default 0 when `len <= 27`).
inline bool ddp_to_h60b0_stream_v2(const uint8_t *buf, size_t len, uint16_t lease_ms, H60B0StreamFrameV2 &out_frame) {
  (void) lease_ms;
  out_frame = H60B0StreamFrameV2{};
  if (buf == nullptr || len == 0)
    return false;
  size_t ring_n = len < H60B0_RING_BYTES ? len : H60B0_RING_BYTES;
  memcpy(out_frame.ring, buf, ring_n);
  if (len > 24)
    out_frame.ripple_r = buf[24];
  if (len > 25)
    out_frame.ripple_g = buf[25];
  if (len > 26)
    out_frame.ripple_b = buf[26];
  if (len > 27)
    out_frame.ripple_ww = buf[27];
  if (len > 28)
    out_frame.ripple_cw = buf[28];
  if (len > 29)
    out_frame.bottom_ww = buf[29];
  if (len > 30)
    out_frame.bottom_cw = buf[30];
  return true;
}

/// Stock-controller fallback: downsamples assembled DDP RGB pixels into a valid Razer `B0` packet
/// (`<= 16` points on H6072, `<= 9` points on H60B0). Trailing optional white bytes are ignored.
inline bool ddp_to_razer_b0(const uint8_t *buf, size_t len, const Profile &profile, bool reverse,
                            std::vector<uint8_t> &out_pkt) {
  out_pkt.clear();
  if (buf == nullptr || len < 3)
    return false;
  size_t max_rgb_px = ddp_pixels_for_profile(profile);
  size_t src_px = len / 3;
  if (src_px > max_rgb_px)
    src_px = max_rgb_px;
  if (src_px == 0)
    return false;

  size_t max_pts = profile.razer_max_points;
  size_t out_pts = src_px <= max_pts ? src_px : max_pts;
  uint8_t gradient = src_px > max_pts ? 1 : 0;
  size_t data_len = 2 + 3 * out_pts;
  size_t total_len = 5 + data_len;

  out_pkt.resize(total_len);
  out_pkt[0] = 0xBB;
  out_pkt[1] = static_cast<uint8_t>(data_len >> 8);
  out_pkt[2] = static_cast<uint8_t>(data_len & 0xFF);
  out_pkt[3] = RAZER_B0;
  out_pkt[4] = gradient;
  out_pkt[5] = static_cast<uint8_t>(out_pts);

  if (src_px <= max_pts) {
    for (size_t k = 0; k < out_pts; k++) {
      size_t idx = reverse ? (src_px - 1 - k) : k;
      out_pkt[6 + k * 3 + 0] = buf[idx * 3 + 0];
      out_pkt[6 + k * 3 + 1] = buf[idx * 3 + 1];
      out_pkt[6 + k * 3 + 2] = buf[idx * 3 + 2];
    }
  } else {
    for (size_t k = 0; k < out_pts; k++) {
      size_t start = (k * src_px) / out_pts;
      size_t end = ((k + 1) * src_px) / out_pts;
      size_t cnt = end - start;
      uint32_t sr = 0, sg = 0, sb = 0;
      for (size_t i = start; i < end; i++) {
        size_t idx = reverse ? (src_px - 1 - i) : i;
        sr += buf[idx * 3 + 0];
        sg += buf[idx * 3 + 1];
        sb += buf[idx * 3 + 2];
      }
      out_pkt[6 + k * 3 + 0] = static_cast<uint8_t>((sr + cnt / 2) / cnt);
      out_pkt[6 + k * 3 + 1] = static_cast<uint8_t>((sg + cnt / 2) / cnt);
      out_pkt[6 + k * 3 + 2] = static_cast<uint8_t>((sb + cnt / 2) / cnt);
    }
  }

  uint8_t x = 0;
  for (size_t i = 0; i + 1 < total_len; i++)
    x ^= out_pkt[i];
  out_pkt[total_len - 1] = x;
  return true;
}

}  // namespace core
}  // namespace librevee_lamp
}  // namespace esphome
