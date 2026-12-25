// Runs the real librevee_h7131 firmware logic on a PC against a simulated H7131 control
// MCU and checks the heater safety rules. Built and run by tests/test_firmware_sim.py.
#include "librevee_h7131.h"

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace esphome {
uint32_t sim_now_ms = 1000;
namespace api {
static APIServer sim_api_server;
APIServer *global_api_server = &sim_api_server;
}  // namespace api
}  // namespace esphome

using namespace esphome;
using namespace esphome::librevee_h7131;

static int g_failures = 0;
static const char *g_test = "";

#define CHECK(cond) \
  do { \
    if (!(cond)) { \
      std::printf("FAIL [%s] line %d: %s\n", g_test, __LINE__, #cond); \
      g_failures++; \
    } \
  } while (0)

static uint16_t c_to_f100(float c) { return static_cast<uint16_t>(std::lround((c * 1.8f + 32.0f) * 100.0f)); }

struct Sent {
  uint32_t at;
  uint8_t cmd;
  std::vector<uint8_t> data;
};

// What the heater's control MCU does with frames from the Wi-Fi module.
struct Mcu {
  bool alive{true};         // false: the MCU neither hears nor answers (dead link)
  bool deaf_wifi{false};    // true: the MCU obeys, but none of its frames reach the Wi-Fi module
  bool mute_status{false};  // true: status polls go unanswered (other traffic continues)
  bool echo_power{true};    // false: power changes are only visible in the next status
  uint8_t lose_cmd{0};      // the next `lose_count` frames with this command are lost on the wire
  int lose_count{0};
  uint8_t mute_reply_cmd{0};  // the MCU obeys this command but its answer never arrives
  uint32_t power_on_lag_ms{0};  // how long the MCU takes to report "running" after an ON
  uint32_t mode_deaf_after_on_ms{0};  // a mode frame this soon after an ON is ignored (seen on hardware)
  bool starting{false};
  uint32_t start_requested_at{0};
  uint32_t last_on_at{0};

  bool running{false};
  uint8_t mode{MCU_MODE_MEDIUM};
  uint8_t gear{0};
  uint8_t warn{0};
  bool temp_valid{true};
  float temp_c{20.0f};
  uint16_t target_f100{0};
  uint8_t func{0};             // F2[3]: 0x20 display sleep, 0x10 panel lit for a moment by a touch
  uint32_t awake_until{0};
  uint8_t wifi_led{0};         // what the Wi-Fi LED shows: 0 off, 1 blinking, 2 on
  int bad_wifi_led{0};         // values the MCU does not know; it leaves the LED as it is

  int off_while_off{0};      // 01 00 received while already off (restarts fan cooldown)
  int heat_during_fault{0};  // heat-producing command received while a fault is flagged
  int zero_len_f2{0};        // zero-length F2 frames received (each one switches the real heater off)

  std::vector<uint8_t> frame(uint8_t cmd, std::initializer_list<uint8_t> payload) const {
    std::vector<uint8_t> out = {FRAME_RX_HEAD, FRAME_TAG, cmd, 0x00, static_cast<uint8_t>(payload.size())};
    out.insert(out.end(), payload);
    out.push_back(LibreveeH7131::calc_checksum(out.data(), out.size()));
    return out;
  }

  std::vector<uint8_t> status(uint8_t cmd, bool key = false, bool light_key = false) const {
    const uint16_t raw = this->temp_valid ? c_to_f100(this->temp_c) : 0xFFFF;
    return this->frame(cmd, {static_cast<uint8_t>(this->running ? 1 : 0), this->mode, this->gear, this->func,
                             static_cast<uint8_t>(light_key ? 1 : 0), 0, 0, 0, 0, static_cast<uint8_t>(raw >> 8),
                             static_cast<uint8_t>(raw & 0xFF), 0x05, 0xA0,
                             static_cast<uint8_t>(this->warn | (key ? WARN_PANEL_INTERACTION : 0))});
  }

  // A touched key (hardware, 2026-12-24): one status push with the key flag, also when the key is
  // held for seconds, and nothing when it is let go. In display sleep the touch only lights the
  // panel for 15 s; the key itself does nothing.
  std::vector<uint8_t> touch(bool light_key) {
    if ((this->func & FUNC_DISPLAY_SLEEP) != 0) {
      this->func |= FUNC_DISPLAY_TEMP_AWAKE;
      this->awake_until = sim_now_ms + 15000;
      light_key = false;
    }
    return this->status(CMD_STATUS_PUSH, true, light_key);
  }

  void tick() {
    if (this->starting && sim_now_ms - this->start_requested_at >= this->power_on_lag_ms) {
      this->starting = false;
      this->running = true;
    }
    if ((this->func & FUNC_DISPLAY_TEMP_AWAKE) != 0 && sim_now_ms >= this->awake_until) {
      this->func &= static_cast<uint8_t>(~FUNC_DISPLAY_TEMP_AWAKE);
    }
  }

  std::vector<uint8_t> handle(const Sent &f) {
    if (!this->alive) {
      return {};
    }
    if (this->lose_count > 0 && f.cmd == this->lose_cmd) {
      this->lose_count--;
      return {};
    }
    std::vector<uint8_t> reply = this->apply(f);
    return (this->deaf_wifi || f.cmd == this->mute_reply_cmd) ? std::vector<uint8_t>{} : reply;
  }

  std::vector<uint8_t> apply(const Sent &f) {
    const uint8_t arg = f.data.empty() ? 0 : f.data[0];
    const bool fault = (this->warn & WARN_INHIBIT_MASK) != 0;
    switch (f.cmd) {
      case CMD_HEARTBEAT:
        return this->frame(CMD_HEARTBEAT, {0x01});
      case CMD_STATUS_POLL:
        // The real MCU answers a poll with an F2 frame, never with F1.
        return this->mute_status ? std::vector<uint8_t>{} : this->status(CMD_STATUS_PUSH);
      case CMD_STATUS_PUSH:
        // Hardware fact (H7131, MCU 1.00.02): a zero-length F2 from the Wi-Fi module
        // switches the heater off. It is not an acknowledgement.
        if (f.data.empty()) {
          this->zero_len_f2++;
          this->starting = false;
          this->running = false;
        }
        return {};
      case CMD_TEMP_POLL: {
        const uint16_t raw = this->temp_valid ? c_to_f100(this->temp_c) : 0xFFFF;
        return this->frame(CMD_TEMP_POLL, {static_cast<uint8_t>(raw >> 8), static_cast<uint8_t>(raw & 0xFF)});
      }
      case CMD_MCU_VERSION:
        return this->frame(CMD_MCU_VERSION, {0x01, 1, 0, 7});
      case CMD_POWER:
        if (arg == 0 && !this->running && !this->starting) {
          this->off_while_off++;
        }
        if (arg != 0 && fault) {
          this->heat_during_fault++;
        }
        if (arg != 0 && !this->running) {
          this->last_on_at = sim_now_ms;
        }
        if (arg != 0 && this->power_on_lag_ms != 0 && !this->running) {
          this->starting = true;
          this->start_requested_at = sim_now_ms;
        } else {
          this->starting = false;
          this->running = arg != 0;
        }
        return this->echo_power ? this->frame(CMD_POWER, {arg}) : std::vector<uint8_t>{};
      case CMD_MODE:
        if (arg != MCU_MODE_FAN && fault) {
          this->heat_during_fault++;
        }
        if (this->mode_deaf_after_on_ms != 0 && sim_now_ms - this->last_on_at < this->mode_deaf_after_on_ms) {
          return this->frame(CMD_MODE, {this->mode});  // still waking up: reports the mode it resumed in
        }
        this->mode = arg;
        return this->frame(CMD_MODE, {arg});
      case CMD_AUTO_OUTPUT:
        if (arg != 0 && fault) {
          this->heat_during_fault++;
        }
        this->gear = arg;
        return this->frame(CMD_AUTO_OUTPUT, {arg});
      case CMD_TARGET_TEMP:
        this->target_f100 = static_cast<uint16_t>((f.data[0] << 8) | f.data[1]);
        return {};
      case CMD_WIFI_LED:
        if (arg <= 2) {
          this->wifi_led = arg;
        } else {
          this->bad_wifi_led++;
        }
        return {};
      case CMD_DISPLAY_SLEEP:
        this->func = arg != 0 ? static_cast<uint8_t>(this->func | FUNC_DISPLAY_SLEEP)
                              : static_cast<uint8_t>(this->func & ~(FUNC_DISPLAY_SLEEP | FUNC_DISPLAY_TEMP_AWAKE));
        return this->frame(CMD_DISPLAY_SLEEP, {arg});
      default:
        return {};
    }
  }
};

struct Sim {
  LibreveeH7131 hub;
  LibreveeH7131Climate climate;
  sensor::Sensor ext;
  Mcu mcu;
  std::vector<Sent> sent;
  size_t consumed{0};
  bool blind_off_expected{false};  // scenarios where the MCU's state is unknown, so a repeated OFF is right
  uint32_t echo_reply_ms{0};       // how long the MCU takes to echo a command (0: at once)
  uint32_t status_reply_ms{0};     // how long it takes to answer a status poll (0: at once)

  explicit Sim(bool with_ext = false) {
    api::global_api_server->connected = true;
    network::sim_connected = true;
    this->climate.set_parent(&this->hub);
    this->hub.set_climate(&this->climate);
    if (with_ext) {
      this->climate.set_external_temperature_sensor(&this->ext);
    }
  }

  void boot() {
    this->hub.setup();
    this->climate.setup();
  }

  // Deliver everything the firmware wrote to the MCU and queue the MCU's answers.
  void pump() {
    while (this->consumed < this->hub.written.size()) {
      const uart::Written &w = this->hub.written[this->consumed++];
      const std::vector<uint8_t> &b = w.bytes;
      CHECK(b.size() >= 6 && b[0] == FRAME_TX_HEAD && b[1] == FRAME_TAG && b[3] == 0x00);
      CHECK(b.size() == static_cast<size_t>(b[4]) + 6);
      CHECK(b.back() == LibreveeH7131::calc_checksum(b.data(), b.size() - 1));
      Sent f{w.at, b[2], std::vector<uint8_t>(b.begin() + 5, b.end() - 1)};
      this->sent.push_back(f);
      const std::vector<uint8_t> reply = this->mcu.handle(f);
      const uint32_t delay = f.cmd == CMD_STATUS_POLL ? this->status_reply_ms : this->echo_reply_ms;
      if (delay == 0) {
        this->push(reply);
      } else {
        this->push_paced_at(reply, w.at + delay);  // the MCU thinks first; the answer then takes wire time
      }
    }
  }

  void push(const std::vector<uint8_t> &bytes) { this->hub.wire_in(bytes, sim_now_ms); }
  // Bytes that arrive over time at 9600 baud, queued behind earlier paced bytes, starting at `at_ms`.
  void push_paced_at(const std::vector<uint8_t> &bytes, uint32_t at_ms) { this->hub.wire_in(bytes, at_ms, true); }

  void step(uint32_t ms) {
    for (uint32_t t = 0; t < ms; t += 10) {
      sim_now_ms += 10;
      this->mcu.tick();
      this->hub.loop();
      this->pump();
    }
  }

  int count(uint8_t cmd, int arg = -1) const {
    int n = 0;
    for (const Sent &f : this->sent) {
      if (f.cmd == cmd && (arg < 0 || (!f.data.empty() && f.data[0] == arg))) {
        n++;
      }
    }
    return n;
  }

  int heat_gears() const {
    return this->count(CMD_AUTO_OUTPUT, 1) + this->count(CMD_AUTO_OUTPUT, 2) + this->count(CMD_AUTO_OUTPUT, 3);
  }

  bool step_until_sent(uint8_t cmd, int arg, uint32_t max_ms) {
    const int before = this->count(cmd, arg);
    for (uint32_t t = 0; t < max_ms; t += 10) {
      this->step(10);
      if (this->count(cmd, arg) > before) {
        return true;
      }
    }
    return false;
  }

  // Rules that must hold in every scenario.
  void finish() {
    this->pump();
    for (size_t i = 1; i < this->sent.size(); i++) {
      CHECK(this->sent[i].at - this->sent[i - 1].at >= 150);
    }
    CHECK(this->count(CMD_TARGET_TEMP) == 0);
    CHECK(this->mcu.heat_during_fault == 0);
    CHECK(this->mcu.zero_len_f2 == 0);
    CHECK(this->mcu.bad_wifi_led == 0);
    if (!this->blind_off_expected) {
      CHECK(this->mcu.off_while_off == 0);
    }
  }
};

// A heater running in Auto with a 21 °C target and the given room temperature.
static void auto_sim(Sim *s, float room_c) {
  s->climate.restored = climate::ClimateDeviceRestoreState{21.0f};
  s->mcu.running = true;
  s->mcu.mode = MCU_MODE_AUTO;
  s->mcu.temp_c = room_c;
  s->boot();
}

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------

static void test_boot_changes_nothing() {
  g_test = "boot never changes the heater state";
  Sim s;
  s.mcu.running = true;
  s.mcu.mode = MCU_MODE_HIGH;
  s.boot();
  s.step(4000);
  CHECK(s.hub.is_mcu_connected());
  CHECK(s.hub.is_running());
  CHECK(s.count(CMD_POWER) == 0 && s.count(CMD_MODE) == 0 && s.count(CMD_AUTO_OUTPUT) == 0);
  CHECK(s.mcu.running && s.mcu.mode == MCU_MODE_HIGH);
  s.finish();
}

static void test_boot_target_zero_ignored() {
  g_test = "an MCU target of 0 never replaces the restored target";
  Sim s;
  s.climate.restored = climate::ClimateDeviceRestoreState{23.0f};
  s.boot();
  s.step(2000);
  s.push(s.mcu.frame(CMD_TARGET_TEMP, {0x00, 0x00}));
  s.step(500);
  CHECK(std::fabs(s.hub.get_target_temp_c() - 23.0f) < 0.01f);
  s.push(s.mcu.frame(CMD_TARGET_TEMP, {0x1B, 0x58}));  // 70.00 °F from the panel
  s.step(500);
  CHECK(std::fabs(s.hub.get_target_temp_c() - 21.11f) < 0.01f);
  CHECK(s.climate.mode == climate::CLIMATE_MODE_OFF);
  s.finish();
}

static void test_boot_cuts_inherited_auto_gear() {
  g_test = "an Auto heat gear left over from before a reset is cut until control is re-established";
  Sim s;
  s.mcu.gear = 3;  // the Wi-Fi module crashed while heating
  auto_sim(&s, 18.0f);
  s.step(4000);
  CHECK(s.mcu.gear == 0);
  s.step(40000);
  CHECK(s.mcu.gear == 3);  // regulated again after the stage hold
  s.finish();
}

// ---------------------------------------------------------------------------
// Power OFF
// ---------------------------------------------------------------------------

static void test_off_when_already_off() {
  g_test = "OFF is never repeated when already off";
  Sim s;
  s.boot();
  s.step(2000);
  for (int i = 0; i < 3; i++) {
    s.hub.set_power(false);
    s.step(700);
  }
  CHECK(s.count(CMD_POWER) == 0);
  s.finish();
}

static void test_on_then_off_before_send() {
  g_test = "ON then OFF before anything was sent leaves the heater off";
  Sim s;
  s.boot();
  s.step(2000);
  CHECK(s.hub.set_power(true));
  s.hub.set_mode(MCU_MODE_HIGH);
  s.hub.set_power(false);
  s.step(3000);
  CHECK(s.count(CMD_POWER, 1) == 0);
  CHECK(s.count(CMD_MODE) == 0);
  CHECK(!s.mcu.running);
  s.finish();
}

static void test_on_sent_then_off_before_report() {
  g_test = "OFF right after ON reaches the heater even before it reports running";
  Sim s;
  s.mcu.echo_power = false;
  s.boot();
  s.step(5500);  // just after a status poll, so the next one is 5 s away
  CHECK(s.hub.set_power(true));
  CHECK(s.step_until_sent(CMD_POWER, 1, 1500));
  CHECK(s.mcu.running && !s.hub.is_running());
  s.hub.set_power(false);
  s.step(1500);
  CHECK(!s.mcu.running);
  s.step(15000);
  CHECK(s.count(CMD_POWER, 0) == 1);
  CHECK(!s.mcu.running);
  s.finish();
}

static void test_off_during_mcu_startup() {
  g_test = "OFF right after ON lands even while the heater is still starting up";
  Sim s;
  s.mcu.echo_power = false;
  s.mcu.power_on_lag_ms = 1200;
  s.boot();
  s.step(5500);
  CHECK(s.hub.set_power(true));
  CHECK(s.step_until_sent(CMD_POWER, 1, 1500));
  s.hub.set_power(false);
  s.step(15000);
  CHECK(s.count(CMD_POWER, 0) == 1);
  CHECK(!s.mcu.running && !s.mcu.starting);
  s.finish();
}

static void test_lost_off_during_mcu_startup() {
  g_test = "an OFF lost while the heater is still starting up is sent again";
  Sim s;
  s.mcu.echo_power = false;
  s.mcu.power_on_lag_ms = 1200;
  s.boot();
  s.step(5500);
  CHECK(s.hub.set_power(true));
  CHECK(s.step_until_sent(CMD_POWER, 1, 1500));
  s.mcu.lose_cmd = CMD_POWER;
  s.mcu.lose_count = 1;
  s.hub.set_power(false);
  s.step(15000);  // "not running" reports during the start-up must not count as confirmation
  CHECK(s.count(CMD_POWER, 0) == 2);
  CHECK(!s.mcu.running && !s.mcu.starting);
  s.finish();
}

static void test_lost_off_during_startup_then_silence() {
  g_test = "waiting out a start-up never ends in giving up on the OFF";
  Sim s;
  s.blind_off_expected = true;
  s.mcu.echo_power = false;
  s.mcu.power_on_lag_ms = 1200;
  s.boot();
  s.step(5500);
  CHECK(s.hub.set_power(true));
  CHECK(s.step_until_sent(CMD_POWER, 1, 1500));
  s.mcu.lose_cmd = CMD_POWER;
  s.mcu.lose_count = 1;
  s.hub.set_power(false);
  s.step(800);             // one "not running" report arrives while the heater is still starting
  s.mcu.deaf_wifi = true;  // and then nothing from the MCU any more
  s.step(10000);
  CHECK(!s.mcu.running && !s.mcu.starting);
  s.finish();
}

static void test_old_status_read_late() {
  g_test = "an old 'off' report read after a long pause cannot cancel a new OFF";
  Sim s;
  s.boot();
  s.step(5500);
  s.push(s.mcu.status(CMD_STATUS_POLL));  // an older answer: off
  s.mcu.running = true;                   // then switched on at the panel; that report was lost
  s.mcu.mode = MCU_MODE_HIGH;
  s.hub.set_power(false);
  sim_now_ms += 700;  // the firmware is busy and reads nothing for a while
  s.step(4000);
  CHECK(!s.mcu.running);
  CHECK(s.count(CMD_POWER, 0) == 1);
  s.finish();
}

static void test_off_during_startup_with_echo() {
  g_test = "the MCU's echo of an ON is not proof that the heater has started";
  Sim s;
  s.mcu.power_on_lag_ms = 1200;  // echoes the ON at once, reports "running" 1.2 s later
  s.boot();
  s.step(4800);
  CHECK(s.hub.set_power(true));
  s.step(400);  // the 5 s status poll in between still says "off"
  s.hub.set_power(false);
  s.step(15000);
  CHECK(!s.mcu.running && !s.mcu.starting);
  CHECK(s.count(CMD_POWER, 0) == 1);
  s.finish();
}

static void test_stale_report_in_buffer() {
  g_test = "an old 'off' report already waiting to be read cannot cancel a new OFF";
  Sim s;
  s.boot();
  s.step(5500);
  s.push(s.mcu.status(CMD_STATUS_POLL));  // an older answer: off
  s.mcu.running = true;                   // then switched on at the panel
  s.mcu.mode = MCU_MODE_HIGH;
  s.push(s.mcu.status(CMD_STATUS_PUSH));
  s.hub.set_power(false);  // requested before either frame was read
  s.step(3000);
  CHECK(!s.mcu.running);
  CHECK(s.count(CMD_POWER, 0) == 1);
  s.finish();
}

static void test_early_report_then_silence() {
  g_test = "one early report does not stop the OFF from being repeated";
  Sim s;
  s.blind_off_expected = true;
  s.mcu.running = true;
  s.mcu.mode = MCU_MODE_HIGH;
  s.boot();
  s.step(2000);
  s.mcu.lose_cmd = CMD_POWER;
  s.mcu.lose_count = 1;
  s.hub.set_power(false);
  CHECK(s.step_until_sent(CMD_POWER, 0, 1000));
  s.push(s.mcu.status(CMD_STATUS_PUSH));  // still running, 0.1 s after the lost OFF
  s.step(100);
  s.mcu.deaf_wifi = true;  // after that nothing from the MCU arrives any more
  s.step(5000);
  CHECK(!s.mcu.running);
  s.finish();
}

static void test_new_off_after_retries_ran_out() {
  g_test = "a new OFF request works again after an earlier one ran out of attempts";
  Sim s;
  s.mcu.running = true;
  s.mcu.mode = MCU_MODE_HIGH;
  s.boot();
  s.step(2000);
  s.mcu.lose_cmd = CMD_POWER;
  s.mcu.lose_count = OFF_MAX_TRIES;
  s.hub.set_power(false);
  s.step(60000);
  CHECK(s.mcu.running && s.count(CMD_POWER, 0) == OFF_MAX_TRIES);
  CHECK(!s.hub.set_mode(MCU_MODE_LOW));  // heat stays blocked while the OFF is unconfirmed
  s.hub.set_power(false);                // the link works again; the user presses OFF once more
  s.step(3000);
  CHECK(!s.mcu.running);
  s.finish();
}

static void test_stale_off_is_verified() {
  g_test = "OFF still lands when the last status wrongly said off";
  Sim s;
  s.boot();
  s.step(5500);
  s.mcu.running = true;  // turned on at the panel; the push frame was lost
  CHECK(!s.hub.is_running());
  s.hub.set_power(false);
  s.step(2000);
  CHECK(s.count(CMD_POWER, 0) == 1);
  CHECK(!s.mcu.running);
  s.finish();
}

static void test_stale_off_unanswered_poll() {
  g_test = "OFF is sent when the heater looked off but does not confirm it";
  Sim s;
  s.boot();
  s.step(5500);
  s.mcu.running = true;      // turned on at the panel; the push frame was lost
  s.mcu.mute_status = true;  // and the verification poll gets no answer
  s.hub.set_power(false);
  s.step(3000);
  CHECK(s.count(CMD_POWER, 0) == 1);
  CHECK(!s.mcu.running);
  s.finish();
}

static void test_lost_off_is_repeated() {
  g_test = "a power OFF lost on the wire is sent again";
  Sim s;
  s.mcu.running = true;
  s.mcu.mode = MCU_MODE_HIGH;
  s.boot();
  s.step(2000);
  s.mcu.lose_cmd = CMD_POWER;
  s.mcu.lose_count = 1;
  s.hub.set_power(false);
  s.step(2000);
  CHECK(s.count(CMD_POWER, 0) == 2);
  CHECK(!s.mcu.running);
  s.finish();
}

static void test_off_goes_first() {
  g_test = "OFF is the next frame on the wire, whatever else is queued";
  Sim s;
  s.mcu.running = true;
  s.mcu.mode = MCU_MODE_HIGH;
  s.boot();
  s.step(2000);
  const size_t before = s.sent.size();
  for (int i = 0; i < 5; i++) {
    s.hub.set_oscillation(i % 2 == 0);
    s.hub.set_child_lock(true);
    s.hub.set_display_sleep(true);
    s.hub.set_shutdown_timer(30);
    s.hub.set_target_temp_c(22.0f + i);
    s.hub.set_power(false);
  }
  s.step(400);
  CHECK(s.sent.size() > before && s.sent[before].cmd == CMD_POWER && s.sent[before].data[0] == 0);
  CHECK(!s.mcu.running);
  s.step(3000);
  CHECK(s.count(CMD_POWER, 0) == 1);
  s.finish();
}

static void test_off_survives_a_burst() {
  g_test = "OFF cancels queued heat commands and nothing else is lost";
  Sim s;
  auto_sim(&s, 18.0f);
  s.step(35000);
  const int mode_before = s.count(CMD_MODE);
  const int gears_before = s.heat_gears();
  s.hub.set_mode(MCU_MODE_HIGH);
  s.hub.set_power(false);
  s.hub.set_oscillation(true);
  s.hub.set_shutdown_timer(30);
  s.hub.set_child_lock(true);
  s.hub.set_display_sleep(true);
  s.hub.set_target_temp_c(25.0f);
  s.step(4000);
  CHECK(s.count(CMD_POWER, 0) == 1);
  CHECK(!s.mcu.running);
  CHECK(s.count(CMD_MODE) == mode_before && s.heat_gears() == gears_before);
  CHECK(s.count(CMD_SWING) == 1 && s.count(CMD_SHUTDOWN_TIMER) == 1 && s.count(CMD_CHILD_LOCK) == 1);
  CHECK(s.count(CMD_DISPLAY_SLEEP) == 1 && s.count(CMD_TARGET_TEMP) == 0);
  CHECK(std::fabs(s.hub.get_target_temp_c() - 25.0f) < 0.01f);
  s.finish();
}

static void test_panel_off_then_off() {
  g_test = "no repeated OFF after the heater was switched off at its panel";
  Sim s;
  s.boot();
  s.step(2000);
  CHECK(s.hub.set_power(true));
  s.step(600);
  s.push(s.mcu.status(CMD_STATUS_PUSH));  // the heater reports that it is running
  s.step(200);
  CHECK(s.hub.is_running());
  s.mcu.running = false;  // off at the panel, well inside the 3 s "ON just sent" window
  s.push(s.mcu.status(CMD_STATUS_PUSH));
  s.step(300);
  s.hub.set_power(false);
  s.step(3000);
  CHECK(s.count(CMD_POWER, 0) == 0);
  s.finish();
}

static void test_no_heat_while_off_is_pending() {
  g_test = "Auto generates no heat once OFF was requested";
  Sim s;
  auto_sim(&s, 18.0f);  // cold room: the controller will ask for heat when the stage hold ends at 30 s
  s.step(29500);
  CHECK(s.heat_gears() == 0);
  s.mcu.echo_power = false;
  s.mcu.lose_cmd = CMD_POWER;
  s.mcu.lose_count = 2;  // OFF is requested just before that and takes a while to land
  s.hub.set_power(false);
  s.step(20000);
  CHECK(s.heat_gears() == 0);
  CHECK(!s.mcu.running);
  s.finish();
}

// ---------------------------------------------------------------------------
// Safety faults and unknown state
// ---------------------------------------------------------------------------

static void test_faults_block_heat() {
  g_test = "safety faults block every heat command";
  for (uint8_t fault : {WARN_OVERHEAT, WARN_TIP_OVER, WARN_SENSOR_FAULT, WARN_SAFETY_GUARD}) {
    Sim s;
    s.mcu.warn = fault;
    s.boot();
    s.step(2000);
    CHECK(s.hub.is_control_inhibited());
    CHECK(!s.hub.set_power(true));
    CHECK(!s.hub.set_mode(MCU_MODE_LOW));
    CHECK(!s.hub.set_mode(MCU_MODE_AUTO));
    CHECK(s.hub.set_mode(MCU_MODE_FAN));
    s.climate.make_call().set_mode(climate::CLIMATE_MODE_HEAT).perform();
    s.climate.make_call().set_fan_mode(climate::CLIMATE_FAN_HIGH).perform();
    s.step(3000);
    CHECK(s.count(CMD_POWER, 1) == 0);
    CHECK(s.count(CMD_MODE, MCU_MODE_FAN) == 1 && s.count(CMD_MODE) == 1);
    CHECK(!s.mcu.running);
    s.finish();
  }
}

static void test_notice_flags_do_not_block() {
  g_test = "24h notice and panel flag are not faults";
  Sim s;
  s.mcu.warn = WARN_AUTO_SHUTDOWN_24H | WARN_PANEL_INTERACTION;
  s.boot();
  s.step(2000);
  CHECK(!s.hub.is_control_inhibited());
  CHECK(s.hub.set_power(true));
  s.step(1500);
  CHECK(s.mcu.running);
  s.finish();
}

static void test_fault_while_queued() {
  g_test = "a heat command queued just before a fault is never sent";
  Sim s;
  s.boot();
  s.step(2000);
  CHECK(s.hub.set_power(true));
  CHECK(s.hub.set_mode(MCU_MODE_HIGH));
  s.mcu.warn = WARN_TIP_OVER;
  s.push(s.mcu.status(CMD_STATUS_PUSH));
  s.step(3000);
  CHECK(s.count(CMD_POWER, 1) == 0 && s.count(CMD_MODE) == 0);
  CHECK(!s.mcu.running);
  s.finish();
}

static void test_overheat_switches_off() {
  g_test = "overheat or tip-over switches the heater off and it stays off";
  for (uint8_t fault : {WARN_OVERHEAT, WARN_TIP_OVER}) {
    Sim s;
    auto_sim(&s, 18.0f);
    s.step(35000);
    CHECK(s.mcu.gear == 3 && s.mcu.running);
    s.mcu.lose_cmd = CMD_POWER;
    s.mcu.lose_count = 1;  // even when the first OFF is lost
    s.mcu.warn = fault;
    s.step(10000);
    CHECK(!s.mcu.running);
    CHECK(s.count(CMD_POWER, 0) == 2);
    s.mcu.warn = 0;  // fault clears: nothing may turn the heater back on
    s.step(120000);
    CHECK(!s.mcu.running);
    CHECK(s.count(CMD_POWER, 1) == 0);
    s.finish();
  }
}

static void test_trip_is_rearmed() {
  g_test = "a heater that comes back on during an overheat is switched off again";
  Sim s;
  auto_sim(&s, 18.0f);
  s.step(35000);
  s.mcu.warn = WARN_OVERHEAT;
  s.step(8000);
  CHECK(!s.mcu.running && s.count(CMD_POWER, 0) == 1);
  s.mcu.running = true;  // restarted by itself or at the panel, the fault still flagged
  s.step(8000);
  CHECK(!s.mcu.running && s.count(CMD_POWER, 0) == 2);
  s.finish();
}

static void test_fan_only_during_fault() {
  g_test = "fan-only can take over from a heat mode while a fault blocks power-on";
  Sim s;
  s.mcu.running = true;
  s.mcu.mode = MCU_MODE_HIGH;
  s.mcu.warn = WARN_SENSOR_FAULT;
  s.boot();
  s.step(2000);
  s.climate.make_call().set_mode(climate::CLIMATE_MODE_FAN_ONLY).perform();
  s.step(2000);
  CHECK(s.mcu.mode == MCU_MODE_FAN);
  CHECK(s.count(CMD_POWER) == 0);
  s.finish();
}

static void test_unknown_state() {
  g_test = "with no MCU status: ON refused, OFF still sent";
  Sim s;
  s.blind_off_expected = true;
  s.mcu.alive = false;
  s.boot();
  s.step(3000);
  CHECK(!s.hub.set_power(true));
  CHECK(!s.hub.set_mode(MCU_MODE_HIGH));
  s.hub.set_power(false);
  s.step(900);
  CHECK(s.count(CMD_POWER, 0) == 1);
  s.step(60000);
  CHECK(s.count(CMD_POWER, 1) == 0 && s.count(CMD_MODE) == 0);
  CHECK(s.count(CMD_POWER, 0) == OFF_MAX_TRIES);  // repeated a few times, then no more
  s.finish();
}

static void test_link_loss() {
  g_test = "after the MCU link is lost: ON refused, OFF still sent";
  Sim s;
  s.blind_off_expected = true;
  s.boot();
  s.step(3000);
  CHECK(s.hub.is_heating_allowed());
  s.mcu.alive = false;
  s.step(20000);
  CHECK(!s.hub.is_mcu_connected());
  CHECK(!s.hub.is_heating_allowed());
  CHECK(!s.hub.set_power(true));
  s.hub.set_power(false);
  s.step(900);
  CHECK(s.count(CMD_POWER, 1) == 0);
  CHECK(s.count(CMD_POWER, 0) == 1);
  s.mcu.alive = true;  // link back: heat is allowed again only after a fresh status
  s.step(8000);
  CHECK(s.hub.is_heating_allowed());
  s.finish();
}

static void test_status_stops_but_link_alive() {
  g_test = "heat is blocked when status frames stop, even if other MCU traffic continues";
  Sim s;
  auto_sim(&s, 18.0f);
  s.step(35000);
  CHECK(s.mcu.gear == 3);
  s.mcu.mute_status = true;  // heartbeat and temperature replies keep coming
  s.step(20000);
  CHECK(s.hub.is_mcu_connected());
  CHECK(!s.hub.is_heating_allowed());
  CHECK(!s.hub.set_power(true));
  CHECK(!s.hub.set_mode(MCU_MODE_HIGH));
  CHECK(s.mcu.gear == 0);
  s.step(60000);
  CHECK(s.mcu.gear == 0);
  s.finish();
}

static void test_wifi_module_goes_deaf() {
  g_test = "when nothing from the MCU arrives any more, Auto heat is cut and OFF still works";
  Sim s;
  s.blind_off_expected = true;
  auto_sim(&s, 18.0f);
  s.step(35000);
  CHECK(s.mcu.gear == 3);
  s.mcu.deaf_wifi = true;  // receive path broken; the MCU still hears the Wi-Fi module
  s.step(20000);
  CHECK(s.mcu.gear == 0);
  s.hub.set_power(false);
  s.step(1000);
  CHECK(!s.mcu.running);
  s.finish();
}

// ---------------------------------------------------------------------------
// Auto mode
// ---------------------------------------------------------------------------

static void test_auto_staging() {
  g_test = "Auto heats below the target and stops above it";
  Sim s;
  auto_sim(&s, 18.0f);
  s.step(35000);
  CHECK(s.mcu.gear == 3);
  s.mcu.temp_c = 20.5f;
  s.step(40000);
  CHECK(s.mcu.gear == 1);
  s.mcu.temp_c = 21.3f;
  s.step(40000);
  CHECK(s.mcu.gear == 0);
  s.mcu.temp_c = 20.8f;  // inside the hysteresis band: stays idle
  s.step(60000);
  CHECK(s.mcu.gear == 0);
  s.finish();
}

static void test_lost_gear_frames_are_repeated() {
  g_test = "a lost heat-gear frame, up or down, is sent again";
  Sim s;
  s.mcu.lose_cmd = CMD_AUTO_OUTPUT;
  s.mcu.lose_count = 1;
  auto_sim(&s, 18.0f);
  s.step(40000);
  CHECK(s.mcu.gear == 3);
  s.mcu.lose_count = 1;
  s.mcu.temp_c = 22.0f;
  s.step(40000);
  CHECK(s.mcu.gear == 0);
  s.finish();
}

static void test_gear_frame_rechecked_when_sent() {
  g_test = "a heat gear decided just before a fault goes out as idle";
  Sim s;
  auto_sim(&s, 18.0f);
  s.step(29950);  // the stage hold ends at 30 s, on a controller tick
  s.hub.set_oscillation(true);
  s.hub.set_child_lock(true);
  s.hub.set_display_sleep(true);
  s.hub.set_shutdown_timer(30);
  s.hub.set_target_temp_c(21.0f);
  s.step(100);  // gear 3 is now queued behind those frames
  CHECK(s.heat_gears() == 0);
  s.mcu.warn = WARN_SENSOR_FAULT;
  s.push(s.mcu.status(CMD_STATUS_PUSH));
  s.step(5000);
  CHECK(s.heat_gears() == 0);
  CHECK(s.mcu.gear == 0);
  s.finish();
}

static void test_unacknowledged_gear_is_cut() {
  g_test = "a heat gear whose echo was lost is still taken back when heat must stop";
  Sim s;
  s.mcu.mute_reply_cmd = CMD_AUTO_OUTPUT;
  auto_sim(&s, 18.0f);
  s.step(29500);
  s.mcu.mute_status = true;  // the firmware never learns that gear 3 arrived
  s.step(1500);
  CHECK(s.mcu.gear == 3 && s.hub.get_auto_output() == 0);
  s.hub.set_target_temp_c(5.0f);  // far below the room: heat must stop now
  s.step(3000);
  CHECK(s.mcu.gear == 0);
  s.finish();
}

static void test_room_sensor_lost_before_send() {
  g_test = "a queued heat gear is dropped when the room sensor's source goes away";
  Sim s(true);
  s.ext.publish_state(18.0f);
  auto_sim(&s, 23.0f);  // the onboard sensor already reads above the 21 °C target
  s.step(29950);
  s.hub.set_oscillation(true);
  s.hub.set_child_lock(true);
  s.hub.set_display_sleep(true);
  s.hub.set_shutdown_timer(30);
  s.hub.set_target_temp_c(21.0f);
  s.step(100);  // gear 3 (from the room sensor's 18 °C) is queued behind those frames
  api::global_api_server->connected = false;
  s.step(5000);
  CHECK(s.heat_gears() == 0);
  CHECK(s.mcu.gear == 0);
  s.finish();
}

static void test_auto_fault_forces_idle() {
  g_test = "a fault in Auto cuts the heat gear at once";
  Sim s;
  auto_sim(&s, 18.0f);
  s.step(35000);
  CHECK(s.mcu.gear == 3);
  s.mcu.warn = WARN_SENSOR_FAULT;
  s.step(8000);  // one status poll + one controller tick, well inside the 30 s stage hold
  CHECK(s.mcu.gear == 0);
  s.step(60000);
  CHECK(s.mcu.gear == 0);
  s.finish();
}

static void test_auto_stale_temperature() {
  g_test = "Auto stops heating when the temperature reading goes stale";
  Sim s;
  auto_sim(&s, 18.0f);
  s.step(35000);
  CHECK(s.mcu.gear == 3);
  s.mcu.temp_valid = false;
  s.step(25000);
  CHECK(std::isnan(s.hub.get_onboard_temp_c()));
  CHECK(s.mcu.gear == 0);
  s.step(120000);
  CHECK(s.mcu.gear == 0);
  s.mcu.temp_valid = true;  // readings back: heating resumes on its own
  s.step(45000);
  CHECK(s.mcu.gear == 3);
  s.finish();
}

static void test_auto_external_sensor() {
  g_test = "a disconnected or wrong room sensor cannot keep Auto heating";
  Sim s(true);
  s.ext.publish_state(18.0f);
  auto_sim(&s, 20.0f);
  s.step(35000);
  CHECK(s.mcu.gear == 3);  // the room sensor (18) is used, not the onboard one (20)

  api::global_api_server->connected = false;  // Home Assistant gone: the room value is frozen
  s.mcu.temp_c = 21.5f;
  s.step(45000);
  CHECK(s.mcu.gear == 0);  // fell back to the onboard sensor, which is above target

  api::global_api_server->connected = true;  // reconnected, but no new reading yet
  s.step(45000);
  CHECK(s.mcu.gear == 0);

  s.ext.publish_state(18.0f);  // a wrong sensor keeps saying 18 while the heater sits in 29.5 °C air
  s.mcu.temp_c = 29.5f;
  s.step(90000);
  CHECK(s.mcu.gear == 0);  // onboard sensor far above target: never heat

  s.mcu.temp_c = 20.0f;
  s.step(45000);
  CHECK(s.mcu.gear == 3);
  s.finish();
}

static void test_frozen_room_sensor() {
  g_test = "a room sensor that stops reporting is dropped after 30 minutes of heating";
  Sim s(true);
  s.ext.publish_state(18.0f);
  auto_sim(&s, 22.0f);  // the onboard sensor is already above the 21 °C target
  s.step(35000);
  CHECK(s.mcu.gear == 3);  // the room sensor is trusted
  s.step(31 * 60 * 1000);
  CHECK(s.mcu.gear == 0);  // it never reported again: the onboard sensor took over
  s.step(10 * 60 * 1000);
  CHECK(s.mcu.gear == 0);
  s.ext.publish_state(18.2f);  // the room sensor is alive again
  s.step(45000);
  CHECK(s.mcu.gear == 3);
  s.finish();
}

static void test_frozen_room_sensor_in_a_small_room() {
  g_test = "a frozen room sensor is dropped even when the onboard limit keeps interrupting the heat";
  Sim s(true);
  s.ext.publish_state(18.0f);
  auto_sim(&s, 22.0f);
  s.step(35000);
  CHECK(s.mcu.gear == 3);
  for (int i = 0; i < 8; i++) {  // 40 minutes: hot within minutes, cooler while the heat is cut
    s.mcu.temp_c = 29.5f;
    s.step(2 * 60 * 1000);
    CHECK(s.mcu.gear == 0);
    s.mcu.temp_c = 27.0f;
    s.step(3 * 60 * 1000);
  }
  CHECK(s.mcu.gear == 0);  // 27 °C on the onboard sensor, which regulates now
  s.ext.publish_state(18.2f);  // the room sensor is alive after all
  s.step(45000);
  CHECK(s.mcu.gear == 3);
  s.finish();
}

static void test_steady_room_sensor_is_not_frozen() {
  g_test = "a room sensor that is silent because the room is warm enough stays in use";
  Sim s(true);
  s.ext.publish_state(21.2f);
  auto_sim(&s, 18.0f);  // the heater itself stands in a cold corner
  s.step(2 * 60 * 60 * 1000);
  CHECK(s.mcu.gear == 0);
  CHECK(s.heat_gears() == 0);
  s.finish();
}

// ---------------------------------------------------------------------------
// Fixed heat levels without Home Assistant
// ---------------------------------------------------------------------------

static void test_unwatched_heat_goes_on_in_auto() {
  g_test = "a fixed heat level hands over to Auto once Home Assistant has been gone for 10 minutes";
  Sim s;
  s.climate.restored = climate::ClimateDeviceRestoreState{21.0f};
  s.mcu.running = true;
  s.mcu.mode = MCU_MODE_HIGH;
  s.mcu.temp_c = 24.0f;
  s.boot();
  s.step(30 * 60 * 1000);
  CHECK(s.mcu.mode == MCU_MODE_HIGH);  // Home Assistant is there: nobody interferes
  api::global_api_server->connected = false;
  s.step(9 * 60 * 1000);
  api::global_api_server->connected = true;  // that was a restart
  s.step(5000);
  api::global_api_server->connected = false;
  s.step(9 * 60 * 1000);
  CHECK(s.mcu.mode == MCU_MODE_HIGH);
  s.mcu.lose_cmd = CMD_MODE;
  s.mcu.lose_count = MODE_RETRIES + 3;  // more lost frames than one request repeats
  s.step(3 * 60 * 1000);
  CHECK(s.mcu.lose_count == 0);
  CHECK(s.mcu.running && s.mcu.mode == MCU_MODE_AUTO);
  CHECK(s.mcu.gear == 0);  // 24 °C on its own sensor, target 21
  s.mcu.temp_c = 17.0f;
  s.step(60 * 1000);
  CHECK(s.mcu.gear == 3);  // and it still keeps the room warm
  api::global_api_server->connected = true;
  s.step(20 * 60 * 1000);
  CHECK(s.mcu.mode == MCU_MODE_AUTO);  // nothing puts the fixed level back by itself
  s.finish();
}

static void test_unwatched_heat_after_a_reboot() {
  g_test = "a heater found heating at a fixed level after a reboot without Home Assistant goes on in Auto";
  Sim s;
  api::global_api_server->connected = false;
  s.climate.restored = climate::ClimateDeviceRestoreState{21.0f};
  s.mcu.running = true;
  s.mcu.mode = MCU_MODE_MEDIUM;
  s.mcu.temp_c = 24.0f;
  s.boot();
  s.step(9 * 60 * 1000);
  CHECK(s.mcu.mode == MCU_MODE_MEDIUM);
  s.step(2 * 60 * 1000);
  CHECK(s.mcu.mode == MCU_MODE_AUTO);
  CHECK(s.heat_gears() == 0);
  s.finish();
}

static void test_panel_choice_without_home_assistant_stays() {
  g_test = "a level chosen at the panel while Home Assistant is away stays, and so do fan-only and off";
  Sim s;
  s.boot();
  s.step(5000);
  api::global_api_server->connected = false;
  s.step(20 * 60 * 1000);
  CHECK(s.count(CMD_MODE) == 0);  // off stays off
  s.mcu.running = true;
  s.mcu.mode = MCU_MODE_LOW;
  s.push(s.mcu.status(CMD_STATUS_PUSH));
  s.step(60 * 60 * 1000);
  CHECK(s.mcu.mode == MCU_MODE_LOW);
  s.mcu.mode = MCU_MODE_FAN;
  s.push(s.mcu.status(CMD_STATUS_PUSH));
  api::global_api_server->connected = true;
  s.step(5000);
  api::global_api_server->connected = false;
  s.step(20 * 60 * 1000);
  CHECK(s.mcu.mode == MCU_MODE_FAN);
  CHECK(s.count(CMD_MODE) == 0);
  s.finish();
}

static void test_onboard_sensor_required_with_room_sensor() {
  g_test = "Auto needs a fresh onboard reading even when a room sensor regulates";
  Sim s(true);
  s.ext.publish_state(18.0f);
  auto_sim(&s, 20.0f);
  s.step(35000);
  CHECK(s.mcu.gear == 3);
  s.mcu.temp_valid = false;  // the onboard sensor stops delivering readings
  for (int i = 0; i < 6; i++) {
    s.step(5000);
    s.ext.publish_state(18.0f + 0.1f * static_cast<float>(i % 2));  // the room sensor keeps reporting
  }
  CHECK(s.mcu.gear == 0);
  s.finish();
}

// ---------------------------------------------------------------------------
// Mode, reboot, UART robustness, Home Assistant commands
// ---------------------------------------------------------------------------

static void test_lost_mode_frame_is_repeated() {
  g_test = "a lost mode frame cannot leave the heater in a hotter mode than asked";
  Sim s;
  s.mcu.mode = MCU_MODE_HIGH;  // last used mode
  s.boot();
  s.step(2000);
  s.mcu.lose_cmd = CMD_MODE;
  s.mcu.lose_count = 1;
  s.climate.make_call().set_mode(climate::CLIMATE_MODE_FAN_ONLY).perform();
  s.step(12000);
  CHECK(s.mcu.running && s.mcu.mode == MCU_MODE_FAN);
  CHECK(s.count(CMD_MODE, MCU_MODE_FAN) == 2);
  s.finish();
}

static void test_mode_not_replayed_over_panel() {
  g_test = "a mode request is never replayed over a later choice at the panel";
  Sim s;
  s.mcu.running = true;
  s.mcu.mode = MCU_MODE_LOW;
  s.boot();
  s.step(2000);
  s.mcu.deaf_wifi = true;  // High arrives, but its echo and everything after it is lost
  CHECK(s.hub.set_mode(MCU_MODE_HIGH));
  s.step(5000);
  CHECK(s.mcu.mode == MCU_MODE_HIGH);
  s.mcu.mode = MCU_MODE_FAN;  // fan-only chosen at the panel during the outage
  s.step(20000);
  s.mcu.deaf_wifi = false;
  s.step(15000);
  CHECK(s.mcu.mode == MCU_MODE_FAN);
  s.finish();
}

static void test_queued_mode_retry_yields_to_panel() {
  g_test = "a mode repeat still waiting to be sent is dropped when the panel is used";
  Sim s;
  s.mcu.running = true;
  s.mcu.mode = MCU_MODE_LOW;
  s.boot();
  s.step(2000);
  s.mcu.lose_cmd = CMD_MODE;
  s.mcu.lose_count = 1;
  CHECK(s.hub.set_mode(MCU_MODE_HIGH));
  CHECK(s.step_until_sent(CMD_MODE, MCU_MODE_HIGH, 1000));
  s.step(MODE_CONFIRM_MS - 100);
  s.hub.set_oscillation(true);  // other traffic, so the repeat has to wait in the queue
  s.hub.set_child_lock(true);
  s.hub.set_display_sleep(true);
  s.hub.set_shutdown_timer(30);
  s.hub.set_target_temp_c(22.0f);
  s.step(150);
  s.mcu.mode = MCU_MODE_FAN;  // fan-only chosen at the panel right now
  s.mcu.warn = WARN_PANEL_INTERACTION;
  s.push(s.mcu.status(CMD_STATUS_PUSH));
  s.step(5000);
  CHECK(s.mcu.mode == MCU_MODE_FAN);
  s.finish();
}

static void test_mode_needs_fresh_confirmation() {
  g_test = "an old report of the requested mode does not count as confirmation";
  Sim s;
  s.mcu.running = true;
  s.mcu.mode = MCU_MODE_FAN;
  s.mcu.mute_reply_cmd = CMD_MODE;  // mode echoes never arrive
  s.boot();
  s.step(2000);
  s.mcu.mute_status = true;  // and neither does any status: the last reported mode stays "fan"
  CHECK(s.hub.set_mode(MCU_MODE_HIGH));
  CHECK(s.step_until_sent(CMD_MODE, MCU_MODE_HIGH, 1000));
  s.mcu.lose_cmd = CMD_MODE;
  s.mcu.lose_count = 1;
  CHECK(s.hub.set_mode(MCU_MODE_FAN));  // changed their mind at once; this frame is lost
  s.step(8000);
  CHECK(s.mcu.mode == MCU_MODE_FAN);
  s.finish();
}

static void test_failed_update_resumes() {
  g_test = "a firmware update that fails leaves Auto regulating again";
  Sim s;
  auto_sim(&s, 18.0f);
  s.step(35000);
  CHECK(s.mcu.gear == 3);
  s.hub.on_shutdown();  // called when the transfer starts
  s.pump();
  CHECK(s.mcu.gear == 0);
  s.step(10000);  // the transfer failed; the loop simply carries on
  CHECK(s.mcu.gear == 3);
  s.finish();
}

static void test_reboot_right_after_on() {
  g_test = "a reboot right after ON does not leave an old Auto heat gear running";
  Sim s;
  s.mcu.mode = MCU_MODE_AUTO;
  s.mcu.gear = 3;  // left over from the last Auto session
  s.mcu.echo_power = false;
  s.boot();
  s.step(2000);
  CHECK(s.hub.set_power(true));
  CHECK(s.step_until_sent(CMD_POWER, 1, 1500));
  s.hub.on_shutdown();  // the firmware still believes the heater is off
  s.pump();
  CHECK(s.mcu.running && s.mcu.gear == 0);
  s.finish();
}

static void test_reboot_idles_auto() {
  g_test = "a reboot never leaves an Auto heat gear latched";
  {
    Sim s;
    auto_sim(&s, 18.0f);
    s.step(35000);
    CHECK(s.mcu.gear == 3);
    s.hub.on_shutdown();
    s.pump();
    CHECK(s.mcu.gear == 0);
    s.finish();
  }
  {
    Sim s;  // same, but nothing from the MCU has arrived for so long that its state is unknown
    auto_sim(&s, 18.0f);
    s.step(35000);
    s.mcu.deaf_wifi = true;
    s.step(20000);
    s.mcu.gear = 3;  // as if the blind "stop heating" frame had been lost
    s.hub.on_shutdown();
    s.pump();
    CHECK(s.mcu.gear == 0);
    s.finish();
  }
}

static void test_reboot_delivers_pending_off() {
  g_test = "a reboot right after an OFF request still switches the heater off";
  Sim s;
  s.mcu.running = true;
  s.mcu.mode = MCU_MODE_HIGH;
  s.boot();
  s.step(2000);
  s.hub.set_oscillation(true);
  s.step(20);  // a frame just went out, so the OFF has to wait for its TX slot
  s.hub.set_power(false);
  s.hub.on_shutdown();
  s.pump();
  CHECK(!s.mcu.running);
  s.step(10000);  // and if the loop carries on (failed update), the OFF is not repeated
  CHECK(s.count(CMD_POWER, 0) == 1);
  s.finish();
}

static void test_rx_resync() {
  g_test = "line noise and half frames do not break the link";
  Sim s;
  s.mcu.running = true;
  s.boot();
  s.push({0x00, 0xFF, 0xAA, 0x33, 0xAA, 0x10, 0xF1, 0x00, 0x63});  // noise + impossible length
  s.step(2000);
  CHECK(s.hub.is_running());
  s.mcu.alive = false;
  s.push({0xAA, 0x10, 0xF1, 0x00, 0x0E, 0x01});  // frame cut off mid-payload
  s.step(11000);                                   // > 10 s: the partial frame is discarded
  s.mcu.running = false;
  s.push(s.mcu.status(CMD_STATUS_PUSH));  // the very next complete frame must be understood
  s.step(50);
  CHECK(!s.hub.is_running());
  s.finish();
}

// MCU traffic that keeps arriving while the firmware's main loop is stuck for 300 ms (a flash
// write, a Wi-Fi reconnect, a long scheduler pass). The last frame is a push that says
// "switched off at the panel" and is still arriving when the loop wakes up. A race in the
// UART ring (see esphome_stub.h) must not make the reader fall behind, and a long soak with
// the MCU never going quiet must never look like "no status" (which would refuse heat).
static void test_rx_stall_300ms() {
  g_test = "rx stall: a 300 ms main-loop stall with the MCU still talking loses and delays nothing";
  Sim s;
  s.mcu.running = true;
  s.mcu.mode = MCU_MODE_HIGH;
  s.boot();
  s.step(6000);
  CHECK(s.hub.is_heating_allowed() && s.hub.is_running());

  s.hub.race_every = 2;  // an RX interrupt lands inside every second unlocked read
  const uint32_t t0 = sim_now_ms;
  for (uint32_t i = 0; i < 3; i++) {
    s.push_paced_at(s.mcu.frame(CMD_HEARTBEAT, {0x01}), t0 + 100 * i);
    s.push_paced_at(s.mcu.status(CMD_STATUS_PUSH), t0 + 100 * i + 40);
  }
  s.mcu.running = false;  // switched off at the panel: only the last push says so
  s.push_paced_at(s.mcu.status(CMD_STATUS_PUSH), t0 + 300);  // starts arriving as the loop wakes up
  sim_now_ms += 300;                                          // the main loop does not run
  s.step(50);
  CHECK(!s.hub.is_running());  // the whole last frame was read, checksum included
  CHECK(s.hub.rx_dropped == 0);
  CHECK(s.hub.is_heating_allowed());

  // Soak: a status push every 500 ms arrives while the loop runs; none may be held back.
  for (int i = 0; i < 40; i++) {
    s.push_paced_at(s.mcu.status(CMD_STATUS_PUSH), sim_now_ms);
    s.step(500);
    CHECK(s.hub.is_mcu_connected());
  }
  CHECK(s.hub.is_heating_allowed());
  CHECK(s.hub.rx_dropped == 0);
  s.finish();
}

// 30 status frames back to back (600 bytes, 625 ms of wire time) pile up during a stall, and
// the last one reports a tip-over while the heater runs. The ring must hold all of them, or
// the newest bytes (the tip-over) are the ones thrown away and the OFF waits for the next poll.
static void test_rx_burst_fills_buffer() {
  g_test = "rx burst: 600 bytes of back-to-back frames during a stall are all read, the last one too";
  Sim s;
  s.mcu.running = true;
  s.mcu.mode = MCU_MODE_HIGH;
  s.boot();
  s.step(6000);
  CHECK(s.hub.is_heating_allowed() && s.hub.is_running());

  const uint32_t t0 = sim_now_ms;
  for (int i = 0; i < 29; i++) {
    s.push_paced_at(s.mcu.status(CMD_STATUS_PUSH), t0);
  }
  s.mcu.warn = WARN_TIP_OVER;
  s.push_paced_at(s.mcu.status(CMD_STATUS_PUSH), t0);
  sim_now_ms += 650;  // the main loop does not run; all 600 bytes are in by now
  CHECK(s.step_until_sent(CMD_POWER, 0, 400));  // tip-over while running: OFF at once, not after the next poll
  CHECK(s.hub.rx_dropped == 0);
  CHECK(!s.hub.is_heating_allowed());
  s.step(3000);
  CHECK(!s.mcu.running);
  s.finish();
}

// ---------------------------------------------------------------------------
// Command ordering and what Home Assistant is told (phase 2)
// ---------------------------------------------------------------------------

static const Sent *first_sent_after(const Sim &s, size_t from, uint8_t cmd, int arg = -1) {
  for (size_t i = from; i < s.sent.size(); i++) {
    const Sent &f = s.sent[i];
    if (f.cmd == cmd && (arg < 0 || (!f.data.empty() && f.data[0] == arg))) {
      return &f;
    }
  }
  return nullptr;
}

static void test_power_on_mode_lands_first_time() {
  g_test = "power on + mode: 09 00, 01 01, then the mode frame after the MCU has woken, no retry needed";
  Sim s;
  s.mcu.mode = MCU_MODE_MEDIUM;
  s.mcu.mode_deaf_after_on_ms = 250;  // seen on the real heater: a mode frame right behind an ON is ignored
  s.echo_reply_ms = 100;
  s.status_reply_ms = 300;
  s.boot();
  s.step(6000);
  const size_t n0 = s.sent.size();
  s.climate.make_call().set_mode(climate::CLIMATE_MODE_HEAT).set_fan_mode(climate::CLIMATE_FAN_HIGH).perform();
  s.step(3000);
  const Sent *idle = first_sent_after(s, n0, CMD_AUTO_OUTPUT, 0);
  const Sent *on = first_sent_after(s, n0, CMD_POWER, 1);
  const Sent *mode = first_sent_after(s, n0, CMD_MODE);
  CHECK(idle != nullptr && on != nullptr && mode != nullptr);
  if (idle && on && mode) {
    CHECK(idle->at < on->at && on->at < mode->at);
    CHECK(mode->at - on->at >= MODE_AFTER_ON_MS);
  }
  CHECK(s.count(CMD_MODE) == 1);  // before: the first one fell on a deaf MCU and the retry cost 0.8 s
  CHECK(s.mcu.running && s.mcu.mode == MCU_MODE_HIGH);
  CHECK(s.climate.published.mode == climate::CLIMATE_MODE_HEAT);
  CHECK(s.climate.published.fan_mode == climate::CLIMATE_FAN_HIGH);
  s.finish();
}

static void test_off_during_mode_hold() {
  g_test = "an OFF requested while the mode frame waits behind an ON goes out at once and the mode never does";
  Sim s;
  s.mcu.mode_deaf_after_on_ms = 250;
  s.boot();
  s.step(6000);
  s.climate.make_call().set_mode(climate::CLIMATE_MODE_HEAT).set_fan_mode(climate::CLIMATE_FAN_HIGH).perform();
  CHECK(s.step_until_sent(CMD_POWER, 1, 2000));
  s.step(50);
  s.climate.make_call().set_mode(climate::CLIMATE_MODE_OFF).perform();
  s.step(4000);
  CHECK(s.count(CMD_POWER, 0) >= 1);
  CHECK(s.count(CMD_MODE) == 0);
  CHECK(!s.mcu.running);
  CHECK(s.climate.published.mode == climate::CLIMATE_MODE_OFF);
  s.finish();
}

static void test_fault_during_mode_hold() {
  g_test = "a fault that appears while the mode frame waits behind an ON stops it: no heat, OFF goes out";
  Sim s;
  s.mcu.mode_deaf_after_on_ms = 250;
  s.boot();
  s.step(6000);
  s.climate.make_call().set_mode(climate::CLIMATE_MODE_HEAT).set_fan_mode(climate::CLIMATE_FAN_HIGH).perform();
  CHECK(s.step_until_sent(CMD_POWER, 1, 2000));
  s.mcu.warn = WARN_TIP_OVER;
  s.push(s.mcu.status(CMD_STATUS_PUSH));
  s.step(4000);
  CHECK(s.count(CMD_MODE) == 0);  // finish() also proves no heat command reached the MCU during the fault
  CHECK(!s.mcu.running);
  CHECK(!s.hub.is_heating_allowed());
  s.finish();
}

static void test_rapid_mode_changes() {
  g_test = "rapid mode changes end in the last one, one frame, no replay of the older ones";
  Sim s;
  s.mcu.mode = MCU_MODE_HIGH;
  s.mcu.running = true;
  s.echo_reply_ms = 100;
  s.status_reply_ms = 300;
  s.boot();
  s.step(6000);
  s.climate.make_call().set_fan_mode(climate::CLIMATE_FAN_LOW).perform();
  s.step(20);
  s.climate.make_call().set_fan_mode(climate::CLIMATE_FAN_MEDIUM).perform();
  s.step(20);
  s.climate.make_call().set_fan_mode(climate::CLIMATE_FAN_LOW).perform();
  s.step(3000);
  CHECK(s.mcu.mode == MCU_MODE_LOW);
  CHECK(s.count(CMD_MODE) <= 2);
  CHECK(s.climate.published.fan_mode == climate::CLIMATE_FAN_LOW);
  s.step(10000);  // nothing is repeated once confirmed
  CHECK(s.mcu.mode == MCU_MODE_LOW && s.count(CMD_MODE) <= 2);
  s.finish();
}

static void test_command_goes_ahead_of_routine_frames() {
  g_test = "a command goes ahead of queued heartbeat/poll frames, which still go out right after";
  Sim s;
  s.mcu.mode = MCU_MODE_HIGH;
  s.mcu.running = true;
  s.boot();
  s.step(6000);
  CHECK(s.step_until_sent(CMD_STATUS_POLL, -1, 6000));  // the 5 s poll tick queued F1 and 0x16
  const size_t n0 = s.sent.size();
  s.climate.make_call().set_fan_mode(climate::CLIMATE_FAN_LOW).perform();
  s.hub.set_oscillation(true);
  s.step(1500);
  CHECK(s.sent.size() > n0 + 3);
  CHECK(s.sent[n0].cmd == CMD_MODE);  // not the queued 0x16
  const Sent *temp = first_sent_after(s, n0, CMD_TEMP_POLL);
  const Sent *swing = first_sent_after(s, n0, CMD_SWING);
  CHECK(temp != nullptr && swing != nullptr);  // the routine frame was only delayed, not lost
  CHECK(s.mcu.mode == MCU_MODE_LOW);
  s.step(20000);  // and the heartbeat keeps running afterwards
  CHECK(s.hub.is_mcu_connected() && s.hub.is_heating_allowed());
  s.finish();
}

static void test_target_is_published() {
  g_test = "a new target temperature is published to Home Assistant at once, steady state publishes nothing";
  Sim s;
  s.climate.restored = climate::ClimateDeviceRestoreState{21.0f};
  s.mcu.mode = MCU_MODE_HIGH;
  s.mcu.running = true;
  s.boot();
  s.step(6000);
  const uint32_t before = s.climate.publishes;
  s.step(20000);
  CHECK(s.climate.publishes == before);  // 20 s of polls and pushes with nothing new to say
  s.climate.make_call().set_target_temperature(23.0f).perform();
  CHECK(s.climate.publishes == before + 1);
  CHECK(std::fabs(s.climate.published.target_temperature - 23.0f) < 0.05f);
  s.step(1000);
  CHECK(s.count(CMD_TARGET_TEMP) == 0);
  CHECK(std::fabs(s.hub.get_target_temp_c() - 23.0f) < 0.01f);
  CHECK(s.climate.publishes == before + 1);
  s.finish();
}

static void test_clock_wraparound() {
  g_test = "the 49-day millisecond counter wrapping changes nothing";
  const uint32_t saved = sim_now_ms;
  sim_now_ms = 0xFFFFFFFFu - 20000;
  {
    Sim s;
    auto_sim(&s, 18.0f);
    s.step(45000);  // crosses the wrap
    CHECK(sim_now_ms < 60000);
    CHECK(s.hub.is_heating_allowed());
    CHECK(s.mcu.gear == 3);
    s.hub.set_power(false);
    s.step(2000);
    CHECK(!s.mcu.running && s.count(CMD_POWER, 0) == 1);
    s.finish();
  }
  sim_now_ms = saved;
}

static void test_climate_commands() {
  g_test = "only an explicit heat request powers the heater on";
  Sim s;
  s.climate.restored = climate::ClimateDeviceRestoreState{21.0f};
  s.boot();
  s.step(2000);
  s.climate.make_call().set_target_temperature(24.0f).perform();
  s.climate.make_call().set_swing_mode(climate::CLIMATE_SWING_HORIZONTAL).perform();
  s.step(2000);
  CHECK(s.count(CMD_POWER) == 0 && !s.mcu.running);
  CHECK(s.count(CMD_TARGET_TEMP) == 0);
  CHECK(std::fabs(s.hub.get_target_temp_c() - 24.0f) < 0.01f);

  s.climate.make_call().set_mode(climate::CLIMATE_MODE_HEAT_COOL).perform();
  s.step(2000);
  CHECK(s.mcu.running && s.mcu.mode == MCU_MODE_AUTO);
  CHECK(s.climate.mode == climate::CLIMATE_MODE_HEAT_COOL);

  s.climate.make_call().set_mode(climate::CLIMATE_MODE_OFF).perform();
  s.step(2000);
  CHECK(!s.mcu.running && s.count(CMD_POWER, 0) == 1);
  CHECK(s.climate.mode == climate::CLIMATE_MODE_OFF);

  s.climate.make_call().set_target_temperature(99.0f).perform();  // clamped to 30 °C / 86 °F
  s.step(1000);
  CHECK(s.count(CMD_TARGET_TEMP) == 0);
  CHECK(std::fabs(s.hub.get_target_temp_c() - TARGET_MAX_C) < 0.01f);
  CHECK(!s.mcu.running);
  s.finish();
}

static void test_off_then_on_again() {
  g_test = "an ON right after an OFF wins, whether or not the OFF already went out";
  Sim s;
  s.mcu.running = true;
  s.mcu.mode = MCU_MODE_HIGH;
  s.boot();
  s.step(2000);
  s.hub.set_power(false);
  CHECK(s.hub.set_power(true));  // changed their mind before the OFF was sent
  s.step(2000);
  CHECK(s.mcu.running && s.count(CMD_POWER) == 0);

  s.climate.make_call().set_mode(climate::CLIMATE_MODE_OFF).perform();
  CHECK(s.step_until_sent(CMD_POWER, 0, 1000));
  s.climate.make_call().set_mode(climate::CLIMATE_MODE_HEAT).perform();  // ... and after it was sent
  s.step(3000);
  CHECK(s.mcu.running);
  CHECK(s.climate.mode == climate::CLIMATE_MODE_HEAT);
  s.finish();
}

// ---------------------------------------------------------------------------
// Behaviour found on the real heater (2026-12-14, MCU 1.00.02)
// ---------------------------------------------------------------------------

static void test_heater_stays_on() {
  g_test = "a heater that was turned on stays on (no zero-length F2 is ever sent)";
  Sim s;
  s.boot();
  s.step(2000);
  s.climate.make_call().set_mode(climate::CLIMATE_MODE_HEAT).perform();
  s.step(3000);
  CHECK(s.mcu.running);
  s.push(s.mcu.status(CMD_STATUS_PUSH));  // unsolicited push, e.g. the 24 h countdown ticking
  s.step(60000);
  CHECK(s.mcu.running && s.hub.is_running());
  CHECK(s.count(CMD_STATUS_PUSH) == 0);
  s.finish();
}

static void test_fan_only_start_never_heats() {
  g_test = "starting in fan-only never heats, even if the MCU wakes up in Auto on an old heat gear";
  Sim s;
  s.climate.restored = climate::ClimateDeviceRestoreState{25.0f};
  s.mcu.mode = MCU_MODE_AUTO;  // last used in Auto; the gear stays latched in the MCU while it is off
  s.mcu.gear = 2;
  s.mcu.temp_c = 18.0f;  // well below target: Auto would want heat
  s.mcu.mode_deaf_after_on_ms = 250;
  s.boot();
  s.step(6000);
  s.climate.make_call().set_mode(climate::CLIMATE_MODE_FAN_ONLY).perform();
  CHECK(s.step_until_sent(CMD_POWER, 1, 2000));
  CHECK(s.mcu.gear == 0);  // the old gear was cleared before the ON went out
  s.step(5000);
  CHECK(s.mcu.running && s.mcu.mode == MCU_MODE_FAN);
  CHECK(s.heat_gears() == 0 && s.mcu.gear == 0);
  CHECK(s.climate.mode == climate::CLIMATE_MODE_FAN_ONLY);
  s.finish();
}

static void test_manual_start_clears_old_gear() {
  g_test = "starting in a manual heat mode clears a heat gear left in the MCU";
  Sim s;
  s.mcu.mode = MCU_MODE_AUTO;
  s.mcu.gear = 3;
  s.boot();
  s.step(6000);
  s.climate.make_call().set_mode(climate::CLIMATE_MODE_HEAT).perform();
  CHECK(s.step_until_sent(CMD_POWER, 1, 2000));
  CHECK(s.mcu.gear == 0);
  s.step(4000);
  CHECK(s.mcu.running && s.mcu.mode != MCU_MODE_AUTO && s.mcu.mode != MCU_MODE_FAN);
  CHECK(s.heat_gears() == 0);
  s.finish();
}

// ---------------------------------------------------------------------------
// Protocol cleanup (0x15 TX removal) & portable night light core
// ---------------------------------------------------------------------------

static void test_target_temp_never_transmitted() {
  g_test = "0x15 CMD_TARGET_TEMP is never transmitted while RX boot-zero guard stays intact";
  Sim s;
  s.climate.restored = climate::ClimateDeviceRestoreState{21.0f};
  s.boot();
  s.step(2000);

  // Direct hub call updates target, clamps bounds, publishes climate immediately, and never sends 0x15.
  const uint32_t pub0 = s.climate.publishes;
  CHECK(!s.hub.set_target_temp_c(NAN, true));
  CHECK(s.hub.set_target_temp_c(24.5f, true));
  CHECK(std::fabs(s.hub.get_target_temp_c() - 24.5f) < 0.01f);
  CHECK(s.climate.publishes == pub0 + 1);
  CHECK(std::fabs(s.climate.published.target_temperature - 24.5f) < 0.05f);

  CHECK(s.hub.set_target_temp_c(2.0f, true));  // clamped to TARGET_MIN_C
  CHECK(std::fabs(s.hub.get_target_temp_c() - TARGET_MIN_C) < 0.01f);
  s.climate.make_call().set_target_temperature(22.0f).perform();
  s.step(2000);
  CHECK(s.count(CMD_TARGET_TEMP) == 0);
  CHECK(s.mcu.target_f100 == 0);

  // RX boot-zero protection still drops 0x0000 and out-of-range values, accepts valid panel updates.
  s.push(s.mcu.frame(CMD_TARGET_TEMP, {0x00, 0x00}));
  s.push(s.mcu.frame(CMD_TARGET_TEMP, {0x03, 0xE8}));  // 10.00 °F (below TARGET_MIN_F100)
  s.step(200);
  CHECK(std::fabs(s.hub.get_target_temp_c() - 22.0f) < 0.01f);

  s.push(s.mcu.frame(CMD_TARGET_TEMP, {0x1B, 0x58}));  // 70.00 °F -> 21.11 °C
  s.step(200);
  CHECK(std::fabs(s.hub.get_target_temp_c() - 21.11f) < 0.02f);
  CHECK(s.count(CMD_TARGET_TEMP) == 0);
  s.finish();
}

static void test_night_light_custom_engine() {
  g_test = "NightLightCustomEngine parsing, canonical spec, and 60 fps sampling across all 5 motions";
  NightLightCustomEngine eng;
  CHECK(eng.motion() == NightLightMotion::BLEND);
  CHECK(eng.speed() == 50);
  CHECK(eng.stop_count() == 3);
  CHECK(eng.spec_string() == "blend|50|#f97316,#fb7185,#a78bfa");

  // Invalid inputs rejected without disturbing existing state.
  CHECK(!eng.configure("rainbow", 50, "#ff0000"));
  CHECK(!eng.configure("", 50, "#ff0000"));
  CHECK(!eng.configure("blend", 50, ""));
  CHECK(!eng.configure("blend", 50, "   , ;  "));
  CHECK(!eng.configure("blend", 50, "#12345"));
  CHECK(!eng.configure("blend", 50, "#gggggg"));
  CHECK(!eng.configure("blend", 50, "#1234567"));
  CHECK(!eng.configure("blend", 50, "#010101,#020202,#030303,#040404,#050505,#060606,#070707,#080808,#090909"));
  CHECK(eng.spec_string() == "blend|50|#f97316,#fb7185,#a78bfa");

  // Case-insensitive motion, speed clamping, mixed separators, optional '#', 1..8 stops.
  CHECK(eng.configure("  BrEaThE ", 0, "FF0000; #00ff00  0000FF"));
  CHECK(eng.motion() == NightLightMotion::BREATHE);
  CHECK(eng.speed() == 1);
  CHECK(eng.stop_count() == 3);
  CHECK(eng.spec_string() == "breathe|1|#ff0000,#00ff00,#0000ff");

  CHECK(eng.configure("STEP", 250, "#112233,#445566,#778899,#aabbcc,#ddeeff,#001122,#334455,#667788"));
  CHECK(eng.motion() == NightLightMotion::STEP);
  CHECK(eng.speed() == 100);
  CHECK(eng.stop_count() == 8);
  CHECK(eng.spec_string() == "step|100|#112233,#445566,#778899,#aabbcc,#ddeeff,#001122,#334455,#667788");

  // Single-stop BLEND stays steady.
  CHECK(eng.configure("blend", 50, "#ff8000"));
  for (uint32_t t = 0; t < 5000; t += 16) {
    float r, g, b, bri;
    eng.sample(t, r, g, b, bri);
    CHECK(std::fabs(r - 1.0f) < 0.01f && std::fabs(g - 128.0f / 255.0f) < 0.01f && b < 0.01f);
    CHECK(std::fabs(bri - 1.0f) < 0.001f);
  }

  // Exercise all 5 motions at 60 fps (16 ms step) with 2 stops (#ff0000, #0000ff).
  struct MotionExpect {
    const char *name;
    float min_bri;
    float max_bri;
    bool varies_bri;
  };
  const MotionExpect cases[] = {
      {"blend", 1.0f, 1.0f, false},
      {"breathe", 0.12f, 1.0f, true},
      {"pulse", 0.22f, 1.0f, true},
      {"flicker", 0.45f, 1.0f, true},
      {"step", 1.0f, 1.0f, false},
  };
  for (const auto &c : cases) {
    CHECK(eng.configure(c.name, 75, "#ff0000,#0000ff"));
    float seen_min_bri = 2.0f;
    float seen_max_bri = -1.0f;
    float seen_max_r = 0.0f;
    float seen_max_b = 0.0f;
    for (uint32_t t = 0; t < 12000; t += 16) {
      float r = -1.0f, g = -1.0f, b = -1.0f, bri = -1.0f;
      eng.sample(t, r, g, b, bri);
      CHECK(r >= 0.0f && r <= 1.0f);
      CHECK(g >= 0.0f && g <= 1.0f);
      CHECK(b >= 0.0f && b <= 1.0f);
      CHECK(bri >= c.min_bri - 0.001f && bri <= c.max_bri + 0.001f);
      seen_min_bri = std::min(seen_min_bri, bri);
      seen_max_bri = std::max(seen_max_bri, bri);
      seen_max_r = std::max(seen_max_r, r);
      seen_max_b = std::max(seen_max_b, b);
    }
    CHECK(seen_max_r > 0.9f && seen_max_b > 0.9f);
    if (c.varies_bri) {
      CHECK(seen_max_bri - seen_min_bri > 0.25f);
    } else {
      CHECK(seen_max_bri - seen_min_bri < 0.001f);
    }
  }

  // Hub publishes initial spec to night_light_custom text sensor and updates on valid config only.
  Sim s;
  text_sensor::TextSensor custom_ts;
  s.hub.set_night_light_custom_text_sensor(&custom_ts);
  s.boot();
  CHECK(custom_ts.state == "blend|50|#f97316,#fb7185,#a78bfa");
  CHECK(!s.hub.set_night_light_custom("bogus", 50, "#ff0000"));
  CHECK(custom_ts.state == "blend|50|#f97316,#fb7185,#a78bfa");
  CHECK(s.hub.set_night_light_custom("pulse", 80, "#ffaa00,#00aaff"));
  CHECK(custom_ts.state == "pulse|80|#ffaa00,#00aaff");
  s.finish();
}

static void test_heater_glow_states() {
  g_test = "sample_heater_glow covers fault, off, fan-only, auto idle, and heating Low/Med/High";
  float r, g, b, bri;

  // Fault inhibited: red #ef4444 pulse in [0.25, 1.0], ~1.2 s period.
  float fault_min = 2.0f, fault_max = -1.0f;
  for (uint32_t t = 0; t < 1200; t += 20) {
    sample_heater_glow(t, true, MCU_MODE_HIGH, 0, true, r, g, b, bri);
    CHECK(std::fabs(r - 239.0f / 255.0f) < 0.01f && std::fabs(g - 68.0f / 255.0f) < 0.01f &&
          std::fabs(b - 68.0f / 255.0f) < 0.01f);
    CHECK(bri >= 0.249f && bri <= 1.001f);
    fault_min = std::min(fault_min, bri);
    fault_max = std::max(fault_max, bri);
  }
  CHECK(fault_min < 0.27f && fault_max > 0.98f);

  // Off standby: calm warm amber #ff9b4a, bri 0.18.
  sample_heater_glow(1234, false, MCU_MODE_HIGH, 3, false, r, g, b, bri);
  CHECK(std::fabs(r - 1.0f) < 0.01f && std::fabs(g - 155.0f / 255.0f) < 0.01f &&
        std::fabs(b - 74.0f / 255.0f) < 0.01f);
  CHECK(std::fabs(bri - 0.18f) < 0.001f);

  // Fan Only: sky blue #38bdf8, bri in [0.55, 0.90].
  float fan_min = 2.0f, fan_max = -1.0f;
  for (uint32_t t = 0; t < 4000; t += 50) {
    sample_heater_glow(t, true, MCU_MODE_FAN, 0, false, r, g, b, bri);
    CHECK(std::fabs(r - 56.0f / 255.0f) < 0.01f && std::fabs(g - 189.0f / 255.0f) < 0.01f &&
          std::fabs(b - 248.0f / 255.0f) < 0.01f);
    CHECK(bri >= 0.549f && bri <= 0.901f);
    fan_min = std::min(fan_min, bri);
    fan_max = std::max(fan_max, bri);
  }
  CHECK(fan_min < 0.57f && fan_max > 0.88f);

  // Auto idle: soft gold #fbbf24, bri in [0.40, 0.55].
  float idle_min = 2.0f, idle_max = -1.0f;
  for (uint32_t t = 0; t < 5000; t += 50) {
    sample_heater_glow(t, true, MCU_MODE_AUTO, 0, false, r, g, b, bri);
    CHECK(std::fabs(r - 251.0f / 255.0f) < 0.01f && std::fabs(g - 191.0f / 255.0f) < 0.01f &&
          std::fabs(b - 36.0f / 255.0f) < 0.01f);
    CHECK(bri >= 0.399f && bri <= 0.551f);
    idle_min = std::min(idle_min, bri);
    idle_max = std::max(idle_max, bri);
  }
  CHECK(idle_min < 0.42f && idle_max > 0.53f);

  // Heating Low (1), Med (2), High (3) — both manual mode and Auto output gear.
  struct HeatExpect {
    uint8_t mode;
    uint8_t gear;
    float min_bri;
    float max_bri;
  };
  const HeatExpect heat_cases[] = {
      {MCU_MODE_LOW, 0, 0.45f, 0.65f},
      {MCU_MODE_AUTO, 1, 0.45f, 0.65f},
      {MCU_MODE_MEDIUM, 0, 0.65f, 0.85f},
      {MCU_MODE_AUTO, 2, 0.65f, 0.85f},
      {MCU_MODE_HIGH, 0, 0.82f, 1.00f},
      {MCU_MODE_AUTO, 3, 0.82f, 1.00f},
  };
  for (const auto &hc : heat_cases) {
    for (uint32_t t = 0; t < 4000; t += 40) {
      sample_heater_glow(t, true, hc.mode, hc.gear, false, r, g, b, bri);
      CHECK(r > 0.85f && r <= 1.0f && g >= 0.0f && g <= 1.0f && b >= 0.0f && b <= 0.25f);
      CHECK(bri >= hc.min_bri - 0.001f && bri <= hc.max_bri + 0.001f);
    }
  }
}

static void test_night_light_ddp_receiver() {
  g_test = "NightLightDdpReceiver v1 data, timecode, 0xFA/0xFB query, bad packets, and lease expiry";
  NightLightDdpReceiver ddp(2500);
  std::vector<uint8_t> reply;
  CHECK(!ddp.active() && !ddp.expired(1000));

  // Standard 10-byte DDP v1 PUSH packet with RGB=(12, 34, 56).
  const uint8_t pkt_v1[] = {0x41, 0x00, 0x01, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x03, 12, 34, 56};
  CHECK(ddp.feed(pkt_v1, sizeof(pkt_v1), 1000, reply) == NightLightDdpReceiver::Result::PUSH);
  CHECK(reply.empty());
  CHECK(ddp.r() == 12 && ddp.g() == 34 && ddp.b() == 56);
  CHECK(ddp.active() && ddp.last_rx_ms() == 1000);
  CHECK(!ddp.expired(3499));
  CHECK(ddp.expired(3500));
  CHECK(ddp.rx == 1 && ddp.push == 1 && ddp.bad == 0 && ddp.query == 0);

  // Timecode 14-byte DDP v1 PUSH packet (flags1 = 0x51) with RGB=(200, 100, 50).
  const uint8_t pkt_tc[] = {0x51, 0x00, 0x0B, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x03,
                            0xDE, 0xAD, 0xBE, 0xEF, 200, 100, 50};
  CHECK(ddp.feed(pkt_tc, sizeof(pkt_tc), 2000, reply) == NightLightDdpReceiver::Result::PUSH);
  CHECK(ddp.r() == 200 && ddp.g() == 100 && ddp.b() == 50);
  CHECK(ddp.last_rx_ms() == 2000 && ddp.push == 2);

  // Multi-packet: BUFFERED at offset 0 (R, G) then PUSH at offset 2 (B).
  const uint8_t pkt_part1[] = {0x40, 0x00, 0x01, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x02, 99, 88};
  const uint8_t pkt_part2[] = {0x41, 0x00, 0x01, 0x01, 0x00, 0x00, 0x00, 0x02, 0x00, 0x01, 77};
  CHECK(ddp.feed(pkt_part1, sizeof(pkt_part1), 2100, reply) == NightLightDdpReceiver::Result::BUFFERED);
  CHECK(ddp.feed(pkt_part2, sizeof(pkt_part2), 2110, reply) == NightLightDdpReceiver::Result::PUSH);
  CHECK(ddp.r() == 99 && ddp.g() == 88 && ddp.b() == 77);
  CHECK(ddp.push == 3);

  // 0xFA JSON status QUERY.
  const uint8_t q_status[] = {0x42, 0x00, 0x00, 0xFA, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00};
  CHECK(ddp.feed(q_status, sizeof(q_status), 2200, reply) == NightLightDdpReceiver::Result::QUERY_REPLY);
  CHECK(reply.size() > DDP_HEADER_LEN && reply[0] == DDP_REPLY_FLAGS1 && reply[3] == 0xFA);
  std::string status_json(reinterpret_cast<const char *>(reply.data() + DDP_HEADER_LEN),
                          reply.size() - DDP_HEADER_LEN);
  CHECK(status_json.find("Librevee H7131") != std::string::npos);
  CHECK(status_json.find("\"pixels\":1") != std::string::npos);

  // 0xFB JSON config QUERY.
  const uint8_t q_config[] = {0x42, 0x00, 0x00, 0xFB, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00};
  CHECK(ddp.feed(q_config, sizeof(q_config), 2210, reply) == NightLightDdpReceiver::Result::QUERY_REPLY);
  CHECK(reply.size() > DDP_HEADER_LEN && reply[0] == DDP_REPLY_FLAGS1 && reply[3] == 0xFB);
  std::string config_json(reinterpret_cast<const char *>(reply.data() + DDP_HEADER_LEN),
                          reply.size() - DDP_HEADER_LEN);
  CHECK(config_json.find("Librevee H7131") != std::string::npos);
  CHECK(config_json.find("\"l\":1") != std::string::npos);
  CHECK(ddp.query == 2);

  // Bad packets rejected cleanly.
  const uint8_t bad_short[] = {0x41, 0x00, 0x01};
  const uint8_t bad_ver[] = {0x81, 0x00, 0x01, 0x01, 0, 0, 0, 0, 0, 3, 1, 2, 3};
  const uint8_t bad_tc_short[] = {0x51, 0x00, 0x01, 0x01, 0, 0, 0, 0, 0, 0, 1, 2};
  const uint8_t bad_len[] = {0x41, 0x00, 0x01, 0x01, 0, 0, 0, 0, 0, 10, 1, 2, 3};
  const uint8_t bad_dt[] = {0x41, 0x00, 0x09, 0x01, 0, 0, 0, 0, 0, 3, 1, 2, 3};
  CHECK(ddp.feed(bad_short, sizeof(bad_short), 2300, reply) == NightLightDdpReceiver::Result::INVALID);
  CHECK(ddp.feed(bad_ver, sizeof(bad_ver), 2300, reply) == NightLightDdpReceiver::Result::INVALID);
  CHECK(ddp.feed(bad_tc_short, sizeof(bad_tc_short), 2300, reply) == NightLightDdpReceiver::Result::INVALID);
  CHECK(ddp.feed(bad_len, sizeof(bad_len), 2300, reply) == NightLightDdpReceiver::Result::INVALID);
  CHECK(ddp.feed(bad_dt, sizeof(bad_dt), 2300, reply) == NightLightDdpReceiver::Result::INVALID);
  CHECK(ddp.bad == 5);

  // Lease wraparound check across uint32_t overflow + clear_active().
  const uint32_t near_wrap = 0xFFFFFFFFu - 1000u;
  CHECK(ddp.feed(pkt_v1, sizeof(pkt_v1), near_wrap, reply) == NightLightDdpReceiver::Result::PUSH);
  CHECK(!ddp.expired(near_wrap + 2499u));
  CHECK(ddp.expired(near_wrap + 2500u));
  ddp.clear_active();
  CHECK(!ddp.active() && !ddp.expired(near_wrap + 5000u));
}

// ---------------------------------------------------------------------------
// Latency report: `sim_h7131 latency` prints how long each user action takes, from the
// climate call to the frame on the wire and to the moment Home Assistant is told the new
// state (a climate publish_state()). The MCU is modelled with echo/answer delays that are
// ASSUMPTIONS taken from the 2026-12-14 trace (echo 100 ms, status answer 300 ms; the real
// ones are 0.1-0.3 s and 0.1-1.1 s) and wakes up deaf to a mode frame for 250 ms after an ON.
// The call is repeated at many phases of the 1 s heartbeat / 5 s poll cycle.
// ---------------------------------------------------------------------------

enum class Act { POWER_ON, MODE, TARGET, OFF };

struct Latency {
  int wire_ms{-1};  // climate call -> the action's frame on the wire
  int mode_ms{-1};  // POWER_ON only: -> the mode frame on the wire
  int ha_ms{-1};    // climate call -> Home Assistant has been told the new state
};

static Latency measure_latency(Act act, uint32_t phase_ms) {
  Latency out;
  Sim s;
  s.mcu.mode_deaf_after_on_ms = 250;
  s.echo_reply_ms = 100;
  s.status_reply_ms = 300;
  s.climate.restored = climate::ClimateDeviceRestoreState{21.0f};
  s.mcu.mode = act == Act::POWER_ON ? MCU_MODE_MEDIUM : MCU_MODE_HIGH;
  s.mcu.running = act != Act::POWER_ON;
  s.boot();
  s.step(6000 + phase_ms);
  const uint32_t t0 = sim_now_ms;
  const size_t sent0 = s.sent.size();
  switch (act) {
    case Act::POWER_ON:
      s.climate.make_call().set_mode(climate::CLIMATE_MODE_HEAT).set_fan_mode(climate::CLIMATE_FAN_HIGH).perform();
      break;
    case Act::MODE:
      s.climate.make_call().set_fan_mode(climate::CLIMATE_FAN_LOW).perform();
      break;
    case Act::TARGET:
      s.climate.make_call().set_target_temperature(23.0f).perform();
      break;
    case Act::OFF:
      s.climate.make_call().set_mode(climate::CLIMATE_MODE_OFF).perform();
      break;
  }
  const uint8_t cmd = act == Act::POWER_ON || act == Act::OFF ? CMD_POWER
                      : act == Act::MODE                      ? CMD_MODE
                                                              : 0;
  const int arg = act == Act::POWER_ON ? 1 : act == Act::OFF ? 0 : -1;
  for (uint32_t t = 0; t <= 6000 && ((cmd != 0 && out.wire_ms < 0) || out.ha_ms < 0); t += 10) {
    for (size_t i = sent0; i < s.sent.size(); i++) {
      const Sent &f = s.sent[i];
      if (cmd != 0 && out.wire_ms < 0 && f.cmd == cmd && (arg < 0 || (!f.data.empty() && f.data[0] == arg))) {
        out.wire_ms = static_cast<int>(f.at - t0);
      }
      if (act == Act::POWER_ON && out.mode_ms < 0 && f.cmd == CMD_MODE) {
        out.mode_ms = static_cast<int>(f.at - t0);
      }
    }
    const climate::Climate::Published &p = s.climate.published;
    bool seen = false;
    switch (act) {
      case Act::POWER_ON:
        seen = p.mode == climate::CLIMATE_MODE_HEAT && p.fan_mode == climate::CLIMATE_FAN_HIGH &&
               p.action == climate::CLIMATE_ACTION_HEATING;
        break;
      case Act::MODE:
        seen = p.fan_mode == climate::CLIMATE_FAN_LOW;
        break;
      case Act::TARGET:
        seen = std::fabs(p.target_temperature - 23.0f) < 0.05f;
        break;
      case Act::OFF:
        seen = p.mode == climate::CLIMATE_MODE_OFF;
        break;
    }
    if (seen && out.ha_ms < 0) {
      out.ha_ms = static_cast<int>(sim_now_ms - t0);
    }
    s.step(10);
  }
  return out;
}

static void print_latency(const char *name, Act act) {
  std::vector<int> wire, mode, ha;
  int never = 0;
  for (uint32_t phase = 0; phase < 5000; phase += 130) {
    const Latency l = measure_latency(act, phase);
    if (l.wire_ms >= 0) wire.push_back(l.wire_ms);
    if (l.mode_ms >= 0) mode.push_back(l.mode_ms);
    if (l.ha_ms >= 0) ha.push_back(l.ha_ms); else never++;
  }
  auto show = [](std::vector<int> v) {
    if (v.empty()) {
      std::printf("      -/-/-  ");
      return;
    }
    std::sort(v.begin(), v.end());
    std::printf("%5d/%5d/%5d", v.front(), v[v.size() / 2], v.back());
  };
  std::printf("%-12s wire ", name);
  show(wire);
  std::printf("  mode-frame ");
  show(mode);
  std::printf("  HA-told ");
  show(ha);
  std::printf("  (never within 6 s: %d)\n", never);
}

// ---------------------------------------------------------------------------
// Panel: Wi-Fi LED, light button, night mode
// ---------------------------------------------------------------------------

static void test_wifi_led() {
  g_test = "the Wi-Fi LED is on while connected, blinks on a connection fault and survives a lost frame";
  Sim s;
  s.boot();
  s.step(3000);
  CHECK(s.mcu.wifi_led == 2);
  network::sim_connected = false;
  s.step(1000);
  CHECK(s.mcu.wifi_led == 1);
  network::sim_connected = true;
  s.step(1000);
  CHECK(s.mcu.wifi_led == 2);

  // Home Assistant restarting is not a fault; staying away is.
  api::global_api_server->connected = false;
  s.step(50000);
  CHECK(s.mcu.wifi_led == 2);
  s.step(12000);
  CHECK(s.mcu.wifi_led == 1);
  api::global_api_server->connected = true;
  s.step(1000);
  CHECK(s.mcu.wifi_led == 2);

  s.mcu.wifi_led = 0;  // the MCU lost it (restart, line noise)
  s.step(31000);
  CHECK(s.mcu.wifi_led == 2);
  s.mcu.wifi_led = 0;  // ... or cleared its panel when it was switched on
  s.hub.set_power(true);
  s.step(2000);
  CHECK(s.mcu.running && s.mcu.wifi_led == 2);
  s.finish();

  Sim alone;  // never had a Home Assistant: the Wi-Fi alone counts
  api::global_api_server->connected = false;
  alone.boot();
  alone.step(120000);
  CHECK(alone.mcu.wifi_led == 2);
  alone.finish();
}

// The heater with the night light and light button of esphome/librevee-h7131.yaml.
struct PanelSim : Sim {
  light::LightState light;
  LibreveeH7131Event button;
  LibreveeH7131Switch night_switch;
  static constexpr uint32_t WARM = 0xFF8000;
  static constexpr uint32_t BLUE = 0x0000FF;

  PanelSim() {
    this->light.effects = {"Custom", "Candle", "Rainbow"};
    this->light.remote_values.on = true;
    this->light.remote_values.brightness = 0.22f;
    this->hub.set_night_light(&this->light);
    this->hub.set_light_button_event(&this->button);
    this->hub.set_display_sleep_switch(&this->night_switch);
    this->hub.add_light_button_look(WARM, nullptr);
    this->hub.add_light_button_look(BLUE, nullptr);
    this->hub.add_light_button_look(WARM, "Candle");
    this->hub.add_light_button_look(0, "Gone");  // not among this light's effects: skipped
    this->hub.add_light_button_look(0, "Rainbow");
    this->boot();
    this->step(3000);
  }
  void touch(bool light_key, uint32_t then_ms) {
    this->push(this->mcu.touch(light_key));
    this->step(then_ms);
  }
  void presses(int count) {
    for (int i = 0; i < count; i++) {
      this->touch(true, i + 1 < count ? 220 : 1500);
    }
  }
  bool shows(uint32_t rgb, const char *effect) const {
    const light::LightColorValues &v = this->light.remote_values;
    const auto near = [](float a, uint32_t b) { return std::fabs(a * 255.0f - static_cast<float>(b)) < 1.0f; };
    return v.on && this->light.get_effect_name() == effect &&
           (rgb == 0 || (near(v.red * v.color_brightness, rgb >> 16) && near(v.green * v.color_brightness, (rgb >> 8) & 0xFF) &&
                         near(v.blue * v.color_brightness, rgb & 0xFF)));
  }
  bool dark() const { return !this->light.remote_values.on && this->mcu.wifi_led == 0 && (this->mcu.func & 0x30) == 0x20; }
};

static void test_light_button_single() {
  g_test = "every press of the light button counts, however soon the next one follows";
  PanelSim s;
  // The MCU sends no 'released' frame, so nothing separates these but the presses themselves.
  for (int i = 0; i < 6; i++) {
    s.touch(true, 900);
    CHECK(s.light.remote_values.on == (i % 2 != 0));
  }
  CHECK(s.button.fired == std::vector<std::string>(6, "pressed"));
  s.touch(false, 900);  // another key does not touch the light
  CHECK(s.button.fired.size() == 6 && s.light.remote_values.on);
  s.finish();
}

static void test_light_button_double() {
  g_test = "a double press shows the next look: colours, then effects, then the first again";
  PanelSim s;
  s.presses(2);
  CHECK(s.shows(PanelSim::WARM, "None"));
  s.presses(2);
  CHECK(s.shows(PanelSim::BLUE, "None"));
  s.presses(2);
  CHECK(s.shows(PanelSim::WARM, "Candle"));
  s.presses(1);
  CHECK(!s.light.remote_values.on);
  s.presses(1);
  CHECK(s.shows(PanelSim::WARM, "Candle"));  // off and on again keeps the look
  s.presses(1);
  s.presses(2);  // from off: on with the next look
  CHECK(s.shows(0, "Rainbow"));
  s.presses(2);
  CHECK(s.shows(PanelSim::WARM, "None"));
  CHECK(std::fabs(s.light.remote_values.brightness - 0.22f) < 0.001f);  // the brightness is never touched
  s.light.make_call().set_state(true).set_effect("Candle").perform();  // chosen in Home Assistant
  s.presses(2);
  CHECK(s.shows(0, "Rainbow"));
  s.finish();
}

static void test_light_button_night_mode() {
  g_test = "three presses darken everything, any key brings it back as it was";
  PanelSim s;
  s.light.make_call().set_state(true).set_rgb(1.0f, 0.5f, 0.0f).set_effect("Candle").perform();
  s.presses(3);
  CHECK(s.dark());
  CHECK((s.button.fired == std::vector<std::string>{"pressed", "double_pressed", "triple_pressed"}));
  s.step(60000);
  CHECK(s.dark());
  CHECK(s.count(CMD_DISPLAY_SLEEP) == 1);

  const uint8_t mode = s.mcu.mode;
  s.touch(false, 1500);
  CHECK((s.mcu.func & 0x30) == 0 && s.mcu.wifi_led == 2);
  CHECK(s.shows(PanelSim::WARM, "Candle"));  // not the look the second press had passed through
  CHECK(s.mcu.mode == mode);
  s.step(60000);
  CHECK(s.mcu.wifi_led == 2 && !s.hub.is_display_sleep());  // stays that way until it is started again

  // The light button ends it too, and that press does nothing else.
  s.presses(3);
  CHECK(s.dark());
  s.step(5000);
  s.touch(true, 1500);
  CHECK(!s.hub.is_display_sleep() && s.shows(PanelSim::WARM, "Candle"));
  CHECK(s.button.fired.size() == 6);
  s.finish();
}

static void test_night_mode_from_home_assistant() {
  g_test = "night mode from Home Assistant: a light that was off stays off, one set meanwhile is left alone";
  PanelSim s;
  s.light.turn_off().perform();
  s.hub.set_display_sleep(true);
  s.step(2000);
  CHECK(s.dark());
  s.hub.set_display_sleep(false);
  s.step(2000);
  CHECK(!s.light.remote_values.on && s.mcu.wifi_led == 2);

  s.light.turn_on().perform();
  s.hub.set_display_sleep(true);
  s.step(2000);
  CHECK(s.dark());
  s.light.turn_on().set_rgb(0.0f, 0.0f, 1.0f).perform();  // asked for in the dark
  s.step(2000);
  CHECK(s.light.remote_values.on && s.hub.is_display_sleep());
  s.light.turn_off().perform();
  s.touch(false, 2000);
  CHECK(!s.hub.is_display_sleep() && !s.light.remote_values.on);
  s.finish();
}

static void test_night_light_drive() {
  g_test = "the night light is visible at every brightness and never gets more power than the stock firmware gives it";
  const auto amber = [](float brightness) { return night_light_duty(brightness, 1.0f, 1.0f, 147 / 255.0f, 41 / 255.0f); };
  CHECK(amber(0.22f).r > 0.10f);   // it was 1.4 % and looked off
  CHECK(amber(0.01f).r > 0.035f);  // the least that was seen on the real heater
  CHECK(amber(0.005f).r < amber(0.01f).r && amber(0.0f).r == 0.0f);  // a fade ends in the dark
  float last = 0.0f;
  for (int pct = 1; pct <= 100; pct++) {
    const NightLightDuty d = amber(pct / 100.0f);
    CHECK(d.r >= 0.003f && d.g >= 0.003f && d.r >= last);
    last = d.r;
  }
  CHECK(std::fabs((amber(0.8f).r - amber(0.5f).r) - (amber(0.5f).r - amber(0.2f).r)) < 0.001f);  // linear
  CHECK(amber(0.5f).r > amber(0.5f).g && amber(0.5f).g > amber(0.5f).b);

  const NightLightDuty red = night_light_duty(1.0f, 1.0f, 1.0f, 0.0f, 0.0f);
  CHECK(red.r == 1.0f && red.g == 0.0f && red.b == 0.0f);
  const NightLightDuty white = night_light_duty(1.0f, 1.0f, 1.0f, 1.0f, 1.0f);
  CHECK(std::fabs(white.r - 1.0f / 3) < 0.001f && std::fabs(white.g - 0.2f) < 0.001f && std::fabs(white.b - 0.3f) < 0.001f);
  for (int i = 0; i < 1000; i++) {
    const NightLightDuty d = night_light_duty(1.0f, 1.0f, (i % 10) / 9.0f, (i / 10 % 10) / 9.0f, (i / 100) / 9.0f);
    CHECK(d.r + d.g / 0.6f + d.b / 0.9f <= 1.02f);
  }
  const NightLightDuty off = night_light_duty(0.0f, 1.0f, 1.0f, 1.0f, 1.0f);
  const NightLightDuty dark = night_light_duty(1.0f, 0.0f, 1.0f, 1.0f, 1.0f);
  CHECK(off.r == 0.0f && off.g == 0.0f && off.b == 0.0f && dark.r == 0.0f && dark.g == 0.0f && dark.b == 0.0f);
}

static void latency_report() {
  std::printf("latency in ms after the climate call, min/median/max over 39 phases of the poll cycle\n");
  print_latency("power on", Act::POWER_ON);
  print_latency("mode change", Act::MODE);
  print_latency("target temp", Act::TARGET);
  print_latency("off", Act::OFF);
}

int main(int argc, char **argv) {
  if (argc > 1 && std::strcmp(argv[1], "latency") == 0) {
    latency_report();
    return 0;
  }
  test_boot_changes_nothing();
  test_boot_target_zero_ignored();
  test_boot_cuts_inherited_auto_gear();
  test_off_when_already_off();
  test_on_then_off_before_send();
  test_on_sent_then_off_before_report();
  test_off_during_mcu_startup();
  test_lost_off_during_mcu_startup();
  test_off_during_startup_with_echo();
  test_lost_off_during_startup_then_silence();
  test_old_status_read_late();
  test_stale_report_in_buffer();
  test_early_report_then_silence();
  test_new_off_after_retries_ran_out();
  test_stale_off_is_verified();
  test_stale_off_unanswered_poll();
  test_lost_off_is_repeated();
  test_off_goes_first();
  test_off_survives_a_burst();
  test_panel_off_then_off();
  test_no_heat_while_off_is_pending();
  test_faults_block_heat();
  test_notice_flags_do_not_block();
  test_fault_while_queued();
  test_overheat_switches_off();
  test_trip_is_rearmed();
  test_fan_only_during_fault();
  test_unknown_state();
  test_link_loss();
  test_status_stops_but_link_alive();
  test_wifi_module_goes_deaf();
  test_auto_staging();
  test_lost_gear_frames_are_repeated();
  test_unacknowledged_gear_is_cut();
  test_room_sensor_lost_before_send();
  test_auto_fault_forces_idle();
  test_gear_frame_rechecked_when_sent();
  test_auto_stale_temperature();
  test_auto_external_sensor();
  test_frozen_room_sensor();
  test_frozen_room_sensor_in_a_small_room();
  test_steady_room_sensor_is_not_frozen();
  test_unwatched_heat_goes_on_in_auto();
  test_unwatched_heat_after_a_reboot();
  test_panel_choice_without_home_assistant_stays();
  test_onboard_sensor_required_with_room_sensor();
  test_lost_mode_frame_is_repeated();
  test_mode_not_replayed_over_panel();
  test_reboot_right_after_on();
  test_queued_mode_retry_yields_to_panel();
  test_mode_needs_fresh_confirmation();
  test_failed_update_resumes();
  test_reboot_idles_auto();
  test_reboot_delivers_pending_off();
  test_rx_resync();
  test_rx_stall_300ms();
  test_rx_burst_fills_buffer();
  test_power_on_mode_lands_first_time();
  test_off_during_mode_hold();
  test_fault_during_mode_hold();
  test_rapid_mode_changes();
  test_command_goes_ahead_of_routine_frames();
  test_target_is_published();
  test_clock_wraparound();
  test_climate_commands();
  test_off_then_on_again();
  test_heater_stays_on();
  test_fan_only_start_never_heats();
  test_manual_start_clears_old_gear();
  test_target_temp_never_transmitted();
  test_wifi_led();
  test_light_button_single();
  test_light_button_double();
  test_light_button_night_mode();
  test_night_mode_from_home_assistant();
  test_night_light_drive();
  test_night_light_custom_engine();
  test_heater_glow_states();
  test_night_light_ddp_receiver();
  if (g_failures != 0) {
    std::printf("%d check(s) failed\n", g_failures);
    return 1;
  }
  std::printf("all firmware safety scenarios passed\n");
  return 0;
}
