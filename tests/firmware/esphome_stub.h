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

#ifndef LT_SERIAL_BUFFER_SIZE
#define LT_SERIAL_BUFFER_SIZE 256  // LibreTiny's default (lt_config.h); the YAML build flag raises it
#endif

class UARTDevice;
inline std::vector<UARTDevice *> sim_uarts;  // every UART, so a lock release can let a pending RX interrupt run
inline int sim_irq_mask_depth = 0;           // > 0: interrupts are masked (an InterruptLock is held)
inline uint32_t sim_interrupt_locks = 0;     // how many InterruptLocks were taken

// The RX side of LibreTiny's Serial0, as the real driver does it: an RX interrupt stores
// bytes into a RingBufferN (Arduino API) that the main loop drains with available() and
// read_byte(). The ring's element count is a plain volatile int that the interrupt
// increments and the reader decrements without any lock, exactly like RingBufferN:
// read_char() does `_numElems--` (load, subtract, store) and an interrupt that lands
// between the load and the store loses its increment.
class UARTDevice {
 public:
  std::vector<Written> written;  // every write_array() call, with its time
  uint32_t rx_dropped{0};        // bytes the interrupt had to throw away because the ring was full
  uint32_t rx_races{0};          // times an RX interrupt landed inside an unlocked read
  uint32_t race_every{0};        // test hook: every Nth read has an RX interrupt land inside its window

  UARTDevice() { sim_uarts.push_back(this); }
  UARTDevice(const UARTDevice &) = delete;
  UARTDevice &operator=(const UARTDevice &) = delete;
  virtual ~UARTDevice() {
    for (size_t i = 0; i < sim_uarts.size(); i++) {
      if (sim_uarts[i] == this) {
        sim_uarts.erase(sim_uarts.begin() + static_cast<long>(i));
        break;
      }
    }
  }

  // The MCU puts bytes on the wire. `start_ms` is when the first one starts; with `paced`
  // they follow each other at 9600 baud (10 bits per byte), queued behind earlier bytes.
  // Unpaced bytes (the default for most scenarios) arrive all at once at `start_ms`.
  void wire_in(const std::vector<uint8_t> &bytes, uint32_t start_ms, bool paced = false) {
    WireTime at{start_ms, 0};
    if (paced && this->wire_end_valid_ && this->wire_end_.after(at)) {
      at = this->wire_end_;
    }
    for (uint8_t b : bytes) {
      this->wire_.push_back({at, b});
      if (paced) {
        at.add_us(1042);
      }
    }
    if (paced) {
      this->wire_end_ = at;
      this->wire_end_valid_ = true;
    }
  }

  // The RX interrupt: every byte whose time has come goes into the ring (or is lost if full).
  void deliver_due() {
    const WireTime now{sim_now_ms, 0};
    while (!this->wire_.empty() && !this->wire_.front().at.after(now)) {
      this->store_char_(this->wire_.front().b);
      this->wire_.pop_front();
    }
  }

  size_t available() {
    this->deliver_due_unmasked_();
    return static_cast<size_t>(this->num_);
  }
  bool read_byte(uint8_t *data) {
    this->deliver_due_unmasked_();
    if (this->num_ == 0) {
      return false;
    }
    const uint8_t value = this->ring_[this->tail_];
    this->tail_ = (this->tail_ + 1) % LT_SERIAL_BUFFER_SIZE;
    const int n = this->num_;  // _numElems-- : load ...
    this->irq_window_();       // ... an RX interrupt may land here ...
    this->num_ = n - 1;        // ... store
    *data = value;
    return true;
  }
  void write_array(const uint8_t *data, size_t len) {
    this->written.push_back({sim_now_ms, std::vector<uint8_t>(data, data + len)});
  }
  void flush() {}

  size_t wire_bytes_pending() const { return this->wire_.size(); }
  // Run the interrupt work that was held back while an InterruptLock was held.
  void run_deferred_irq() {
    if (this->irq_deferred_) {
      this->irq_deferred_ = false;
      this->take_one_from_wire_();
    }
  }

 protected:
  // Millisecond clock plus microsecond remainder; compared modulo 2^32 ms like millis() itself.
  struct WireTime {
    uint32_t ms;
    uint32_t us;  // 0..999
    bool after(const WireTime &o) const {
      return static_cast<int32_t>(this->ms - o.ms) > 0 || (this->ms == o.ms && this->us > o.us);
    }
    void add_us(uint32_t d) {
      this->us += d;
      this->ms += this->us / 1000;
      this->us %= 1000;
    }
  };
  struct WireByte {
    WireTime at;
    uint8_t b;
  };
  void deliver_due_unmasked_() {
    if (sim_irq_mask_depth == 0) {
      this->deliver_due();
    }
  }
  void store_char_(uint8_t c) {
    if (this->num_ == LT_SERIAL_BUFFER_SIZE) {
      this->rx_dropped++;  // RingBufferN::store_char drops the NEW byte when full
      return;
    }
    this->ring_[this->head_] = c;
    this->head_ = (this->head_ + 1) % LT_SERIAL_BUFFER_SIZE;
    const int n = this->num_;  // _numElems++ (atomic only because the interrupt cannot be interrupted)
    this->num_ = n + 1;
  }
  void take_one_from_wire_() {
    if (!this->wire_.empty()) {
      this->store_char_(this->wire_.front().b);
      this->wire_.pop_front();
    }
  }
  void irq_window_() {
    if (this->race_every == 0 || ++this->reads_ % this->race_every != 0 || this->wire_.empty()) {
      return;
    }
    if (sim_irq_mask_depth > 0) {
      this->irq_deferred_ = true;  // masked: the interrupt stays pending until the lock is released
    } else {
      this->rx_races++;
      this->take_one_from_wire_();
    }
  }

  uint8_t ring_[LT_SERIAL_BUFFER_SIZE]{};
  int head_{0};
  int tail_{0};
  volatile int num_{0};
  std::deque<WireByte> wire_;
  WireTime wire_end_{0, 0};
  bool wire_end_valid_{false};
  uint32_t reads_{0};
  bool irq_deferred_{false};
};
}  // namespace uart

// esphome/core/helpers.h: masks interrupts while held. Without it (SIM_IGNORE_INTERRUPT_LOCK,
// used by the test that proves the scenarios have teeth) it does nothing.
class InterruptLock {
 public:
  InterruptLock() {
#ifndef SIM_IGNORE_INTERRUPT_LOCK
    for (uart::UARTDevice *u : uart::sim_uarts) {
      u->deliver_due();  // whatever came in before the lock was taken has been stored already
    }
    uart::sim_irq_mask_depth++;
    uart::sim_interrupt_locks++;
#endif
  }
  ~InterruptLock() {
#ifndef SIM_IGNORE_INTERRUPT_LOCK
    if (--uart::sim_irq_mask_depth == 0) {
      for (uart::UARTDevice *u : uart::sim_uarts) {
        u->run_deferred_irq();
      }
    }
#endif
  }
  InterruptLock(const InterruptLock &) = delete;
  InterruptLock &operator=(const InterruptLock &) = delete;
};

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
  // What Home Assistant has been told: a copy of the state taken at every publish_state().
  // Like ESPHome, ClimateCall::perform() publishes nothing by itself; control() must.
  struct Published {
    ClimateMode mode{CLIMATE_MODE_OFF};
    ClimateAction action{CLIMATE_ACTION_OFF};
    optional<ClimateFanMode> fan_mode;
    float current_temperature{NAN};
    float target_temperature{NAN};
  } published;
  uint32_t publishes{0};
  void publish_state() {
    this->publishes++;
    this->published = {this->mode, this->action, this->fan_mode, this->current_temperature, this->target_temperature};
  }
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
