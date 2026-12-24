#pragma once

#include "esphome/core/component.h"
#include "esphome/core/defines.h"
#include "esphome/core/hal.h"
#include "esphome/components/uart/uart.h"

#include "night_light_core.h"
#include "flash_backup.h"

#ifdef USE_CLIMATE
#include "esphome/components/climate/climate.h"
#endif
#ifdef USE_SWITCH
#include "esphome/components/switch/switch.h"
#endif
#ifdef USE_NUMBER
#include "esphome/components/number/number.h"
#endif
#ifdef USE_SENSOR
#include "esphome/components/sensor/sensor.h"
#endif
#ifdef USE_BINARY_SENSOR
#include "esphome/components/binary_sensor/binary_sensor.h"
#endif
#ifdef USE_TEXT_SENSOR
#include "esphome/components/text_sensor/text_sensor.h"
#endif
#ifdef USE_EVENT
#include "esphome/components/event/event.h"
#endif
#ifdef USE_BUTTON
#include "esphome/components/button/button.h"
#endif
#ifdef USE_LIGHT
#include "esphome/components/light/light_state.h"
#endif
#ifdef USE_LIBRETINY
#include "esphome/components/socket/socket.h"
#endif

#include <cmath>
#include <cstdint>
#include <memory>
#include <string>

namespace esphome {
namespace librevee_h7131 {

// Wire framing constants (verified against H7131 stock firmware 1.00.29)
static constexpr uint8_t FRAME_TX_HEAD = 0x55;
static constexpr uint8_t FRAME_RX_HEAD = 0xAA;
static constexpr uint8_t FRAME_TAG = 0x10;
static constexpr uint8_t MAX_PAYLOAD_LEN = 20;
// One slot per command id (14) plus spare: frames are de-duplicated per command, so the
// queue can never overflow. Power OFF and "stop heating" do not use the queue at all.
static constexpr uint8_t TX_QUEUE_CAPACITY = 16;
static constexpr uint32_t RX_PARTIAL_TIMEOUT_MS = 10000;

// Power OFF is confirmed against the MCU's reports and repeated until it is
static constexpr uint32_t POWER_ON_CONFIRM_MS = 3000;  // an ON sent this recently may not show as running yet
static constexpr uint32_t OFF_VERIFY_MS = 1500;        // wait for a fresh status before trusting "already off"
static constexpr uint32_t OFF_CONFIRM_MS = 400;        // a "not running" report older than this cannot confirm an OFF
static constexpr uint32_t OFF_RETRY_MS = 1000;         // repeat interval for the first OFF_FAST_TRIES attempts
static constexpr uint32_t OFF_SLOW_RETRY_MS = 5000;    // repeat interval after that, up to OFF_MAX_TRIES
static constexpr uint8_t OFF_FAST_TRIES = 3;
static constexpr uint8_t OFF_MAX_TRIES = 6;
// A requested mode must be shown by a status frame that arrived after the mode frame;
// otherwise it is re-sent, this many times at most
static constexpr uint32_t MODE_SETTLE_MS = 150;
static constexpr uint32_t MODE_CONFIRM_MS = 800;
static constexpr uint8_t MODE_RETRIES = 3;
// The MCU ignores a mode frame that reaches it while it is still handling a power-on
// (about 0.2 s on the real heater), and the retry costs MODE_CONFIRM_MS. A mode frame is
// therefore held back until this long after the ON frame went out.
static constexpr uint32_t MODE_AFTER_ON_MS = 300;
static constexpr uint32_t AUTO_REQUEST_WINDOW_MS = 5000;  // an Auto request this recent may have taken effect

// UART command IDs
static constexpr uint8_t CMD_POWER = 0x01;           // 1B: 0=off, 1=on
static constexpr uint8_t CMD_MODE = 0x02;            // 1B: 1=Low, 2=Med, 3=High, 4=Fan, 5=Auto
static constexpr uint8_t CMD_SWING = 0x03;           // 1B: 0=off, 1=on
static constexpr uint8_t CMD_SHUTDOWN_TIMER = 0x04;  // 2B BE16: 0..1440 minutes
static constexpr uint8_t CMD_CHILD_LOCK = 0x05;      // 1B: 0=off, 1=on
static constexpr uint8_t CMD_DISPLAY_SLEEP = 0x07;   // 1B: 0=awake, 1=sleep
static constexpr uint8_t CMD_AUTO_OUTPUT = 0x09;     // 1B: 0=idle, 1=Low, 2=Med, 3=High
static constexpr uint8_t CMD_TARGET_TEMP = 0x15;     // 2B BE16: °F * 100 (4100..8600)
static constexpr uint8_t CMD_TEMP_POLL = 0x16;       // TX 0B, RX 2B BE16: °F * 100
static constexpr uint8_t CMD_HEARTBEAT = 0xF0;       // 1B: rolling heartbeat
static constexpr uint8_t CMD_STATUS_POLL = 0xF1;     // TX 0B, RX 14B status
static constexpr uint8_t CMD_STATUS_PUSH = 0xF2;     // RX 14B push, TX 0B ACK
static constexpr uint8_t CMD_WIFI_LED = 0xF3;        // 1B: Wi-Fi LED, 0=off, 1=blinking, 2=on
static constexpr uint8_t CMD_MCU_VERSION = 0xF7;     // TX 1B (0x01=SW), RX 4B [sub,maj,min,pat]

// H7131 MCU operating modes (CMD_MODE / F2[1])
static constexpr uint8_t MCU_MODE_LOW = 1;
static constexpr uint8_t MCU_MODE_MEDIUM = 2;
static constexpr uint8_t MCU_MODE_HIGH = 3;
static constexpr uint8_t MCU_MODE_FAN = 4;
static constexpr uint8_t MCU_MODE_AUTO = 5;

// F2[3] function bitfield
static constexpr uint8_t FUNC_DISPLAY_TEMP_AWAKE = 0x10;
static constexpr uint8_t FUNC_DISPLAY_SLEEP = 0x20;
static constexpr uint8_t FUNC_OSCILLATION = 0x40;
static constexpr uint8_t FUNC_CHILD_LOCK = 0x80;

// F2[13] warning & panel interaction bitfield
static constexpr uint8_t WARN_OVERHEAT = 0x01;
static constexpr uint8_t WARN_AUTO_SHUTDOWN_24H = 0x02;  // Does NOT inhibit user restart
static constexpr uint8_t WARN_TIP_OVER = 0x04;
static constexpr uint8_t WARN_SENSOR_FAULT = 0x08;
static constexpr uint8_t WARN_SAFETY_GUARD = 0x10;
static constexpr uint8_t WARN_PANEL_INTERACTION = 0x80;  // Event, NOT a fault
static constexpr uint8_t WARN_INHIBIT_MASK =
    WARN_OVERHEAT | WARN_TIP_OVER | WARN_SENSOR_FAULT | WARN_SAFETY_GUARD;  // 0x1D
// Faults that also switch the heater off; it stays off until someone turns it on again.
static constexpr uint8_t WARN_SHUTDOWN_MASK = WARN_OVERHEAT | WARN_TIP_OVER;

// Valid temperature bounds (centi-°F)
static constexpr uint16_t TEMP_VALID_MIN_F100 = 1400;    // 14.00°F (-10°C)
static constexpr uint16_t TEMP_VALID_MAX_F100 = 11300;   // 113.00°F (+45°C)
static constexpr uint16_t TARGET_MIN_F100 = 4100;        // 41.00°F (5°C)
static constexpr uint16_t TARGET_MAX_F100 = 8600;        // 86.00°F (30°C)
static constexpr float TARGET_MIN_C = 5.0f;
static constexpr float TARGET_MAX_C = 30.0f;
static constexpr float DEFAULT_TARGET_C = 21.0f;
// Auto never heats while the heater's own sensor reads this far above the target,
// whatever an external room sensor says (wrong or misplaced sensor).
static constexpr float AUTO_ONBOARD_OVERSHOOT_C = 8.0f;
// An external room sensor that has not reported once while it kept asking for heat for this
// long is frozen and is ignored until it reports again.
static constexpr uint32_t EXT_SENSOR_FROZEN_MS = 30 * 60 * 1000;
// Low, Medium and High have no thermostat of their own. Once Home Assistant has been gone for
// this long, they hand over to Auto; see service_unwatched_heat_().
static constexpr uint32_t UNWATCHED_HEAT_MS = 10 * 60 * 1000;

// Wi-Fi LED states for CMD_WIFI_LED (0xF3). The stock firmware refuses to send anything else.
static constexpr uint8_t WIFI_LED_OFF = 0x00;
static constexpr uint8_t WIFI_LED_BLINK = 0x01;
static constexpr uint8_t WIFI_LED_ON = 0x02;
// The MCU does not answer this frame, so it is repeated in case one got lost.
static constexpr uint32_t WIFI_LED_REFRESH_MS = 30 * 1000;
// Home Assistant was connected and has been gone this long: a connection fault, the LED blinks.
static constexpr uint32_t WIFI_LED_HA_LOST_MS = 60 * 1000;

// The MCU reports a key press with one F2 frame, at most one every ~220 ms, and neither a held key
// nor its release. Light button presses closer together than this count as double or triple presses.
static constexpr uint32_t MULTI_PRESS_MS = 700;
// Key reports this soon after night mode began still belong to the presses that started it.
static constexpr uint32_t NIGHT_MODE_GUARD_MS = 1000;

enum AutoResponseProfile : uint8_t {
  AUTO_PROFILE_GENTLE = 0,
  AUTO_PROFILE_BALANCED = 1,
  AUTO_PROFILE_FAST = 2,
};

struct TxFrame {
  uint8_t cmd{0};
  uint8_t len{0};
  uint8_t data[MAX_PAYLOAD_LEN]{};
};

class LibreveeH7131;

#ifdef USE_CLIMATE
class LibreveeH7131Climate : public climate::Climate, public Component {
 public:
  void set_parent(LibreveeH7131 *parent) { this->parent_ = parent; }
#ifdef USE_SENSOR
  void set_external_temperature_sensor(sensor::Sensor *sensor) { this->ext_temp_sensor_ = sensor; }
#endif
  void setup() override;
  void dump_config() override;
  float get_setup_priority() const override { return setup_priority::DATA; }

  float get_effective_temperature_c() const;
  float get_restored_target_c() const { return this->target_temperature; }
  void sync_from_hub();
#ifdef USE_SENSOR
  void check_external_sensor(uint32_t now, uint32_t asking_ms);
#endif

 protected:
  climate::ClimateTraits traits() override;
  void control(const climate::ClimateCall &call) override;

  LibreveeH7131 *parent_{nullptr};
#ifdef USE_SENSOR
  sensor::Sensor *ext_temp_sensor_{nullptr};
  uint32_t ext_temp_rx_ms_{0};
  mutable bool ext_frozen_{false};  // ignored until it publishes a new value
#endif
  uint8_t last_manual_heat_mode_{MCU_MODE_MEDIUM};
  bool target_dirty_{false};  // control() changed the target: tell Home Assistant even if nothing else moved
};
#endif

#ifdef USE_SWITCH
enum SwitchKind : uint8_t {
  SWITCH_CHILD_LOCK = 0,
  SWITCH_DISPLAY_SLEEP = 1,
  SWITCH_OSCILLATION = 2,
};

class LibreveeH7131Switch : public switch_::Switch, public Component {
 public:
  void set_parent(LibreveeH7131 *parent) { this->parent_ = parent; }
  void set_kind(SwitchKind kind) { this->kind_ = kind; }
  void dump_config() override;

 protected:
  void write_state(bool state) override;

  LibreveeH7131 *parent_{nullptr};
  SwitchKind kind_{SWITCH_CHILD_LOCK};
};
#endif

#ifdef USE_NUMBER
class LibreveeH7131ShutdownTimerNumber : public number::Number, public Component {
 public:
  void set_parent(LibreveeH7131 *parent) { this->parent_ = parent; }
  void dump_config() override;

 protected:
  void control(float value) override;

  LibreveeH7131 *parent_{nullptr};
};
#endif

#ifdef USE_EVENT
class LibreveeH7131Event : public event::Event, public Component {};
#endif

#ifdef USE_BUTTON
class LibreveeH7131FlashBackupButton : public button::Button, public Component {
 public:
  void set_parent(LibreveeH7131 *parent) { this->parent_ = parent; }
  void dump_config() override;

 protected:
  void press_action() override;

  LibreveeH7131 *parent_{nullptr};
};
#endif

class LibreveeH7131 : public Component, public uart::UARTDevice {
 public:
  void setup() override;
  void loop() override;
  void dump_config() override;
  float get_setup_priority() const override { return setup_priority::DATA; }

  void on_shutdown() override;

  // Configuration setters
  void set_status_interval_ms(uint32_t ms) { this->status_interval_ms_ = ms; }
  void set_heartbeat_interval_ms(uint32_t ms) { this->heartbeat_interval_ms_ = ms; }
  void set_wifi_led_sync(bool enabled) { this->wifi_led_sync_ = enabled; }
  void set_tx_spacing_ms(uint32_t ms) { this->tx_spacing_ms_ = ms; }
  void set_auto_response_profile(AutoResponseProfile profile) { this->auto_profile_ = profile; }
  void set_auto_hysteresis_c(float hysteresis) { this->auto_hysteresis_c_ = hysteresis; }
  void set_auto_stage_hold_ms(uint32_t ms) { this->auto_stage_hold_ms_ = ms; }
#ifdef USE_LIGHT
  void set_night_light(light::LightState *light) { this->night_light_ = light; }
#endif
  // rgb 0 keeps the current colour, effect nullptr means a plain colour.
  void add_light_button_look(uint32_t rgb, const char *effect) { this->light_looks_.push_back({rgb, effect}); }
  void set_ddp_enabled(bool enabled) { this->ddp_enabled_ = enabled; }
  void set_ddp_port(uint16_t port) { this->ddp_port_ = port; }
  void set_ddp_lease_ms(uint32_t ms) { this->ddp_.set_lease_ms(ms); }
  void configure_flash_backup(const std::string &token, uint16_t port, uint32_t window_ms);
  void start_flash_backup();

  // Entity registration
#ifdef USE_CLIMATE
  void set_climate(LibreveeH7131Climate *climate) { this->climate_ = climate; }
#endif
#ifdef USE_SWITCH
  void set_child_lock_switch(LibreveeH7131Switch *sw) { this->child_lock_switch_ = sw; }
  void set_display_sleep_switch(LibreveeH7131Switch *sw) { this->display_sleep_switch_ = sw; }
  void set_oscillation_switch(LibreveeH7131Switch *sw) { this->oscillation_switch_ = sw; }
#endif
#ifdef USE_NUMBER
  void set_shutdown_timer_number(LibreveeH7131ShutdownTimerNumber *num) {
    this->shutdown_timer_number_ = num;
  }
#endif
#ifdef USE_SENSOR
  void set_temperature_sensor(sensor::Sensor *s) { this->temperature_sensor_ = s; }
  void set_cutoff_remaining_sensor(sensor::Sensor *s) { this->cutoff_remaining_sensor_ = s; }
  void set_warnings_raw_sensor(sensor::Sensor *s) { this->warnings_raw_sensor_ = s; }
#endif
#ifdef USE_BINARY_SENSOR
  void set_mcu_connected_binary_sensor(binary_sensor::BinarySensor *bs) {
    this->mcu_connected_bs_ = bs;
  }
  void set_appliance_running_binary_sensor(binary_sensor::BinarySensor *bs) {
    this->appliance_running_bs_ = bs;
  }
  void set_display_temporarily_awake_binary_sensor(binary_sensor::BinarySensor *bs) {
    this->display_temp_awake_bs_ = bs;
  }
  void set_overheat_binary_sensor(binary_sensor::BinarySensor *bs) { this->overheat_bs_ = bs; }
  void set_tip_over_binary_sensor(binary_sensor::BinarySensor *bs) { this->tip_over_bs_ = bs; }
  void set_sensor_fault_binary_sensor(binary_sensor::BinarySensor *bs) {
    this->sensor_fault_bs_ = bs;
  }
  void set_auto_shutdown_24h_binary_sensor(binary_sensor::BinarySensor *bs) {
    this->auto_shutdown_24h_bs_ = bs;
  }
  void set_safety_guard_flag_binary_sensor(binary_sensor::BinarySensor *bs) {
    this->safety_guard_bs_ = bs;
  }
  void set_control_inhibited_binary_sensor(binary_sensor::BinarySensor *bs) {
    this->control_inhibited_bs_ = bs;
  }
#endif
#ifdef USE_TEXT_SENSOR
  void set_mcu_firmware_version_text_sensor(text_sensor::TextSensor *ts) {
    this->mcu_fw_version_ts_ = ts;
  }
  void set_flash_backup_status_text_sensor(text_sensor::TextSensor *ts) {
    this->flash_backup_status_ts_ = ts;
  }
  void set_night_light_custom_text_sensor(text_sensor::TextSensor *ts) {
    this->night_light_custom_ts_ = ts;
  }
#endif
#ifdef USE_EVENT
  void set_panel_interaction_event(LibreveeH7131Event *ev) { this->panel_interaction_event_ = ev; }
  void set_light_button_event(LibreveeH7131Event *ev) { this->light_button_event_ = ev; }
#endif

  // High-level control API (enforces MCU safety rules)
  bool set_power(bool on);
  bool set_mode(uint8_t mode);
  bool set_oscillation(bool on);
  bool set_shutdown_timer(uint16_t minutes);
  bool set_child_lock(bool on);
  // Night mode: the MCU darkens the panel (all but its red power LED) and we darken the Wi-Fi LED
  // and the night light. Any key press ends it.
  bool set_display_sleep(bool on);
  bool set_target_temp_c(float temp_c, bool send_to_mcu = true);
  void set_restored_target_temp_c(float temp_c);

  // Night light custom effect engine & heater glow (independent of MCU UART)
  bool set_night_light_custom(const std::string &motion, int speed, const std::string &colors);
  const std::string &get_night_light_custom_spec() const { return this->night_light_custom_.spec_string(); }
  void apply_night_light_custom(uint32_t now_ms);
  void apply_heater_glow(uint32_t now_ms);

  // State getters
  bool is_mcu_connected() const { return this->mcu_connected_; }
  bool is_running() const { return this->appliance_running_; }
  uint8_t get_mode() const { return this->mcu_mode_; }
  uint8_t get_auto_output() const { return this->auto_output_; }
  // True when turning on needs a power frame (off, or an OFF is still being delivered).
  bool needs_power_on() const { return !this->appliance_running_ || this->off_pending_; }
  bool is_oscillating() const { return this->oscillation_; }
  bool is_child_locked() const { return this->child_lock_; }
  bool is_display_sleep() const { return this->display_sleep_; }
  bool is_display_temporarily_awake() const { return this->display_temp_awake_; }
  uint16_t get_shutdown_timer() const { return this->shutdown_timer_min_; }
  uint16_t get_cutoff_remaining() const { return this->cutoff_remaining_min_; }
  uint8_t get_warnings_raw() const { return this->warnings_raw_; }
  bool is_control_inhibited() const { return this->control_inhibited_; }
  // Heat may only be commanded on a fresh status frame that shows no safety fault.
  bool is_heating_allowed() const { return this->has_status_ && !this->control_inhibited_; }
  float get_onboard_temp_c() const { return this->onboard_temp_c_; }
  float get_target_temp_c() const { return this->target_temp_c_; }

  // Utility conversions
  static float centi_f_to_c(uint16_t raw_f100);
  static uint16_t c_to_centi_f(float temp_c);
  static uint8_t calc_checksum(const uint8_t *buf, size_t len);

 protected:
  enum RxState : uint8_t {
    RX_WAIT_AA = 0,
    RX_WAIT_10,
    RX_READ_CMD,
    RX_READ_LEN_HI,
    RX_READ_LEN_LO,
    RX_READ_PAYLOAD,
    RX_READ_CHK,
  };

  void enqueue_frame_(uint8_t cmd, const uint8_t *payload, uint8_t len, bool dedupe = true);
  void flush_tx_queue_(uint32_t now);
  // Which queued frame goes next: the first command that may go now, else the first routine
  // frame (heartbeat, polls, version, Wi-Fi LED). Returns false when nothing may go yet.
  bool tx_pick_(uint32_t now, uint8_t *pos) const;
  TxFrame tx_take_(uint8_t pos);
  void write_frame_(uint8_t cmd, const uint8_t *payload, uint8_t len);
  void drop_queued_(uint8_t cmd);
  uint32_t mcu_timeout_ms_() const;
  void poll_rx_(uint32_t now);
  bool read_rx_byte_(uint8_t *byte);
  void reset_rx_();
  void dispatch_frame_(uint8_t cmd, const uint8_t *payload, uint16_t len, uint32_t now);
  void parse_status_14_(const uint8_t *p, uint32_t now);
  void service_off_(uint32_t now);
  void on_power_report_(bool running, bool echo, uint32_t now);
  void service_mode_(uint32_t now);
  void service_unwatched_heat_(uint32_t now);
  void cancel_mode_retries_();
  void send_off_now_(uint32_t now);
  void send_idle_now_(uint32_t now);
  bool power_on_recent_(uint32_t now);
  bool auto_heat_permitted_() const;
  float auto_room_temp_c_() const;
  uint8_t auto_stage_for_(float delta) const;
  void update_wifi_led_(uint32_t now);
  bool connection_ok_(uint32_t now);
  void on_key_press_(bool light_key, uint32_t now);
  void next_light_look_();
  void on_display_sleep_report_(bool sleeping, uint32_t now);
  void update_auto_controller_(uint32_t now);
  void publish_all_entities_();
  void publish_climate_();
  void publish_switches_();
  void publish_warnings_(uint8_t raw_flags);
  void apply_night_light_rgb_(float r, float g, float b, float bri_scale);
  void ddp_loop_(uint32_t now);
  void ddp_handle_push_();
  void ddp_end_stream_();
  void ddp_shutdown_();
  void on_night_light_user_update_();
#ifdef USE_LIBRETINY
  bool ddp_open_socket_();
  void ddp_service_(uint32_t now);
#endif

  // Configuration
  uint32_t status_interval_ms_{5000};
  uint32_t heartbeat_interval_ms_{1000};
  uint32_t tx_spacing_ms_{150};
  bool wifi_led_sync_{true};
  AutoResponseProfile auto_profile_{AUTO_PROFILE_BALANCED};
  float auto_hysteresis_c_{0.5f};
  uint32_t auto_stage_hold_ms_{30000};

  // RX parser state
  RxState rx_state_{RX_WAIT_AA};
  uint8_t rx_cmd_{0};
  uint16_t rx_len_{0};
  uint16_t rx_idx_{0};
  uint8_t rx_buf_[MAX_PAYLOAD_LEN + 6]{};
  uint32_t rx_last_byte_ms_{0};

  // TX ring buffer
  TxFrame tx_queue_[TX_QUEUE_CAPACITY]{};
  uint8_t tx_head_{0};
  uint8_t tx_tail_{0};
  uint8_t tx_count_{0};
  uint32_t last_tx_ms_{0};

  // Safety intents (confirmed against MCU reports, never fire-and-forget)
  bool off_pending_{false};        // a power OFF was requested and is not confirmed yet
  bool off_tx_due_{false};         // send 01 00 in the next TX slot, ahead of the queue
  bool off_poll_sent_{false};      // the verification poll for the request / last OFF was queued
  bool off_poll_txd_{false};       // ... and went out on the wire (older unread frames were discarded)
  bool off_seems_done_{false};     // "not running" was reported, but an ON sent moments ago may still take effect
  uint8_t off_tx_count_{0};        // OFF frames sent for the pending request
  uint32_t off_ref_ms_{0};         // time of the request, then of the last OFF frame
  bool power_on_unconfirmed_{false};
  uint32_t power_on_sent_ms_{0};
  bool power_on_ever_sent_{false};  // power_on_sent_ms_ is the time of a real ON frame
  bool idle_tx_due_{false};        // send 09 00 in the next TX slot, ahead of the queue
  bool poll_tx_due_{false};        // send a verification status poll right after those
  uint8_t gear_cmd_{0};            // Auto heat gear the controller wants (auto_output_ = MCU-reported)
  uint8_t gear_last_tx_{0};        // last Auto gear that went out on the wire
  uint8_t mode_want_{MCU_MODE_MEDIUM};
  uint8_t mode_tries_{0};
  bool mode_tx_queued_{false};
  bool mode_retry_queued_{false};  // the queued mode frame is a repeat, not the request itself
  bool mode_status_seen_{false};   // a status arrived after the last mode frame went out
  uint32_t mode_sent_ms_{0};

  // Timers & protocol state
  uint32_t last_heartbeat_ms_{0};
  uint32_t last_status_poll_ms_{0};
  uint32_t last_rx_valid_ms_{0};
  uint32_t last_ver_query_ms_{0};
  uint32_t last_auto_eval_ms_{0};
  uint32_t last_stage_change_ms_{0};
  uint8_t heartbeat_seq_{0};
  bool heartbeat_sent_first_{false};
  bool mcu_connected_{false};
  bool mcu_version_received_{false};
  bool has_status_{false};  // a status frame (F1/F2) arrived within the MCU timeout
  uint32_t last_status_rx_ms_{0};
  uint32_t last_blind_idle_ms_{0};
  uint32_t onboard_temp_rx_ms_{0};
  uint32_t heat_asked_since_ms_{0};
  uint32_t watched_ms_{0};        // when Home Assistant was last connected
  uint8_t watched_level_{0xFF};   // fixed heat level running then (0: none, 0xFF: not known yet)
  uint8_t last_wifi_led_state_{0xFF};
  uint32_t last_wifi_led_ms_{0};
  bool ha_seen_{false};           // Home Assistant was connected at least once since the start
  uint32_t ha_seen_ms_{0};        // ... and this is when it last was
  uint8_t light_presses_{0};      // light button presses in the current series
  uint32_t light_press_ms_{0};

  // Decoded MCU state
  bool appliance_running_{false};
  uint8_t mcu_mode_{MCU_MODE_MEDIUM};
  uint8_t auto_output_{0};
  bool oscillation_{false};
  bool child_lock_{false};
  bool display_sleep_{false};
  bool display_sleep_known_{false};
  uint32_t display_sleep_since_ms_{0};
  bool display_temp_awake_{false};
  uint16_t shutdown_timer_min_{0};
  uint16_t cutoff_remaining_min_{0};
  uint8_t warnings_raw_{0};
  bool control_inhibited_{false};
  float onboard_temp_c_{NAN};
  float target_temp_c_{DEFAULT_TARGET_C};
  std::string mcu_fw_version_{};

  // Registered child entities
#ifdef USE_CLIMATE
  LibreveeH7131Climate *climate_{nullptr};
#endif
#ifdef USE_SWITCH
  LibreveeH7131Switch *child_lock_switch_{nullptr};
  LibreveeH7131Switch *display_sleep_switch_{nullptr};
  LibreveeH7131Switch *oscillation_switch_{nullptr};
#endif
#ifdef USE_NUMBER
  LibreveeH7131ShutdownTimerNumber *shutdown_timer_number_{nullptr};
#endif
#ifdef USE_SENSOR
  sensor::Sensor *temperature_sensor_{nullptr};
  sensor::Sensor *cutoff_remaining_sensor_{nullptr};
  sensor::Sensor *warnings_raw_sensor_{nullptr};
#endif
#ifdef USE_BINARY_SENSOR
  binary_sensor::BinarySensor *mcu_connected_bs_{nullptr};
  binary_sensor::BinarySensor *appliance_running_bs_{nullptr};
  binary_sensor::BinarySensor *display_temp_awake_bs_{nullptr};
  binary_sensor::BinarySensor *overheat_bs_{nullptr};
  binary_sensor::BinarySensor *tip_over_bs_{nullptr};
  binary_sensor::BinarySensor *sensor_fault_bs_{nullptr};
  binary_sensor::BinarySensor *auto_shutdown_24h_bs_{nullptr};
  binary_sensor::BinarySensor *safety_guard_bs_{nullptr};
  binary_sensor::BinarySensor *control_inhibited_bs_{nullptr};
#endif
#ifdef USE_TEXT_SENSOR
  text_sensor::TextSensor *mcu_fw_version_ts_{nullptr};
  text_sensor::TextSensor *flash_backup_status_ts_{nullptr};
  text_sensor::TextSensor *night_light_custom_ts_{nullptr};
#endif
#ifdef USE_EVENT
  LibreveeH7131Event *panel_interaction_event_{nullptr};
  LibreveeH7131Event *light_button_event_{nullptr};
#endif
#ifdef USE_LIGHT
  light::LightState *night_light_{nullptr};
#endif

  // Night light custom engine & DDP receiver (never touches MCU UART)
  NightLightCustomEngine night_light_custom_;
  bool ddp_enabled_{false};
  uint16_t ddp_port_{DDP_PORT_DEFAULT};
  NightLightDdpReceiver ddp_;

  // Light button: what a double press steps through, and the light as it was before a series of presses
  struct LightLook {
    uint32_t rgb;
    const char *effect;
  };
  std::vector<LightLook> light_looks_;
  size_t light_look_{SIZE_MAX};  // the last one shown; one before the first
#ifdef USE_LIGHT
  struct NightLightState {
    light::LightColorValues values;
    uint32_t effect{0};
  };
  NightLightState night_light_state_() const {
    return {this->night_light_->remote_values, this->night_light_->get_current_effect_index()};
  }
  NightLightState light_before_press_{};
  uint32_t night_mode_effect_{0};   // night mode switched the night light off while this effect ran ...
  bool night_mode_resume_{false};   // ... and switches it on again when it ends
#endif

  struct DdpLightSnapshot {
    bool valid{false};
    bool was_on{false};
    float r{1.0f};
    float g{1.0f};
    float b{1.0f};
    float brightness{1.0f};
    float color_brightness{1.0f};
    std::string effect_name;
  } ddp_snapshot_;
  bool ddp_writing_{false};
  bool ddp_user_override_{false};
#ifdef USE_LIGHT
  class DdpLightListener : public light::LightRemoteValuesListener {
   public:
    explicit DdpLightListener(LibreveeH7131 *parent) : parent_(parent) {}
    void on_light_remote_values_update() override { this->parent_->on_night_light_user_update_(); }

   private:
    LibreveeH7131 *parent_;
  };
  DdpLightListener ddp_light_listener_{this};
  bool ddp_listener_registered_{false};
#endif
#ifdef USE_LIBRETINY
  static constexpr size_t DDP_RX_BUF_SIZE = 512;
  std::unique_ptr<socket::Socket> ddp_sock_;
  uint32_t ddp_retry_ms_{0};
  uint8_t ddp_buf_[DDP_RX_BUF_SIZE]{};
#endif
#if defined(USE_LIBRETINY) && defined(USE_LIBREVEE_H7131_FLASH_BACKUP)
  FlashBackupServer flash_backup_;
#endif
};

}  // namespace librevee_h7131
}  // namespace esphome
