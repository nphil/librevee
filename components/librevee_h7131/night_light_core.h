#pragma once

// Portable night light custom effect engine, heater-status glow renderer, and
// 1-pixel RGB DDP v1 receiver for the Govee H7131.
// Pure C++17 with zero ESPHome or LibreTiny dependencies so host unit tests
// can exercise the exact production code.

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

namespace esphome {
namespace librevee_h7131 {

// ---------------------------------------------------------------------------
// Shared math helpers
// ---------------------------------------------------------------------------

namespace detail {

static constexpr float NL_PI = 3.14159265358979323846f;
static constexpr float NL_TWO_PI = 2.0f * NL_PI;

inline float nl_clamp01(float v) { return v < 0.0f ? 0.0f : (v > 1.0f ? 1.0f : v); }

inline float nl_cosine_ease(float u) { return 0.5f - 0.5f * std::cos(NL_PI * nl_clamp01(u)); }

inline float nl_lerp(float a, float b, float t) { return a + (b - a) * t; }

inline float nl_exp_map(float slow_val, float fast_val, float s01) {
  return slow_val * std::pow(fast_val / slow_val, nl_clamp01(s01));
}

inline int nl_hex_nibble(char c) {
  if (c >= '0' && c <= '9') {
    return c - '0';
  }
  if (c >= 'a' && c <= 'f') {
    return 10 + (c - 'a');
  }
  if (c >= 'A' && c <= 'F') {
    return 10 + (c - 'A');
  }
  return -1;
}

inline char nl_ascii_lower(char c) {
  return (c >= 'A' && c <= 'Z') ? static_cast<char>(c - 'A' + 'a') : c;
}

inline bool nl_is_sep(char c) {
  return c == ',' || c == ';' || c == ' ' || c == '\t' || c == '\r' || c == '\n';
}

inline float nl_shimmer_4(uint32_t now_ms, float rate) {
  // Use double for time-to-phase conversion so 49-day uint32_t uptime keeps full precision.
  const double t = static_cast<double>(now_ms) * 0.001 * static_cast<double>(rate);
  const double two_pi = 6.28318530717958647692;
  const float p1 = static_cast<float>(std::fmod(t * 2.1, two_pi));
  const float p2 = static_cast<float>(std::fmod(t * 5.3 + 0.7, two_pi));
  const float p3 = static_cast<float>(std::fmod(t * 8.9 + 1.9, two_pi));
  const float p4 = static_cast<float>(std::fmod(t * 14.7 + 3.1, two_pi));
  const float w = 0.42f * std::sin(p1) + 0.28f * std::sin(p2) + 0.18f * std::sin(p3) + 0.12f * std::sin(p4);
  return nl_clamp01(0.5f + 0.5f * w);
}

}  // namespace detail

// ---------------------------------------------------------------------------
// LED drive
// ---------------------------------------------------------------------------

struct NightLightDuty {
  float r, g, b;
};

// Duty of the three LED channels, with the stock firmware's (1.00.29) limits: the brightness is
// linear, the colours together never get more than one full channel, green and blue are weakened to
// make white white, and no pulse is shorter than 6 of its 2000 steps. Two things differ: 1 % gives
// 5 % light, the least that can be seen in a lit room (1 to 100 % fill the range above it), and
// colours are sRGB instead of linear, which keeps orange orange and lets effects fade evenly.
inline NightLightDuty night_light_duty(float brightness, float color_brightness, float r, float g, float b) {
  static constexpr float COLOR_GAMMA = 2.2f;
  static constexpr float GREEN = 0.6f;
  static constexpr float BLUE = 0.9f;
  static constexpr float STEP = 1.0f / 2000.0f;
  const auto linear = [color_brightness](float c) {
    return std::pow(detail::nl_clamp01(color_brightness * c), COLOR_GAMMA);
  };
  const float lr = linear(r), lg = linear(g), lb = linear(b);
  const float set = detail::nl_clamp01(brightness);
  const float level = set < 0.01f ? 4.96f * set : 0.04f + 0.96f * set;  // fades still reach zero
  const float scale = level / std::max(1.0f, lr + lg + lb);
  const auto drive = [](float duty) { return duty < STEP ? 0.0f : std::max(duty, 6.0f * STEP); };
  return {drive(lr * scale), drive(lg * scale * GREEN), drive(lb * scale * BLUE)};
}

// ---------------------------------------------------------------------------
// A. 60 fps Custom Night Light Engine
// ---------------------------------------------------------------------------

enum class NightLightMotion : uint8_t {
  BLEND = 0,
  BREATHE = 1,
  PULSE = 2,
  FLICKER = 3,
  STEP = 4,
};

struct NightLightRgb {
  uint8_t r{255};
  uint8_t g{255};
  uint8_t b{255};
};

class NightLightCustomEngine {
 public:
  static constexpr size_t MAX_STOPS = 8;
  static constexpr int DEFAULT_SPEED = 50;

  NightLightCustomEngine() { this->reset_default(); }

  void reset_default() {
    this->motion_ = NightLightMotion::BLEND;
    this->speed_ = DEFAULT_SPEED;
    this->count_ = 3;
    this->stops_[0] = {0xF9, 0x73, 0x16};  // #f97316
    this->stops_[1] = {0xFB, 0x71, 0x85};  // #fb7185
    this->stops_[2] = {0xA7, 0x8B, 0xFA};  // #a78bfa
    this->rebuild_spec_();
  }

  bool configure(const std::string &motion_str, int speed, const std::string &colors_csv) {
    NightLightMotion parsed_motion = NightLightMotion::BLEND;
    if (!parse_motion_(motion_str, parsed_motion)) {
      return false;
    }

    std::array<NightLightRgb, MAX_STOPS> parsed_stops{};
    size_t parsed_count = 0;
    if (!parse_colors_(colors_csv, parsed_stops, parsed_count)) {
      return false;
    }

    const int clamped_speed = std::max(1, std::min(100, speed));
    this->motion_ = parsed_motion;
    this->speed_ = clamped_speed;
    this->count_ = parsed_count;
    for (size_t i = 0; i < parsed_count; i++) {
      this->stops_[i] = parsed_stops[i];
    }
    this->rebuild_spec_();
    return true;
  }

  NightLightMotion motion() const { return this->motion_; }
  int speed() const { return this->speed_; }
  size_t stop_count() const { return this->count_; }
  NightLightRgb stop(size_t index) const { return index < this->count_ ? this->stops_[index] : NightLightRgb{0, 0, 0}; }
  const std::string &spec_string() const { return this->spec_; }

  static const char *motion_name(NightLightMotion m) {
    switch (m) {
      case NightLightMotion::BLEND:
        return "blend";
      case NightLightMotion::BREATHE:
        return "breathe";
      case NightLightMotion::PULSE:
        return "pulse";
      case NightLightMotion::FLICKER:
        return "flicker";
      case NightLightMotion::STEP:
        return "step";
    }
    return "blend";
  }

  void sample(uint32_t now_ms, float &r, float &g, float &b, float &bri_scale) const {
    const float s = static_cast<float>(this->speed_ - 1) / 99.0f;

    switch (this->motion_) {
      case NightLightMotion::BLEND: {
        bri_scale = 1.0f;
        this->sample_blend_rgb_(now_ms, s, r, g, b);
        return;
      }

      case NightLightMotion::BREATHE: {
        const float period_ms = detail::nl_exp_map(10000.0f, 1400.0f, s);
        const uint32_t period_u32 = std::max<uint32_t>(400u, static_cast<uint32_t>(period_ms + 0.5f));
        const uint32_t total_u32 = period_u32 * static_cast<uint32_t>(this->count_);
        const uint32_t in_total = now_ms % total_u32;
        const size_t idx = (in_total / period_u32) % this->count_;
        const float u = static_cast<float>(in_total % period_u32) / static_cast<float>(period_u32);

        const float wave = 0.5f - 0.5f * std::cos(detail::NL_TWO_PI * u);
        bri_scale = 0.12f + 0.88f * wave;

        if (this->count_ == 1) {
          this->stop_rgb_(0, r, g, b);
        } else if (u < 0.12f) {
          const size_t prev = (idx + this->count_ - 1) % this->count_;
          const float t = detail::nl_cosine_ease(0.5f + 0.5f * (u / 0.12f));
          this->lerp_stops_(prev, idx, t, r, g, b);
        } else if (u > 0.88f) {
          const size_t next = (idx + 1) % this->count_;
          const float t = detail::nl_cosine_ease(0.5f * ((u - 0.88f) / 0.12f));
          this->lerp_stops_(idx, next, t, r, g, b);
        } else {
          this->stop_rgb_(idx, r, g, b);
        }
        return;
      }

      case NightLightMotion::PULSE: {
        const float pulse_ms = detail::nl_exp_map(4500.0f, 550.0f, s);
        const uint32_t pulse_u32 = std::max<uint32_t>(250u, static_cast<uint32_t>(pulse_ms + 0.5f));
        const float u = static_cast<float>(now_ms % pulse_u32) / static_cast<float>(pulse_u32);

        float env = 0.0f;
        if (u <= 0.14f) {
          env = detail::nl_cosine_ease(u / 0.14f);
        } else {
          const float d = (u - 0.14f) / 0.86f;
          constexpr float k = 3.6f;
          const float e_min = std::exp(-k);
          env = (std::exp(-k * d) - e_min) / (1.0f - e_min);
        }
        bri_scale = 0.22f + 0.78f * detail::nl_clamp01(env);
        this->sample_blend_rgb_(now_ms, s, r, g, b);
        return;
      }

      case NightLightMotion::FLICKER: {
        const float rate = 0.45f + 2.55f * s;
        const float shimmer = detail::nl_shimmer_4(now_ms, rate);
        bri_scale = 0.45f + 0.55f * shimmer;
        this->sample_blend_rgb_(now_ms, s, r, g, b);
        return;
      }

      case NightLightMotion::STEP: {
        bri_scale = 1.0f;
        if (this->count_ == 1) {
          this->stop_rgb_(0, r, g, b);
          return;
        }
        const float step_ms = detail::nl_exp_map(8000.0f, 600.0f, s);
        const uint32_t step_u32 = std::max<uint32_t>(360u, static_cast<uint32_t>(step_ms + 0.5f));
        const uint32_t total_u32 = step_u32 * static_cast<uint32_t>(this->count_);
        const uint32_t in_total = now_ms % total_u32;
        const size_t idx = (in_total / step_u32) % this->count_;
        const size_t next = (idx + 1) % this->count_;
        const uint32_t in_step = in_total % step_u32;
        const uint32_t fade_ms = std::min<uint32_t>(180u, step_u32 / 2u);

        if (in_step >= step_u32 - fade_ms) {
          const float u = static_cast<float>(in_step - (step_u32 - fade_ms)) / static_cast<float>(fade_ms);
          this->lerp_stops_(idx, next, detail::nl_cosine_ease(u), r, g, b);
        } else {
          this->stop_rgb_(idx, r, g, b);
        }
        return;
      }
    }
  }

 private:
  void stop_rgb_(size_t idx, float &r, float &g, float &b) const {
    const NightLightRgb &c = this->stops_[idx];
    r = static_cast<float>(c.r) / 255.0f;
    g = static_cast<float>(c.g) / 255.0f;
    b = static_cast<float>(c.b) / 255.0f;
  }

  void lerp_stops_(size_t a, size_t b_idx, float t, float &r, float &g, float &b) const {
    float ar = 0.0f, ag = 0.0f, ab = 0.0f;
    float br = 0.0f, bg = 0.0f, bb = 0.0f;
    this->stop_rgb_(a, ar, ag, ab);
    this->stop_rgb_(b_idx, br, bg, bb);
    r = detail::nl_clamp01(detail::nl_lerp(ar, br, t));
    g = detail::nl_clamp01(detail::nl_lerp(ag, bg, t));
    b = detail::nl_clamp01(detail::nl_lerp(ab, bb, t));
  }

  void sample_blend_rgb_(uint32_t now_ms, float s, float &r, float &g, float &b) const {
    if (this->count_ == 1) {
      this->stop_rgb_(0, r, g, b);
      return;
    }
    // Speed 1 -> 24000 ms, Speed 100 -> 2000 ms (perceptually smooth exponential curve).
    const float cycle_ms = detail::nl_exp_map(24000.0f, 2000.0f, s);
    const uint32_t cycle_u32 = std::max<uint32_t>(1000u, static_cast<uint32_t>(cycle_ms + 0.5f));
    const float pos =
        (static_cast<float>(now_ms % cycle_u32) / static_cast<float>(cycle_u32)) * static_cast<float>(this->count_);
    const size_t idx = static_cast<size_t>(pos) % this->count_;
    const size_t next = (idx + 1) % this->count_;
    const float frac = pos - std::floor(pos);
    this->lerp_stops_(idx, next, detail::nl_cosine_ease(frac), r, g, b);
  }

  static bool parse_motion_(const std::string &raw, NightLightMotion &out) {
    size_t start = 0;
    size_t end = raw.size();
    while (start < end && detail::nl_is_sep(raw[start])) {
      start++;
    }
    while (end > start && detail::nl_is_sep(raw[end - 1])) {
      end--;
    }
    std::string m;
    m.reserve(end - start);
    for (size_t i = start; i < end; i++) {
      m.push_back(detail::nl_ascii_lower(raw[i]));
    }
    if (m == "blend") {
      out = NightLightMotion::BLEND;
      return true;
    }
    if (m == "breathe") {
      out = NightLightMotion::BREATHE;
      return true;
    }
    if (m == "pulse") {
      out = NightLightMotion::PULSE;
      return true;
    }
    if (m == "flicker") {
      out = NightLightMotion::FLICKER;
      return true;
    }
    if (m == "step") {
      out = NightLightMotion::STEP;
      return true;
    }
    return false;
  }

  static bool parse_hex_color_(const char *s, size_t len, NightLightRgb &out) {
    if (len == 7 && s[0] == '#') {
      s++;
      len = 6;
    }
    if (len != 6) {
      return false;
    }
    int nibs[6];
    for (size_t i = 0; i < 6; i++) {
      nibs[i] = detail::nl_hex_nibble(s[i]);
      if (nibs[i] < 0) {
        return false;
      }
    }
    out.r = static_cast<uint8_t>((nibs[0] << 4) | nibs[1]);
    out.g = static_cast<uint8_t>((nibs[2] << 4) | nibs[3]);
    out.b = static_cast<uint8_t>((nibs[4] << 4) | nibs[5]);
    return true;
  }

  static bool parse_colors_(const std::string &csv, std::array<NightLightRgb, MAX_STOPS> &out, size_t &count) {
    count = 0;
    size_t i = 0;
    const size_t n = csv.size();
    while (i < n) {
      while (i < n && detail::nl_is_sep(csv[i])) {
        i++;
      }
      if (i >= n) {
        break;
      }
      const size_t tok_start = i;
      while (i < n && !detail::nl_is_sep(csv[i])) {
        i++;
      }
      const size_t tok_len = i - tok_start;
      if (count >= MAX_STOPS) {
        return false;
      }
      NightLightRgb c{};
      if (!parse_hex_color_(csv.data() + tok_start, tok_len, c)) {
        return false;
      }
      out[count++] = c;
    }
    return count >= 1 && count <= MAX_STOPS;
  }

  void rebuild_spec_() {
    char buf[128];
    int pos = std::snprintf(buf, sizeof(buf), "%s|%d|", motion_name(this->motion_), this->speed_);
    if (pos < 0) {
      this->spec_.clear();
      return;
    }
    for (size_t i = 0; i < this->count_; i++) {
      const NightLightRgb &c = this->stops_[i];
      const int wrote = std::snprintf(buf + pos, sizeof(buf) - static_cast<size_t>(pos), "%s#%02x%02x%02x",
                                      i == 0 ? "" : ",", c.r, c.g, c.b);
      if (wrote < 0 || static_cast<size_t>(pos + wrote) >= sizeof(buf)) {
        break;
      }
      pos += wrote;
    }
    this->spec_.assign(buf, static_cast<size_t>(pos));
  }

  NightLightMotion motion_{NightLightMotion::BLEND};
  int speed_{DEFAULT_SPEED};
  size_t count_{0};
  std::array<NightLightRgb, MAX_STOPS> stops_{};
  std::string spec_;
};

// ---------------------------------------------------------------------------
// B. Heater Glow (live heater state ambient indicator)
// ---------------------------------------------------------------------------

inline void sample_heater_glow(uint32_t now_ms, bool running, uint8_t mode, uint8_t auto_output, bool fault_inhibited,
                               float &r, float &g, float &b, float &bri_scale) {
  if (fault_inhibited) {
    // Smooth red warning pulse (#ef4444), bri_scale 0.25..1.0, 1.2 s period.
    const float u = static_cast<float>(now_ms % 1200u) / 1200.0f;
    const float wave = 0.5f - 0.5f * std::cos(detail::NL_TWO_PI * u);
    r = 239.0f / 255.0f;
    g = 68.0f / 255.0f;
    b = 68.0f / 255.0f;
    bri_scale = 0.25f + 0.75f * wave;
    return;
  }

  if (!running) {
    // Calm dim warm amber standby (#ff9b4a), bri_scale 0.18.
    r = 255.0f / 255.0f;
    g = 155.0f / 255.0f;
    b = 74.0f / 255.0f;
    bri_scale = 0.18f;
    return;
  }

  if (mode == 4) {
    // Fan Only: cool sky-blue gentle breath (#38bdf8), bri_scale 0.55..0.90.
    const float u = static_cast<float>(now_ms % 4000u) / 4000.0f;
    const float wave = 0.5f - 0.5f * std::cos(detail::NL_TWO_PI * u);
    r = 56.0f / 255.0f;
    g = 189.0f / 255.0f;
    b = 248.0f / 255.0f;
    bri_scale = 0.55f + 0.35f * wave;
    return;
  }

  if (mode == 5 && auto_output == 0) {
    // Auto idle: calm soft gold (#fbbf24), bri_scale 0.40..0.55.
    const float u = static_cast<float>(now_ms % 5000u) / 5000.0f;
    const float wave = 0.5f - 0.5f * std::cos(detail::NL_TWO_PI * u);
    r = 251.0f / 255.0f;
    g = 191.0f / 255.0f;
    b = 36.0f / 255.0f;
    bri_scale = 0.40f + 0.15f * wave;
    return;
  }

  // Heating Low (1), Med (2), High (3); in Auto mode use auto_output.
  uint8_t level = (mode == 5) ? auto_output : mode;
  if (level < 1) {
    level = 1;
  } else if (level > 3) {
    level = 3;
  }

  const float rate = 0.65f + 0.55f * static_cast<float>(level - 1);
  const float shimmer = detail::nl_shimmer_4(now_ms, rate);

  if (level == 1) {
    // Level 1: soft golden ember (#f59e0b <-> #fbbf24), bri 0.45..0.65.
    r = detail::nl_lerp(245.0f / 255.0f, 251.0f / 255.0f, shimmer);
    g = detail::nl_lerp(158.0f / 255.0f, 191.0f / 255.0f, shimmer);
    b = detail::nl_lerp(11.0f / 255.0f, 36.0f / 255.0f, shimmer);
    bri_scale = 0.45f + 0.20f * shimmer;
  } else if (level == 2) {
    // Level 2: rich ember orange (#ea580c <-> #f97316), bri 0.65..0.85.
    r = detail::nl_lerp(234.0f / 255.0f, 249.0f / 255.0f, shimmer);
    g = detail::nl_lerp(88.0f / 255.0f, 115.0f / 255.0f, shimmer);
    b = detail::nl_lerp(12.0f / 255.0f, 22.0f / 255.0f, shimmer);
    bri_scale = 0.65f + 0.20f * shimmer;
  } else {
    // Level 3: vivid warm flame (#ff3d00 <-> #ff7a1a), bri 0.82..1.00.
    r = 1.0f;
    g = detail::nl_lerp(61.0f / 255.0f, 122.0f / 255.0f, shimmer);
    b = detail::nl_lerp(0.0f, 26.0f / 255.0f, shimmer);
    bri_scale = 0.82f + 0.18f * shimmer;
  }
}

// ---------------------------------------------------------------------------
// C. 1-pixel RGB DDP v1 Receiver (UDP :4048)
// ---------------------------------------------------------------------------

static constexpr uint16_t DDP_PORT_DEFAULT = 4048;
static constexpr uint32_t DDP_DEFAULT_LEASE_MS = 2500;
static constexpr size_t DDP_HEADER_LEN = 10;
static constexpr size_t DDP_HEADER_TIMECODE_LEN = 14;
static constexpr uint8_t DDP_VER_MASK = 0xC0;
static constexpr uint8_t DDP_VER1 = 0x40;
static constexpr uint8_t DDP_FLAG_PUSH = 0x01;
static constexpr uint8_t DDP_FLAG_QUERY = 0x02;
static constexpr uint8_t DDP_FLAG_REPLY = 0x04;
static constexpr uint8_t DDP_FLAG_TIMECODE = 0x10;
static constexpr uint8_t DDP_REPLY_FLAGS1 = DDP_VER1 | DDP_FLAG_REPLY | DDP_FLAG_PUSH;  // 0x45
static constexpr uint8_t DDP_ID_STATUS = 0xFA;
static constexpr uint8_t DDP_ID_CONFIG = 0xFB;

inline bool ddp_data_type_supported(uint8_t dt) { return dt == 0x00 || dt == 0x01 || dt == 0x0B; }

class NightLightDdpReceiver {
 public:
  enum class Result : uint8_t { NONE, BUFFERED, PUSH, QUERY_REPLY, INVALID };

  explicit NightLightDdpReceiver(uint32_t lease_ms = DDP_DEFAULT_LEASE_MS) : lease_ms_(lease_ms) {}

  void set_lease_ms(uint32_t lease_ms) { this->lease_ms_ = lease_ms; }
  uint32_t lease_ms() const { return this->lease_ms_; }

  void reset() {
    this->rgb_ = {0, 0, 0};
    this->frame_committed_ = false;
    this->active_ = false;
    this->last_rx_ms_ = 0;
  }

  /// Processes one UDP datagram. On QUERY_REPLY, populates reply_out with a complete
  /// DDP reply packet (10 B header + JSON). On PUSH, updates pixel 0 RGB and lease timer.
  Result feed(const uint8_t *pkt, size_t pkt_len, uint32_t now_ms, std::vector<uint8_t> &reply_out) {
    reply_out.clear();
    this->rx++;
    if (pkt == nullptr || pkt_len < DDP_HEADER_LEN) {
      this->bad++;
      return Result::INVALID;
    }
    const uint8_t flags1 = pkt[0];
    if ((flags1 & DDP_VER_MASK) != DDP_VER1) {
      this->bad++;
      return Result::INVALID;
    }
    const size_t hdr_len = (flags1 & DDP_FLAG_TIMECODE) != 0 ? DDP_HEADER_TIMECODE_LEN : DDP_HEADER_LEN;
    if (pkt_len < hdr_len) {
      this->bad++;
      return Result::INVALID;
    }

    const uint8_t data_type = pkt[2];
    const uint8_t id = pkt[3];
    const uint32_t offset = (static_cast<uint32_t>(pkt[4]) << 24) | (static_cast<uint32_t>(pkt[5]) << 16) |
                            (static_cast<uint32_t>(pkt[6]) << 8) | static_cast<uint32_t>(pkt[7]);
    const uint16_t payload_len = static_cast<uint16_t>((static_cast<uint16_t>(pkt[8]) << 8) | pkt[9]);
    if (pkt_len < hdr_len + static_cast<size_t>(payload_len)) {
      this->bad++;
      return Result::INVALID;
    }

    // Handle JSON discovery QUERY packets (0xFA status, 0xFB config) before display checks.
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
    if ((flags1 & DDP_FLAG_REPLY) != 0) {
      return Result::NONE;
    }

    if (!ddp_data_type_supported(data_type)) {
      this->bad++;
      return Result::INVALID;
    }

    // Ignore non-display JSON control IDs (0xF6..0xFE) when QUERY is not set.
    if (id >= 0xF6 && id <= 0xFE) {
      return Result::NONE;
    }

    if (this->frame_committed_) {
      this->rgb_ = {0, 0, 0};
      this->frame_committed_ = false;
    }

    if (payload_len > 0 && offset < 3u) {
      const size_t off = static_cast<size_t>(offset);
      const size_t avail = 3u - off;
      const size_t copy_n = std::min<size_t>(payload_len, avail);
      std::memcpy(this->rgb_.data() + off, pkt + hdr_len, copy_n);
    }

    if ((flags1 & DDP_FLAG_PUSH) != 0) {
      this->frame_committed_ = true;
      this->active_ = true;
      this->last_rx_ms_ = now_ms;
      this->push++;
      return Result::PUSH;
    }
    return Result::BUFFERED;
  }

  uint8_t r() const { return this->rgb_[0]; }
  uint8_t g() const { return this->rgb_[1]; }
  uint8_t b() const { return this->rgb_[2]; }

  bool active() const { return this->active_; }
  uint32_t last_rx_ms() const { return this->last_rx_ms_; }
  bool expired(uint32_t now_ms) const { return this->active_ && (now_ms - this->last_rx_ms_ >= this->lease_ms_); }
  void clear_active() { this->active_ = false; }

  uint32_t rx{0};
  uint32_t push{0};
  uint32_t bad{0};
  uint32_t query{0};

 private:
  bool build_query_reply_(uint8_t req_id, std::vector<uint8_t> &out) const {
    char jbuf[192];
    int n = 0;
    if (req_id == DDP_ID_STATUS) {
      n = std::snprintf(jbuf, sizeof(jbuf),
                        "{\"status\":{\"man\":\"Librevee\",\"mod\":\"Librevee H7131\",\"ver\":\"1.0\",\"pixels\":1}}");
    } else if (req_id == DDP_ID_CONFIG) {
      n = std::snprintf(
          jbuf, sizeof(jbuf),
          "{\"config\":{\"man\":\"Librevee\",\"mod\":\"Librevee H7131\",\"ports\":[{\"port\":0,\"ts\":0,\"l\":1,\"ss\":0}]}}");
    } else {
      return false;
    }
    if (n <= 0 || static_cast<size_t>(n) >= sizeof(jbuf)) {
      return false;
    }
    const size_t jlen = static_cast<size_t>(n);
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
    std::memcpy(out.data() + DDP_HEADER_LEN, jbuf, jlen);
    return true;
  }

  uint32_t lease_ms_{DDP_DEFAULT_LEASE_MS};
  std::array<uint8_t, 3> rgb_{{0, 0, 0}};
  bool frame_committed_{false};
  bool active_{false};
  uint32_t last_rx_ms_{0};
};

}  // namespace librevee_h7131
}  // namespace esphome
