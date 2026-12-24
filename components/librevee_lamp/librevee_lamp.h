#pragma once

#include <deque>
#include <memory>
#include <string>
#include <vector>

#include "esphome/components/binary_sensor/binary_sensor.h"
#include "esphome/components/button/button.h"
#include "esphome/components/sensor/sensor.h"
#include "esphome/components/socket/socket.h"
#include "esphome/components/switch/switch.h"
#include "esphome/components/text_sensor/text_sensor.h"
#include "esphome/components/uart/uart.h"
#include "esphome/core/automation.h"
#include "esphome/core/component.h"
#include "esphome/core/defines.h"
#ifdef USE_LIGHT
#include "esphome/components/light/light_output.h"
#include "esphome/components/light/light_state.h"
#endif
#ifdef USE_TIME
#include "esphome/components/time/real_time_clock.h"
#endif

#include "flash_backup.h"
#include "boot_guard.h"
#include "lamp_core.h"

namespace esphome {
namespace librevee_lamp {

/// Counters shown in the "Controller link stats" diagnostic sensor.
struct LampStats {
  uint32_t tx_frames{0};
  uint32_t tx_dropped{0};
  uint32_t rx_unknown{0};
  uint32_t rx_ignored{0};
  uint32_t rx_malformed{0};
  uint32_t lan_rx{0};
  uint32_t lan_bad{0};
  uint32_t lan_writes{0};
  uint32_t lan_rejected{0};
  uint32_t lan_not_ready{0};
  uint32_t wake_requests{0};
  uint32_t api_rejected{0};
  uint32_t zone_rejected{0};
  uint32_t zone_mismatch{0};
  uint8_t last_unknown_cmd{0};
};

class LibreveeLamp : public Component, public uart::UARTDevice {
 public:
  void setup() override;
  void loop() override;
  void dump_config() override;
  float get_setup_priority() const override { return setup_priority::AFTER_WIFI; }

  // Configuration (set from Python)
  void set_boot_handshake(bool v) { this->boot_handshake_ = v; }
  void set_answer_requests(bool v) { this->answer_requests_ = v; }
  void set_link_timeout_ms(uint32_t v) { this->link_timeout_ms_ = v; }
  void set_state_poll_ms(uint32_t v) { this->state_poll_ms_ = v; }
  void set_profile(const core::Profile *p) { this->profile_ = p; }
  void set_probe_patched_controller(bool v) { this->probe_patched_ = v; }
  void set_razer_direct(bool v) { this->razer_direct_ = v; }
  void set_stream_lease_ms(uint32_t v) { this->stream_lease_ms_ = v; }
  void set_fast_baud(uint32_t v) { this->fast_baud_ = v; }
  void set_wifi_hard(const std::string &v) { this->wifi_hard_ = v; }
  void set_wifi_soft(const std::string &v) { this->wifi_soft_ = v; }
  void set_log_payloads(bool v) { this->log_payloads_ = v; }
  void set_lan_api_mode(core::LanApiMode mode) { this->lan_api_mode_ = mode; }
  void set_lan_api(bool v) { this->lan_api_mode_ = v ? core::LanApiMode::FULL : core::LanApiMode::DISABLED; }
  void set_ddp_enabled(bool v) { this->ddp_enabled_ = v; }
  void set_ddp_port(uint16_t v) { this->ddp_port_ = v; }
  void set_ddp_reverse(bool v) { this->ddp_reverse_ = v; }
  void set_razer_lease_ms(uint32_t v) { this->razer_lease_ms_ = v; }
  void set_flash_backup(const std::string &token, uint16_t port, uint32_t window_ms) {
    this->flash_.configure(token, port, window_ms);
  }
#ifdef USE_TIME
  void set_time(time::RealTimeClock *t) { this->time_ = t; }
#endif

  // Entities
  void set_link_ok_binary_sensor(binary_sensor::BinarySensor *s) { this->link_ok_bs_ = s; }
  void set_controller_version_text_sensor(text_sensor::TextSensor *s) { this->version_ts_ = s; }
  void set_device_id_text_sensor(text_sensor::TextSensor *s) { this->device_id_ts_ = s; }
  void set_light_state_text_sensor(text_sensor::TextSensor *s) { this->light_ts_ = s; }
  void set_state_json_text_sensor(text_sensor::TextSensor *s) { this->state_json_ts_ = s; }
  void set_pt_reply_text_sensor(text_sensor::TextSensor *s) { this->pt_reply_ts_ = s; }
  void set_link_stats_text_sensor(text_sensor::TextSensor *s) { this->stats_ts_ = s; }
  void set_flash_backup_text_sensor(text_sensor::TextSensor *s) { this->flash_ts_ = s; }
  void set_boot_guard(BootGuardComponent *g) { this->guard_ = g; }
  void set_boot_guard_text_sensor(text_sensor::TextSensor *s) { this->guard_ts_ = s; }
  void set_controller_patch_text_sensor(text_sensor::TextSensor *s) { this->patch_ts_ = s; }
  void set_rf_event_text_sensor(text_sensor::TextSensor *s) { this->rf_event_ts_ = s; }
  void set_button_event_text_sensor(text_sensor::TextSensor *s) { this->button_event_ts_ = s; }
  void set_rf_remote_key_text_sensor(text_sensor::TextSensor *s) { this->rf_key_ts_ = s; }
  void set_microphone_level_sensor(sensor::Sensor *s) { this->mic_level_ = s; }
  void set_microphone_peak_sensor(sensor::Sensor *s) { this->mic_peak_ = s; }
  void set_microphone_beat_binary_sensor(binary_sensor::BinarySensor *s) { this->mic_beat_ = s; }
  void set_microphone_switch(switch_::Switch *s) { this->mic_switch_ = s; }
  void set_gradient_switch(switch_::Switch *s) { this->gradient_switch_ = s; }
  void set_zone_switch(uint8_t zone, switch_::Switch *s) { this->zone_switch_[zone - 1] = s; }
#ifdef USE_LIGHT
  void set_light_state(light::LightState *s) { this->light_state_ = s; }
#endif
  const core::Profile *profile() const { return this->profile_; }

  void start_flash_backup();
  void rollback_to_stock();

  // Direct encrypted ESPHome control commands (all validated and serialized on the controller queue)
  bool send_turn(bool on);
  bool send_brightness(int32_t value);
  bool send_colorwc(int32_t r, int32_t g, int32_t b, int32_t kelvin);
  bool send_pt_real(const std::vector<std::string> &commands);
  bool send_razer(const std::string &pt_b64);
  bool send_gradient(bool on);
  void request_state();

  /// Direct frame stream (patched controller only): 24 ring bytes (8 x RGB), two ripple channels,
  /// warm and cold white. Refused, with a counter, unless the controller answered E3 as patched.
  bool stream_frame(const std::vector<int32_t> &ring, int32_t ripple_a, int32_t ripple_b, int32_t warm, int32_t cold);
  /// H6072 Patch 2 direct frame stream: base64 of 132 x RGB (396 B), warm/cold white PWM (0..2399),
  /// and optional lease_ms (-1 = default stream_lease, 0 = stop stream, 1..1000 = explicit lease).
  bool stream_frame_h6072(const std::string &pixels_b64, int32_t ww, int32_t cw, int32_t lease_ms);
  /// H60B0 Patch 2 direct frame stream (35 B E0): base64 of 8 x RGB (24 B), PC6 ripple RGB (0..255),
  /// PB7/PB6 ripple warm/cold white (0..255), PD1/PD0 bottom warm/cold white (0..255), and optional
  /// lease_ms (-1..1000).
  bool stream_frame_h60b0(const std::string &pixels_b64, int32_t ripple_r, int32_t ripple_g, int32_t ripple_b,
                          int32_t ripple_ww, int32_t ripple_cw, int32_t bottom_ww, int32_t bottom_cw, int32_t lease_ms);
  /// H60B0 Patch 2 ripple motor control (E6): mode (0=stock, 1=fwd, 2=rev, 3=oscillate), freq_hz
  /// (0 or 15..180), osc_period_s (3..60). Strictly gated on `gate.motor_ctrl_ok()`.
  bool send_motor(int32_t mode, int32_t freq_hz, int32_t osc_period_s);
  /// H60B0 Patch 2 opt-in combined 3-zone power budget (E7): 100..150%. Boot default is always 100%;
  /// never auto-raises above 100%. Strictly gated on `gate.power_budget_ok()`.
  bool send_power_budget(int32_t percent);
  void stream_stop();
  /// H60B0 zone write (1 ripple, 2 side, 3 bottom); the lamp applies its two-of-three rule.
  bool set_zone(uint8_t zone, bool on);
  void set_microphone(bool on);
  void on_shutdown() override;

 protected:
  // UART side
  void read_uart_(uint32_t now);
  void handle_frames_(uint32_t now);
  void handle_frame_(uint8_t cmd, const uint8_t *p, size_t len, uint32_t now);
  void on_identity_(const uint8_t *p, size_t len);
  void on_state_(uint8_t cmd, const uint8_t *p, size_t len, uint32_t now);
  void on_service_config_(const uint8_t *p, size_t len);
  void run_handshake_(uint32_t now);
  void update_link_(uint32_t now);
  void watch_network_(uint32_t now);
  void check_razer_lease_(uint32_t now);

  // Frames to the controller
  bool queue_(uint8_t cmd, std::vector<uint8_t> payload, bool latest_wins = false, bool priority = false);
  bool queue_(uint8_t cmd, std::initializer_list<uint8_t> payload) {
    return this->queue_(cmd, std::vector<uint8_t>(payload));
  }
  void process_tx_(uint32_t now);
  void send_versions_();
  void send_clock_();
  void send_epoch_();
  void mark_request_(uint32_t now);
  bool time_valid_();

  // LAN side (stage 2)
  void lan_loop_(uint32_t now);
  bool lan_open_sockets_();
  void lan_service_(socket::Socket *sock);
  void lan_handle_(const uint8_t *data, size_t len, const struct sockaddr_in &from);
  void lan_reply_(const char *text, size_t len, const struct sockaddr_in &from);

  // DDP direct streaming receiver (UDP 4048)
  void ddp_loop_(uint32_t now);
  bool ddp_open_socket_();
  void ddp_service_();
  void ddp_handle_push_();

  bool writes_ready_() const;
  bool status_ready_() const;
  bool identity_ok_() const;

  // Presentation
  void publish_identity_();
  void publish_light_();
  void sync_esphome_light_();
  void publish_pt_reply_(const uint8_t *p, size_t len);
  void publish_stats_(uint32_t now);
  void log_payload_(const char *dir, uint8_t cmd, const uint8_t *p, size_t len);
  void on_link_change_(bool ok, uint32_t now);
  void on_zones_(const uint8_t *p, size_t len);
  void publish_zones_(bool force);
  void run_zone_refresh_(uint32_t now);
  void run_patch_(uint32_t now);
  bool on_patch_frame_(uint8_t cmd, const uint8_t *p, size_t len, uint32_t now);
  void publish_patch_(uint32_t now);
  void publish_microphone_(uint8_t level, uint8_t peak, bool beat);
  void publish_rf_event_(const core::RfKeyEvent &ev);
  void publish_button_event_(const core::ButtonEvent &ev);
  bool stream_ready_() const;
  bool is_h6072_stream_() const {
    return this->gate_.stream_ok() && this->gate_.num_pixels() == core::H6072_NUM_PIXELS;
  }
  bool is_h60b0_v2_stream_() const { return this->gate_.h60b0_stream_v2_ok(); }
  bool submit_stream_(const core::StreamFrame &f);
  bool submit_h60b0_stream_v2_(const core::H60B0StreamFrameV2 &f, uint16_t lease_override = 0);
  bool submit_h6072_stream_(const core::H6072StreamFrame &f, uint16_t lease_override = 0);
  bool apply_uart_baud_(uint32_t baud);
  void lan_razer_direct_(const std::vector<uint8_t> &packet);

  // Configuration
  bool boot_handshake_{true};
  bool answer_requests_{true};
  uint32_t link_timeout_ms_{30000};
  uint32_t state_poll_ms_{0};
  uint32_t razer_lease_ms_{10000};
  const core::Profile *profile_{&core::PROFILE_H6072};
  std::string wifi_hard_;  // empty until setup(): the profile's own version
  std::string wifi_soft_{"9.00.01"};
  bool log_payloads_{false};
  core::LanApiMode lan_api_mode_{core::LanApiMode::DISABLED};
  bool ddp_enabled_{false};
  uint16_t ddp_port_{core::DDP_PORT_DEFAULT};
  bool ddp_reverse_{true};
  bool probe_patched_{false};
  bool razer_direct_{true};
  uint32_t stream_lease_ms_{core::StreamPlanner::DEFAULT_LEASE_MS};
  uint32_t fast_baud_{0};
#ifdef USE_TIME
  time::RealTimeClock *time_{nullptr};
#endif

  binary_sensor::BinarySensor *link_ok_bs_{nullptr};
  text_sensor::TextSensor *version_ts_{nullptr};
  text_sensor::TextSensor *device_id_ts_{nullptr};
  text_sensor::TextSensor *light_ts_{nullptr};
  text_sensor::TextSensor *state_json_ts_{nullptr};
  text_sensor::TextSensor *pt_reply_ts_{nullptr};
  text_sensor::TextSensor *stats_ts_{nullptr};
  text_sensor::TextSensor *flash_ts_{nullptr};
  text_sensor::TextSensor *guard_ts_{nullptr};
  BootGuardComponent *guard_{nullptr};
  text_sensor::TextSensor *patch_ts_{nullptr};
  text_sensor::TextSensor *rf_event_ts_{nullptr};
  text_sensor::TextSensor *button_event_ts_{nullptr};
  text_sensor::TextSensor *rf_key_ts_{nullptr};
  sensor::Sensor *mic_level_{nullptr};
  sensor::Sensor *mic_peak_{nullptr};
  binary_sensor::BinarySensor *mic_beat_{nullptr};
  switch_::Switch *mic_switch_{nullptr};
  switch_::Switch *gradient_switch_{nullptr};
#ifdef USE_LIGHT
  light::LightState *light_state_{nullptr};
#endif

  // Controller link
  core::FrameParser parser_;
  core::Identity identity_;
  bool identity_conflict_{false};
  core::LightState light_;
  uint32_t state_ms_{0};
  std::vector<uint8_t> pt_blob_;
  std::string pt_reply_burst_;
  uint32_t last_pt_reply_ms_{0};
  core::ServiceConfig service_;
  bool service_seen_{false};
  LampStats stats_;
  bool have_frame_{false};
  bool link_ok_{false};
  bool request_pending_{false};
  uint32_t request_ms_{0};
  uint32_t last_recover_ms_{0};

  // Boot order and pacing (profile specific)
  uint32_t boot_ms_{0};
  core::Handshake handshake_;

  // H60B0 zones: last reported state, the prediction of the two-of-three rule for the last write
  core::Zones zones_;
  core::Zones zone_expect_;
  bool zone_expect_valid_{false};
  bool zone_refresh_pending_{false};
  uint32_t zone_refresh_ms_{0};
  int8_t zone_published_[3]{-1, -1, -1};
  switch_::Switch *zone_switch_[3]{nullptr, nullptr, nullptr};

  // Patched controller (E commands): nothing is sent until gate_ has seen an E3 answer
  core::PatchGate gate_;
  core::StreamPlanner planner_;
  core::H6072StreamPlanner h6072_planner_;
  core::BaudManager baud_;
  core::MicControl mic_;
  core::MotorState motor_;
  uint8_t power_budget_{0};
  uint32_t rf_seq_{0};
  uint32_t last_patch_ms_{0};
  uint32_t last_stream_warn_ms_{0};
  std::string last_patch_;

  // TX
  std::deque<core::Outgoing> tx_;
  size_t tx_bytes_{0};
  uint32_t last_tx_ms_{0};
  uint8_t tx_buf_[core::MAX_FRAME];
  bool razer_active_{false};
  uint32_t last_razer_ms_{0};

  // Network edges
  bool network_up_{false};
  bool network_seen_{false};

  // LAN API sockets
  std::unique_ptr<socket::Socket> scan_sock_;
  std::unique_ptr<socket::Socket> ctl_sock_;
  bool multicast_joined_{false};
  uint32_t lan_retry_ms_{0};
  uint8_t lan_buf_[core::LanParser::MAX_DOCUMENT + 1];

  // DDP receiver
  core::DdpReceiver ddp_;
  std::unique_ptr<socket::Socket> ddp_sock_;
  uint32_t ddp_retry_ms_{0};
  uint8_t ddp_buf_[core::DDP_MAX_DATAGRAM];

  // Publishing
  std::string last_version_;
  std::string last_stats_;
  std::string last_light_;
  std::string last_state_json_;
  uint32_t last_stats_ms_{0};

  FlashBackupServer flash_;
};

class FlashBackupButton : public button::Button, public Parented<LibreveeLamp> {
 protected:
  void press_action() override { this->parent_->start_flash_backup(); }
};

class RollbackToStockButton : public button::Button, public Parented<LibreveeLamp> {
 protected:
  void press_action() override { this->parent_->rollback_to_stock(); }
};

/// One of the three H60B0 lighting zones. The state shown is what the lamp reports, never a guess.
class ZoneSwitch : public switch_::Switch, public Parented<LibreveeLamp> {
 public:
  void set_zone(uint8_t zone) { this->zone_ = zone; }

 protected:
  void write_state(bool state) override { this->parent_->set_zone(this->zone_, state); }
  uint8_t zone_{0};
};

/// Microphone level reports from a patched controller. Off at every boot; never restored.
class MicrophoneSwitch : public switch_::Switch, public Parented<LibreveeLamp> {
 protected:
  void write_state(bool state) override { this->parent_->set_microphone(state); }
};

/// Segment blending (gradient) toggle (`33 A3 <0|1>`), verified on H6072 and H60B0 controllers.
class GradientSwitch : public switch_::Switch, public Parented<LibreveeLamp> {
 protected:
  void write_state(bool state) override { this->parent_->send_gradient(state); }
};

#ifdef USE_LIGHT
/// Native ESPHome RGB + colour-temperature light entity for standalone ESPHome users (no custom HA
/// integration required). Syncs two-way with controller reports (0xC1/0xC2/0xC3).
class LampLightOutput : public light::LightOutput, public Parented<LibreveeLamp> {
 public:
  light::LightTraits get_traits() override {
    auto traits = light::LightTraits();
    traits.set_supported_color_modes({light::ColorMode::RGB, light::ColorMode::COLOR_TEMPERATURE});
    const core::Profile *p = this->parent_->profile();
    uint16_t min_k = (p != nullptr && p->min_kelvin > 0) ? p->min_kelvin : 2000;
    uint16_t max_k = (p != nullptr && p->max_kelvin > min_k) ? p->max_kelvin : 9000;
    traits.set_min_mireds(1000000.0f / static_cast<float>(max_k));
    traits.set_max_mireds(1000000.0f / static_cast<float>(min_k));
    return traits;
  }

  void setup_state(light::LightState *state) override { this->parent_->set_light_state(state); }

  void write_state(light::LightState *state) override {
    bool on = false;
    state->current_values_as_binary(&on);
    if (!on) {
      this->parent_->send_turn(false);
      return;
    }
    this->parent_->send_turn(true);
    float br = state->current_values.get_brightness();
    int32_t bri_pct = static_cast<int32_t>(br * 100.0f + 0.5f);
    if (bri_pct < 1)
      bri_pct = 1;
    if (bri_pct > 100)
      bri_pct = 100;
    this->parent_->send_brightness(bri_pct);

    if (state->current_values.get_color_mode() == light::ColorMode::COLOR_TEMPERATURE) {
      float mireds = state->current_values.get_color_temperature();
      int32_t kelvin = mireds > 0.0f ? static_cast<int32_t>(1000000.0f / mireds + 0.5f) : 2700;
      const core::Profile *p = this->parent_->profile();
      if (p != nullptr) {
        if (kelvin < p->min_kelvin)
          kelvin = p->min_kelvin;
        if (kelvin > p->max_kelvin)
          kelvin = p->max_kelvin;
      }
      this->parent_->send_colorwc(0, 0, 0, kelvin);
    } else {
      float r = state->current_values.get_red();
      float g = state->current_values.get_green();
      float b = state->current_values.get_blue();
      int32_t ri = static_cast<int32_t>(r * 255.0f + 0.5f);
      int32_t gi = static_cast<int32_t>(g * 255.0f + 0.5f);
      int32_t bi = static_cast<int32_t>(b * 255.0f + 0.5f);
      if (ri == 0 && gi == 0 && bi == 0) {
        ri = 255;
        gi = 255;
        bi = 255;
      }
      this->parent_->send_colorwc(ri, gi, bi, 0);
    }
  }
};
#endif

template<typename... Ts> class TurnAction : public Action<Ts...>, public Parented<LibreveeLamp> {
 public:
  TEMPLATABLE_VALUE(bool, on)
  void play(const Ts &...x) override { this->parent_->send_turn(this->on_.value(x...)); }
};

template<typename... Ts> class BrightnessAction : public Action<Ts...>, public Parented<LibreveeLamp> {
 public:
  TEMPLATABLE_VALUE(int32_t, value)
  void play(const Ts &...x) override { this->parent_->send_brightness(this->value_.value(x...)); }
};

template<typename... Ts> class ColorWcAction : public Action<Ts...>, public Parented<LibreveeLamp> {
 public:
  TEMPLATABLE_VALUE(int32_t, r)
  TEMPLATABLE_VALUE(int32_t, g)
  TEMPLATABLE_VALUE(int32_t, b)
  TEMPLATABLE_VALUE(int32_t, kelvin)
  void play(const Ts &...x) override {
    this->parent_->send_colorwc(this->r_.value(x...), this->g_.value(x...), this->b_.value(x...),
                                this->kelvin_.value(x...));
  }
};

template<typename... Ts> class PtRealAction : public Action<Ts...>, public Parented<LibreveeLamp> {
 public:
  TEMPLATABLE_VALUE(std::vector<std::string>, commands)
  void play(const Ts &...x) override { this->parent_->send_pt_real(this->commands_.value(x...)); }
};

template<typename... Ts> class RazerAction : public Action<Ts...>, public Parented<LibreveeLamp> {
 public:
  TEMPLATABLE_VALUE(std::string, pt)
  void play(const Ts &...x) override { this->parent_->send_razer(this->pt_.value(x...)); }
};

template<typename... Ts> class RequestStateAction : public Action<Ts...>, public Parented<LibreveeLamp> {
 public:
  void play(const Ts &...x) override { this->parent_->request_state(); }
};

template<typename... Ts> class StreamAction : public Action<Ts...>, public Parented<LibreveeLamp> {
 public:
  TEMPLATABLE_VALUE(std::vector<int32_t>, ring)
  TEMPLATABLE_VALUE(int32_t, ripple_a)
  TEMPLATABLE_VALUE(int32_t, ripple_b)
  TEMPLATABLE_VALUE(int32_t, warm)
  TEMPLATABLE_VALUE(int32_t, cold)

  void play(const Ts &...x) override {
    this->parent_->stream_frame(this->ring_.value(x...), this->ripple_a_.value(x...), this->ripple_b_.value(x...),
                                this->warm_.value(x...), this->cold_.value(x...));
  }
};

template<typename... Ts> class StreamStopAction : public Action<Ts...>, public Parented<LibreveeLamp> {
 public:
  void play(const Ts &...x) override { this->parent_->stream_stop(); }
};

template<typename... Ts> class StreamH6072Action : public Action<Ts...>, public Parented<LibreveeLamp> {
 public:
  TEMPLATABLE_VALUE(std::string, pixels_b64)
  TEMPLATABLE_VALUE(int32_t, ww)
  TEMPLATABLE_VALUE(int32_t, cw)
  TEMPLATABLE_VALUE(int32_t, lease_ms)

  void play(const Ts &...x) override {
    this->parent_->stream_frame_h6072(this->pixels_b64_.value(x...), this->ww_.value(x...), this->cw_.value(x...),
                                      this->lease_ms_.value(x...));
  }
};

template<typename... Ts> class StreamH60B0Action : public Action<Ts...>, public Parented<LibreveeLamp> {
 public:
  TEMPLATABLE_VALUE(std::string, pixels_b64)
  TEMPLATABLE_VALUE(int32_t, ripple_r)
  TEMPLATABLE_VALUE(int32_t, ripple_g)
  TEMPLATABLE_VALUE(int32_t, ripple_b)
  TEMPLATABLE_VALUE(int32_t, ripple_ww)
  TEMPLATABLE_VALUE(int32_t, ripple_cw)
  TEMPLATABLE_VALUE(int32_t, bottom_ww)
  TEMPLATABLE_VALUE(int32_t, bottom_cw)
  TEMPLATABLE_VALUE(int32_t, lease_ms)

  void play(const Ts &...x) override {
    this->parent_->stream_frame_h60b0(this->pixels_b64_.value(x...), this->ripple_r_.value(x...),
                                      this->ripple_g_.value(x...), this->ripple_b_.value(x...),
                                      this->ripple_ww_.value(x...), this->ripple_cw_.value(x...),
                                      this->bottom_ww_.value(x...), this->bottom_cw_.value(x...),
                                      this->lease_ms_.value(x...));
  }
};

template<typename... Ts> class SetMotorAction : public Action<Ts...>, public Parented<LibreveeLamp> {
 public:
  TEMPLATABLE_VALUE(int32_t, mode)
  TEMPLATABLE_VALUE(int32_t, freq_hz)
  TEMPLATABLE_VALUE(int32_t, osc_period_s)

  void play(const Ts &...x) override {
    this->parent_->send_motor(this->mode_.value(x...), this->freq_hz_.value(x...), this->osc_period_s_.value(x...));
  }
};

template<typename... Ts> class SetPowerBudgetAction : public Action<Ts...>, public Parented<LibreveeLamp> {
 public:
  TEMPLATABLE_VALUE(int32_t, percent)

  void play(const Ts &...x) override { this->parent_->send_power_budget(this->percent_.value(x...)); }
};

}  // namespace librevee_lamp
}  // namespace esphome
