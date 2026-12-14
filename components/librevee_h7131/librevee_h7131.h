#pragma once

#include "esphome/core/component.h"
#include "esphome/core/defines.h"
#include "esphome/core/hal.h"
#include "esphome/components/uart/uart.h"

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

#include <cmath>
#include <cstdint>
#include <string>

namespace esphome {
namespace librevee_h7131 {

// Wire framing constants (verified against H7131 stock firmware 1.00.29)
static constexpr uint8_t FRAME_TX_HEAD = 0x55;
static constexpr uint8_t FRAME_RX_HEAD = 0xAA;
static constexpr uint8_t FRAME_TAG = 0x10;
static constexpr uint8_t MAX_PAYLOAD_LEN = 20;
static constexpr uint8_t TX_QUEUE_CAPACITY = 10;
static constexpr uint32_t RX_PARTIAL_TIMEOUT_MS = 10000;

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
static constexpr uint8_t CMD_WIFI_LED = 0xF3;        // 1B: Wi-Fi LED state (0..4)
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

// Valid temperature bounds (centi-°F)
static constexpr uint16_t TEMP_VALID_MIN_F100 = 1400;    // 14.00°F (-10°C)
static constexpr uint16_t TEMP_VALID_MAX_F100 = 11300;   // 113.00°F (+45°C)
static constexpr uint16_t TARGET_MIN_F100 = 4100;        // 41.00°F (5°C)
static constexpr uint16_t TARGET_MAX_F100 = 8600;        // 86.00°F (30°C)
static constexpr float TARGET_MIN_C = 5.0f;
static constexpr float TARGET_MAX_C = 30.0f;
static constexpr float DEFAULT_TARGET_C = 21.0f;

// Wi-Fi LED states for CMD_WIFI_LED (0xF3)
static constexpr uint8_t WIFI_LED_OFF = 0x00;
static constexpr uint8_t WIFI_LED_FAST_BLINK = 0x01;
static constexpr uint8_t WIFI_LED_SLOW_BLINK = 0x02;
static constexpr uint8_t WIFI_LED_SOLID_ON = 0x03;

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

 protected:
  climate::ClimateTraits traits() override;
  void control(const climate::ClimateCall &call) override;

  LibreveeH7131 *parent_{nullptr};
#ifdef USE_SENSOR
  sensor::Sensor *ext_temp_sensor_{nullptr};
#endif
  uint8_t last_manual_heat_mode_{MCU_MODE_MEDIUM};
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
class LibreveeH7131Event : public event::Event, public Component {
 public:
  void fire_pressed() { this->trigger("pressed"); }
};
#endif

class LibreveeH7131 : public Component, public uart::UARTDevice {
 public:
  void setup() override;
  void loop() override;
  void dump_config() override;
  float get_setup_priority() const override { return setup_priority::DATA; }

  // Configuration setters
  void set_status_interval_ms(uint32_t ms) { this->status_interval_ms_ = ms; }
  void set_heartbeat_interval_ms(uint32_t ms) { this->heartbeat_interval_ms_ = ms; }
  void set_wifi_led_sync(bool enabled) { this->wifi_led_sync_ = enabled; }
  void set_tx_spacing_ms(uint32_t ms) { this->tx_spacing_ms_ = ms; }
  void set_auto_response_profile(AutoResponseProfile profile) { this->auto_profile_ = profile; }
  void set_auto_hysteresis_c(float hysteresis) { this->auto_hysteresis_c_ = hysteresis; }
  void set_auto_stage_hold_ms(uint32_t ms) { this->auto_stage_hold_ms_ = ms; }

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
  bool set_display_sleep(bool on);
  bool set_auto_output(uint8_t output);
  bool set_target_temp_c(float temp_c, bool send_to_mcu = true);
  void set_restored_target_temp_c(float temp_c);

  // State getters
  bool is_mcu_connected() const { return this->mcu_connected_; }
  bool is_running() const { return this->appliance_running_; }
  uint8_t get_mode() const { return this->mcu_mode_; }
  uint8_t get_auto_output() const { return this->auto_output_; }
  bool is_oscillating() const { return this->oscillation_; }
  bool is_child_locked() const { return this->child_lock_; }
  bool is_display_sleep() const { return this->display_sleep_; }
  bool is_display_temporarily_awake() const { return this->display_temp_awake_; }
  uint16_t get_shutdown_timer() const { return this->shutdown_timer_min_; }
  uint16_t get_cutoff_remaining() const { return this->cutoff_remaining_min_; }
  uint8_t get_warnings_raw() const { return this->warnings_raw_; }
  bool is_control_inhibited() const { return this->control_inhibited_; }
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
  void poll_rx_(uint32_t now);
  void reset_rx_();
  void dispatch_frame_(uint8_t cmd, const uint8_t *payload, uint16_t len, uint32_t now);
  void parse_status_14_(const uint8_t *p);
  void update_wifi_led_(uint32_t now);
  void update_auto_controller_(uint32_t now);
  void publish_all_entities_();
  void publish_climate_();
  void publish_switches_();
  void publish_warnings_(uint8_t raw_flags);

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
  bool has_status_{false};
  uint8_t last_wifi_led_state_{0xFF};

  // Decoded MCU state
  bool appliance_running_{false};
  uint8_t mcu_mode_{MCU_MODE_MEDIUM};
  uint8_t auto_output_{0};
  bool oscillation_{false};
  bool child_lock_{false};
  bool display_sleep_{false};
  bool display_temp_awake_{false};
  uint16_t shutdown_timer_min_{0};
  uint16_t cutoff_remaining_min_{0};
  uint8_t warnings_raw_{0};
  bool control_inhibited_{false};
  bool last_light_btn_active_{false};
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
#endif
#ifdef USE_EVENT
  LibreveeH7131Event *panel_interaction_event_{nullptr};
  LibreveeH7131Event *light_button_event_{nullptr};
#endif
};

}  // namespace librevee_h7131
}  // namespace esphome
