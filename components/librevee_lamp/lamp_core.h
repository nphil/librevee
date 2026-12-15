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

/// 0xCF service request. Known layouts are 4, 6 and 7 bytes for versions 1, 2 and 3.
struct ServiceConfig {
  uint8_t version{0};
  bool push_link_changes{false};
  bool wake_enable{false};
  uint8_t wake_pin_index{0};
  bool epoch_sync{false};
};

inline bool decode_service_config(const uint8_t *p, size_t len, ServiceConfig &out) {
  if (len < 1)
    return false;
  uint8_t version = p[0];
  size_t want = version == 1 ? 4 : version == 2 ? 6 : version == 3 ? 7 : 0;
  if (want == 0 || len != want)
    return false;
  if (p[1] > 1 || p[2] > 1 || p[3] > 7)
    return false;
  out.version = version;
  out.push_link_changes = p[1] != 0;
  out.wake_enable = p[2] != 0;
  out.wake_pin_index = p[3];
  out.epoch_sync = version >= 3 && p[6] != 0;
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

static constexpr size_t MAX_RAZER_PACKET = 255;

/// `BB len(u16 BE) op data[len] xor`: total size len + 5, XOR over everything before the last byte.
/// Ops: B0 gradient data, B1 enter/exit stream mode, B3 state query.
inline bool razer_packet_ok(const uint8_t *p, size_t n) {
  if (n < 5 || n > MAX_RAZER_PACKET || p[0] != 0xBB)
    return false;
  size_t len = (static_cast<size_t>(p[1]) << 8) | p[2];
  if (n != len + 5)
    return false;
  if (p[3] != 0xB0 && p[3] != 0xB1 && p[3] != 0xB3)
    return false;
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
/// No range is passed on unchecked: the stock chip forwards whatever integer it was given.
inline Reject translate_write(const LanRequest &req, std::vector<Outgoing> &out) {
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
      if (k != 0 && (k < 2000 || k > 9000))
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
      if (n < 0 || !razer_packet_ok(buf, static_cast<size_t>(n)))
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

inline size_t format_online_reply(char *buf, size_t cap) {
  int n = snprintf(buf, cap, "{\"msg\":{\"cmd\":\"online\",\"data\":{}}}");
  return (n < 0 || static_cast<size_t>(n) >= cap) ? 0 : static_cast<size_t>(n);
}

}  // namespace core
}  // namespace librevee_lamp
}  // namespace esphome
