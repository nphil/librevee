// Host-side stand-ins for the few ESPHome classes librevee_h7131 uses, so the real
// component source can be compiled and exercised on a PC (see sim_h7131.cpp).
#pragma once

#include <cmath>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <initializer_list>
#include <optional>
#include <string>
#include <vector>

#define USE_CLIMATE
#define USE_SWITCH
#define USE_NUMBER
#define USE_SENSOR
#define USE_BINARY_SENSOR
#define USE_TEXT_SENSOR
#define USE_EVENT
#define USE_API

#define ESP_LOGV(...) ::esphome::sim_log(__VA_ARGS__)
#define ESP_LOGD(...) ::esphome::sim_log(__VA_ARGS__)
#define ESP_LOGI(...) ::esphome::sim_log(__VA_ARGS__)
#define ESP_LOGW(...) ::esphome::sim_log(__VA_ARGS__)
#define ESP_LOGCONFIG(...) ::esphome::sim_log(__VA_ARGS__)
#define YESNO(b) ((b) ? "YES" : "NO")
#define LOG_CLIMATE(prefix, type, obj) (void) (obj)
#define LOG_SWITCH(prefix, type, obj) (void) (obj)
#define LOG_NUMBER(prefix, type, obj) (void) (obj)

namespace esphome {

extern uint32_t sim_now_ms;
inline uint32_t millis() { return sim_now_ms; }
inline void delay(uint32_t ms) { sim_now_ms += ms; }
inline void sim_log(const char * /*tag*/, const char * /*fmt*/, ...) {}

template<typename T> using optional = std::optional<T>;

namespace setup_priority {
constexpr float DATA = 600.0f;
}

class Component {
 public:
  virtual ~Component() = default;
  virtual void setup() {}
  virtual void loop() {}
  virtual void dump_config() {}
  virtual float get_setup_priority() const { return 0.0f; }
  virtual void on_shutdown() {}
};

namespace uart {
struct Written {
  uint32_t at;
  std::vector<uint8_t> bytes;
};

class UARTDevice {
 public:
  std::deque<uint8_t> rx;        // bytes waiting to be read (sent by the MCU)
  std::vector<Written> written;  // every write_array() call, with its time

  size_t available() { return this->rx.size(); }
  bool read_byte(uint8_t *data) {
    if (this->rx.empty()) {
      return false;
    }
    *data = this->rx.front();
    this->rx.pop_front();
    return true;
  }
  void write_array(const uint8_t *data, size_t len) {
    this->written.push_back({sim_now_ms, std::vector<uint8_t>(data, data + len)});
  }
  void flush() {}
};
}  // namespace uart

namespace sensor {
class Sensor {
 public:
  float state{NAN};
  bool has_state() const { return this->has_state_; }
  void publish_state(float value) {
    this->state = value;
    this->has_state_ = true;
    for (auto &cb : this->callbacks_) {
      cb(value);
    }
  }
  void add_on_state_callback(std::function<void(float)> cb) { this->callbacks_.push_back(std::move(cb)); }

 protected:
  bool has_state_{false};
  std::vector<std::function<void(float)>> callbacks_;
};
}  // namespace sensor

namespace binary_sensor {
class BinarySensor {
 public:
  bool state{false};
  void publish_state(bool value) { this->state = value; }
};
}  // namespace binary_sensor

namespace text_sensor {
class TextSensor {
 public:
  std::string state;
  void publish_state(const std::string &value) { this->state = value; }
};
}  // namespace text_sensor

namespace switch_ {
class Switch {
 public:
  virtual ~Switch() = default;
  bool state{false};
  void publish_state(bool value) { this->state = value; }

 protected:
  virtual void write_state(bool state) = 0;
};
}  // namespace switch_

namespace number {
class Number {
 public:
  virtual ~Number() = default;
  float state{NAN};
  void publish_state(float value) { this->state = value; }

 protected:
  virtual void control(float value) = 0;
};
}  // namespace number

namespace event {
class Event {
 public:
  std::vector<std::string> fired;
  void trigger(const std::string &type) { this->fired.push_back(type); }
};
}  // namespace event

namespace api {
class APIServer {
 public:
  bool connected{true};
  bool is_connected(bool /*state_subscription_only*/) const { return this->connected; }
};
extern APIServer *global_api_server;
}  // namespace api

namespace climate {
enum ClimateMode : uint8_t {
  CLIMATE_MODE_OFF,
  CLIMATE_MODE_HEAT_COOL,
  CLIMATE_MODE_HEAT,
  CLIMATE_MODE_FAN_ONLY,
};
enum ClimateAction : uint8_t {
  CLIMATE_ACTION_OFF,
  CLIMATE_ACTION_HEATING,
  CLIMATE_ACTION_IDLE,
  CLIMATE_ACTION_FAN,
};
enum ClimateFanMode : uint8_t { CLIMATE_FAN_AUTO, CLIMATE_FAN_LOW, CLIMATE_FAN_MEDIUM, CLIMATE_FAN_HIGH };
enum ClimateSwingMode : uint8_t { CLIMATE_SWING_OFF, CLIMATE_SWING_HORIZONTAL };
enum ClimateFeature : uint32_t { CLIMATE_SUPPORTS_CURRENT_TEMPERATURE = 1, CLIMATE_SUPPORTS_ACTION = 2 };

class ClimateTraits {
 public:
  void add_feature_flags(uint32_t) {}
  void set_visual_min_temperature(float) {}
  void set_visual_max_temperature(float) {}
  void set_visual_temperature_step(float) {}
  void set_supported_modes(std::initializer_list<ClimateMode>) {}
  void set_supported_fan_modes(std::initializer_list<ClimateFanMode>) {}
  void set_supported_swing_modes(std::initializer_list<ClimateSwingMode>) {}
};

class Climate;

class ClimateCall {
 public:
  explicit ClimateCall(Climate *parent) : parent_(parent) {}
  ClimateCall &set_mode(ClimateMode mode) {
    this->mode_ = mode;
    return *this;
  }
  ClimateCall &set_target_temperature(float target) {
    this->target_temperature_ = target;
    return *this;
  }
  ClimateCall &set_fan_mode(ClimateFanMode fan_mode) {
    this->fan_mode_ = fan_mode;
    return *this;
  }
  ClimateCall &set_swing_mode(ClimateSwingMode swing_mode) {
    this->swing_mode_ = swing_mode;
    return *this;
  }
  const optional<ClimateMode> &get_mode() const { return this->mode_; }
  const optional<float> &get_target_temperature() const { return this->target_temperature_; }
  const optional<ClimateFanMode> &get_fan_mode() const { return this->fan_mode_; }
  const optional<ClimateSwingMode> &get_swing_mode() const { return this->swing_mode_; }
  void perform();

 protected:
  Climate *parent_;
  optional<ClimateMode> mode_;
  optional<float> target_temperature_;
  optional<ClimateFanMode> fan_mode_;
  optional<ClimateSwingMode> swing_mode_;
};

struct ClimateDeviceRestoreState {
  float target_temperature;
};

class Climate {
 public:
  virtual ~Climate() = default;
  ClimateMode mode{CLIMATE_MODE_OFF};
  ClimateAction action{CLIMATE_ACTION_OFF};
  optional<ClimateFanMode> fan_mode;
  ClimateSwingMode swing_mode{CLIMATE_SWING_OFF};
  float current_temperature{NAN};
  float target_temperature{NAN};

  optional<ClimateDeviceRestoreState> restored;  // what restore_state_() returns
  void publish_state() {}
  ClimateCall make_call() { return ClimateCall(this); }

 protected:
  friend class ClimateCall;
  optional<ClimateDeviceRestoreState> restore_state_() { return this->restored; }
  virtual ClimateTraits traits() = 0;
  virtual void control(const ClimateCall &call) = 0;
};

inline void ClimateCall::perform() { this->parent_->control(*this); }
}  // namespace climate

}  // namespace esphome
