#include "librevee_h7131.h"
#include "esphome/core/helpers.h"
#include "esphome/core/log.h"

#ifdef USE_WIFI
#include "esphome/components/wifi/wifi_component.h"
#endif
#ifdef USE_NETWORK
#include "esphome/components/network/util.h"
#endif
#ifdef USE_API
#include "esphome/components/api/api_server.h"
#endif

#include <algorithm>
#include <cerrno>
#include <cinttypes>
#include <cstdio>
#include <cstring>

namespace esphome {
namespace librevee_h7131 {

static const char *const TAG = "librevee_h7131";

// Payload as hex for the VERBOSE frame trace ("01 05 00 ..."), into a caller buffer.
[[maybe_unused]] static const char *hex_(const uint8_t *data, size_t len, char *out, size_t out_size) {
  static const char DIGITS[] = "0123456789ABCDEF";
  size_t pos = 0;
  for (size_t i = 0; i < len && pos + 3 < out_size; i++) {
    out[pos++] = DIGITS[data[i] >> 4];
    out[pos++] = DIGITS[data[i] & 0x0F];
    out[pos++] = ' ';
  }
  out[pos > 0 ? pos - 1 : 0] = '\0';
  return out;
}

// ---------------------------------------------------------------------------
// Utility helpers
// ---------------------------------------------------------------------------

float LibreveeH7131::centi_f_to_c(uint16_t raw_f100) {
  return ((static_cast<float>(raw_f100) / 100.0f) - 32.0f) / 1.8f;
}

uint16_t LibreveeH7131::c_to_centi_f(float temp_c) {
  const float clamped_c = std::max(TARGET_MIN_C, std::min(TARGET_MAX_C, temp_c));
  const long raw = std::lround((clamped_c * 1.8f + 32.0f) * 100.0f);
  if (raw < TARGET_MIN_F100) {
    return TARGET_MIN_F100;
  }
  if (raw > TARGET_MAX_F100) {
    return TARGET_MAX_F100;
  }
  return static_cast<uint16_t>(raw);
}

uint8_t LibreveeH7131::calc_checksum(const uint8_t *buf, size_t len) {
  uint32_t sum = 0;
  for (size_t i = 0; i < len; i++) {
    sum += buf[i];
  }
  return static_cast<uint8_t>(sum & 0xFF);
}

// ---------------------------------------------------------------------------
// Hub lifecycle
// ---------------------------------------------------------------------------

void LibreveeH7131::setup() {
  const uint32_t now = millis();
  this->last_heartbeat_ms_ = now;
  this->last_status_poll_ms_ = now;
  this->last_ver_query_ms_ = now;
  this->last_auto_eval_ms_ = now;
  this->last_stage_change_ms_ = now;
  this->onboard_temp_rx_ms_ = now;
  this->last_blind_idle_ms_ = now;
  this->last_tx_ms_ = now - this->tx_spacing_ms_;

#ifdef USE_BINARY_SENSOR
  if (this->mcu_connected_bs_ != nullptr) {
    this->mcu_connected_bs_->publish_state(false);
  }
#endif
#ifdef USE_TEXT_SENSOR
  if (this->night_light_custom_ts_ != nullptr) {
    this->night_light_custom_ts_->publish_state(this->night_light_custom_.spec_string());
  }
#if defined(USE_LIBRETINY) && defined(USE_LIBREVEE_H7131_FLASH_BACKUP)
  if (this->flash_backup_status_ts_ != nullptr && this->flash_backup_.configured()) {
    this->flash_backup_status_ts_->publish_state("idle");
  }
#endif
#endif
#ifdef USE_LIGHT
  if (this->night_light_ != nullptr && !this->ddp_listener_registered_) {
    this->night_light_->add_remote_values_listener(&this->ddp_light_listener_);
    this->ddp_listener_registered_ = true;
  }
#endif

  // Initial MCU handshake: first heartbeat (0x00), status poll, temp poll, MCU SW version query
  const uint8_t hb0 = 0x00;
  this->heartbeat_sent_first_ = true;
  this->heartbeat_seq_ = 1;
  this->enqueue_frame_(CMD_HEARTBEAT, &hb0, 1, false);
  this->enqueue_frame_(CMD_STATUS_POLL, nullptr, 0, true);
  this->enqueue_frame_(CMD_TEMP_POLL, nullptr, 0, true);
  const uint8_t ver_sw = 0x01;
  this->enqueue_frame_(CMD_MCU_VERSION, &ver_sw, 1, true);
}

void LibreveeH7131::dump_config() {
  ESP_LOGCONFIG(TAG, "Librevee H7131 Hub:");
  ESP_LOGCONFIG(TAG, "  Status poll interval: %u ms", this->status_interval_ms_);
  ESP_LOGCONFIG(TAG, "  Heartbeat interval: %u ms", this->heartbeat_interval_ms_);
  ESP_LOGCONFIG(TAG, "  TX spacing: %u ms", this->tx_spacing_ms_);
  ESP_LOGCONFIG(TAG, "  Wi-Fi LED sync: %s", YESNO(this->wifi_led_sync_));
  const char *prof = "balanced";
  if (this->auto_profile_ == AUTO_PROFILE_GENTLE) {
    prof = "gentle";
  } else if (this->auto_profile_ == AUTO_PROFILE_FAST) {
    prof = "fast";
  }
  ESP_LOGCONFIG(TAG, "  Auto profile: %s (hysteresis=%.2f°C, stage_hold=%u ms)", prof,
                this->auto_hysteresis_c_, this->auto_stage_hold_ms_);
  if (this->ddp_enabled_) {
    ESP_LOGCONFIG(TAG, "  Night light DDP: YES (UDP %u, lease=%" PRIu32 " ms)", this->ddp_port_,
                  this->ddp_.lease_ms());
  } else {
    ESP_LOGCONFIG(TAG, "  Night light DDP: NO");
  }
#if defined(USE_LIBRETINY) && defined(USE_LIBREVEE_H7131_FLASH_BACKUP)
  ESP_LOGCONFIG(TAG, "  Flash backup: %s", this->flash_backup_.configured() ? "configured" : "off");
#else
  ESP_LOGCONFIG(TAG, "  Flash backup: off");
#endif
}

void LibreveeH7131::loop() {
  const uint32_t now = millis();

  this->poll_rx_(now);

  // Periodic rolling F0 heartbeat
  if (now - this->last_heartbeat_ms_ >= this->heartbeat_interval_ms_) {
    this->last_heartbeat_ms_ = now;
    uint8_t hb = 0x00;
    if (this->heartbeat_sent_first_) {
      hb = this->heartbeat_seq_;
      this->heartbeat_seq_ = (this->heartbeat_seq_ == 0xFF) ? 1 : static_cast<uint8_t>(this->heartbeat_seq_ + 1);
    } else {
      this->heartbeat_sent_first_ = true;
      this->heartbeat_seq_ = 1;
    }
    this->enqueue_frame_(CMD_HEARTBEAT, &hb, 1, true);
  }

  // Periodic F1 status + 0x16 onboard thermistor poll
  if (now - this->last_status_poll_ms_ >= this->status_interval_ms_) {
    this->last_status_poll_ms_ = now;
    this->enqueue_frame_(CMD_STATUS_POLL, nullptr, 0, true);
    this->enqueue_frame_(CMD_TEMP_POLL, nullptr, 0, true);
  }

  // Retry F7 MCU firmware version until answered
  if (!this->mcu_version_received_ && this->mcu_connected_ &&
      (now - this->last_ver_query_ms_ >= 10000)) {
    this->last_ver_query_ms_ = now;
    const uint8_t ver_sw = 0x01;
    this->enqueue_frame_(CMD_MCU_VERSION, &ver_sw, 1, true);
  }

  // MCU link and status freshness (3x status interval, minimum 15s). The link counts any
  // valid frame; the status must be an F1/F2 frame, because only those carry the power
  // state and the safety flags.
  const uint32_t timeout_ms = this->mcu_timeout_ms_();
  if (this->mcu_connected_ && (now - this->last_rx_valid_ms_ > timeout_ms)) {
    this->mcu_connected_ = false;
    ESP_LOGW(TAG, "MCU communication timed out");
#ifdef USE_BINARY_SENSOR
    if (this->mcu_connected_bs_ != nullptr) {
      this->mcu_connected_bs_->publish_state(false);
    }
#endif
  }
  if (this->has_status_ && (now - this->last_status_rx_ms_ > timeout_ms)) {
    // Everything decoded so far is stale: no heat may be commanded until a fresh status
    // arrives. The MCU may still hear us, so tell it to stop heating in Auto.
    ESP_LOGW(TAG, "MCU status is stale; heat commands are blocked");
    this->has_status_ = false;
    this->cancel_mode_retries_();
    this->gear_cmd_ = 0;
    this->idle_tx_due_ = true;
    this->last_blind_idle_ms_ = now;
  }

  // Expire the onboard temperature once the MCU stops delivering valid readings, so the
  // Auto controller never regulates on a stale value.
  if (!std::isnan(this->onboard_temp_c_) && (now - this->onboard_temp_rx_ms_ > timeout_ms)) {
    ESP_LOGW(TAG, "Onboard temperature is stale; treating it as unknown");
    this->onboard_temp_c_ = NAN;
#ifdef USE_SENSOR
    if (this->temperature_sensor_ != nullptr) {
      this->temperature_sensor_->publish_state(NAN);
    }
#endif
    this->publish_climate_();
  }

  // Sync Wi-Fi status to top-panel Wi-Fi LED (0xF3)
  if (this->wifi_led_sync_ && this->mcu_connected_) {
    this->update_wifi_led_(now);
  }

  // Run staged Auto heat output controller every 2s
  if (now - this->last_auto_eval_ms_ >= 2000) {
    this->last_auto_eval_ms_ = now;
    this->update_auto_controller_(now);
    this->service_unwatched_heat_(now);
  }

  this->service_off_(now);
  this->service_mode_(now);
  this->flush_tx_queue_(now);

  if (this->ddp_enabled_) {
    this->ddp_loop_(now);
  }
#if defined(USE_LIBRETINY) && defined(USE_LIBREVEE_H7131_FLASH_BACKUP)
  this->flash_backup_.loop(now);
#ifdef USE_TEXT_SENSOR
  std::string fb_status;
  if (this->flash_backup_.take_status(fb_status) && this->flash_backup_status_ts_ != nullptr) {
    this->flash_backup_status_ts_->publish_state(fb_status);
  }
#endif
#endif
}

// ---------------------------------------------------------------------------
// TX queue & wire transmission (150 ms minimum spacing)
// ---------------------------------------------------------------------------

void LibreveeH7131::enqueue_frame_(uint8_t cmd, const uint8_t *payload, uint8_t len, bool dedupe) {
  if (len > MAX_PAYLOAD_LEN) {
    ESP_LOGW(TAG, "Dropping TX frame cmd=0x%02X: payload too long (%u)", cmd, len);
    return;
  }

  // Deduplicate pending frame for same command by updating its payload in place
  if (dedupe && this->tx_count_ > 0) {
    for (uint8_t i = 0; i < this->tx_count_; i++) {
      const uint8_t idx = (this->tx_head_ + i) % TX_QUEUE_CAPACITY;
      if (this->tx_queue_[idx].cmd == cmd) {
        this->tx_queue_[idx].len = len;
        if (len > 0 && payload != nullptr) {
          std::memcpy(this->tx_queue_[idx].data, payload, len);
        }
        return;
      }
    }
  }

  if (this->tx_count_ >= TX_QUEUE_CAPACITY) {
    // Drop oldest frame if full so newer user commands still go through
    ESP_LOGW(TAG, "TX queue full (%u), dropping oldest cmd=0x%02X", TX_QUEUE_CAPACITY,
             this->tx_queue_[this->tx_head_].cmd);
    this->tx_head_ = (this->tx_head_ + 1) % TX_QUEUE_CAPACITY;
    this->tx_count_--;
  }

  TxFrame &slot = this->tx_queue_[this->tx_tail_];
  slot.cmd = cmd;
  slot.len = len;
  if (len > 0 && payload != nullptr) {
    std::memcpy(slot.data, payload, len);
  }
  this->tx_tail_ = (this->tx_tail_ + 1) % TX_QUEUE_CAPACITY;
  this->tx_count_++;
}

void LibreveeH7131::flush_tx_queue_(uint32_t now) {
  if (now - this->last_tx_ms_ < this->tx_spacing_ms_) {
    return;
  }

  // Safety frames go ahead of the queue: power OFF first, then "stop heating".
  if (this->off_tx_due_) {
    this->send_off_now_(now);
    return;
  }
  if (this->idle_tx_due_) {
    this->send_idle_now_(now);
    return;
  }
  if (this->poll_tx_due_) {
    // A status poll that verifies a pending OFF or a mode change: it must not wait
    // behind ordinary traffic, or the answer would come too late to prevent a repeat.
    this->poll_tx_due_ = false;
    if (this->off_pending_ && this->off_poll_sent_ && !this->off_poll_txd_) {
      // Whatever is still unread was sent before this poll, so throw it away: only an
      // answer that arrives from here on may confirm the OFF.
      uint8_t stale;
      while (this->read_rx_byte_(&stale)) {
      }
      this->reset_rx_();
      this->off_poll_txd_ = true;
    }
    this->write_frame_(CMD_STATUS_POLL, nullptr, 0);
    this->last_tx_ms_ = now;
    return;
  }

  uint8_t pos = 0;
  if (!this->tx_pick_(now, &pos)) {
    return;
  }
  TxFrame frame = this->tx_take_(pos);

  if (frame.cmd == CMD_MODE) {
    this->mode_tx_queued_ = false;
    this->mode_retry_queued_ = false;
  }
  if (frame.cmd == CMD_AUTO_OUTPUT) {
    // Decided again at the moment of sending, from the readings as they are now: never
    // more than the controller wants, never more than the demand, idle if not permitted.
    frame.data[0] = 0x00;
    if (this->auto_heat_permitted_()) {
      frame.data[0] =
          std::min(this->gear_cmd_, this->auto_stage_for_(this->target_temp_c_ - this->auto_room_temp_c_()));
    }
  }
  const uint8_t arg = frame.len >= 1 ? frame.data[0] : 0x00;

  // Wire-level interlock: a power-on or heat-mode frame queued before a safety fault
  // appeared, before the status went stale or before an OFF was requested never goes out.
  // (Only ON is ever queued for CMD_POWER; OFF takes the path above.)
  const bool wants_heat = frame.cmd == CMD_POWER || (frame.cmd == CMD_MODE && arg != MCU_MODE_FAN);
  if (wants_heat && (!this->is_heating_allowed() || this->off_pending_)) {
    ESP_LOGW(TAG, "Dropping queued cmd=0x%02X arg=0x%02X: heating is not allowed right now", frame.cmd, arg);
    if (frame.cmd == CMD_MODE) {
      this->mode_tries_ = 0;
    }
    return;
  }
  if (frame.cmd == CMD_POWER) {
    this->power_on_unconfirmed_ = true;
    this->power_on_sent_ms_ = now;
    this->power_on_ever_sent_ = true;
  } else if (frame.cmd == CMD_AUTO_OUTPUT) {
    this->gear_last_tx_ = arg;
  }

  this->write_frame_(frame.cmd, frame.data, frame.len);
  this->last_tx_ms_ = now;
  if (frame.cmd == CMD_MODE) {
    // Follow every mode frame with a status poll: only a status that arrives after the
    // frame went out can confirm the mode (see service_mode_()).
    this->mode_sent_ms_ = now;
    this->mode_status_seen_ = false;
    this->poll_tx_due_ = true;
  }
}

// Heartbeat, polls, version query and the Wi-Fi LED never decide anything the user waits
// for, so a command goes ahead of them (the MCU tolerates seconds without a heartbeat: the
// stock firmware sends one every 15 s). Order among commands, and among routine frames,
// is kept. A mode frame is not eligible until MODE_AFTER_ON_MS after an ON frame.
bool LibreveeH7131::tx_pick_(uint32_t now, uint8_t *pos) const {
  const bool mode_held = this->power_on_ever_sent_ && now - this->power_on_sent_ms_ < MODE_AFTER_ON_MS;
  bool have_routine = false;
  uint8_t routine_pos = 0;
  for (uint8_t i = 0; i < this->tx_count_; i++) {
    const uint8_t cmd = this->tx_queue_[(this->tx_head_ + i) % TX_QUEUE_CAPACITY].cmd;
    if (cmd == CMD_MODE && mode_held) {
      continue;
    }
    const bool routine = cmd == CMD_HEARTBEAT || cmd == CMD_STATUS_POLL || cmd == CMD_TEMP_POLL ||
                         cmd == CMD_WIFI_LED || cmd == CMD_MCU_VERSION;
    if (!routine) {
      *pos = i;
      return true;
    }
    if (!have_routine) {
      have_routine = true;
      routine_pos = i;
    }
  }
  *pos = routine_pos;
  return have_routine;
}

TxFrame LibreveeH7131::tx_take_(uint8_t pos) {
  TxFrame frame = this->tx_queue_[(this->tx_head_ + pos) % TX_QUEUE_CAPACITY];
  for (uint8_t i = pos; i > 0; i--) {  // close the gap: everything ahead of it moves back one slot
    this->tx_queue_[(this->tx_head_ + i) % TX_QUEUE_CAPACITY] =
        this->tx_queue_[(this->tx_head_ + i - 1) % TX_QUEUE_CAPACITY];
  }
  this->tx_head_ = (this->tx_head_ + 1) % TX_QUEUE_CAPACITY;
  this->tx_count_--;
  return frame;
}

void LibreveeH7131::send_off_now_(uint32_t now) {
  this->off_tx_due_ = false;
  if (this->off_tx_count_ < UINT8_MAX) {
    this->off_tx_count_++;
  }
  this->off_ref_ms_ = now;
  this->off_poll_sent_ = false;
  this->off_poll_txd_ = false;
  this->off_seems_done_ = false;
  const uint8_t off = 0x00;
  this->write_frame_(CMD_POWER, &off, 1);
  this->last_tx_ms_ = now;
}

void LibreveeH7131::send_idle_now_(uint32_t now) {
  this->idle_tx_due_ = false;
  this->gear_last_tx_ = 0;
  const uint8_t idle = 0x00;
  this->write_frame_(CMD_AUTO_OUTPUT, &idle, 1);
  this->last_tx_ms_ = now;
}

void LibreveeH7131::write_frame_(uint8_t cmd, const uint8_t *payload, uint8_t len) {
  uint8_t wire[MAX_PAYLOAD_LEN + 6];
  wire[0] = FRAME_TX_HEAD;
  wire[1] = FRAME_TAG;
  wire[2] = cmd;
  wire[3] = 0x00;
  wire[4] = len;
  if (len > 0) {
    std::memcpy(&wire[5], payload, len);
  }
  const size_t body_len = static_cast<size_t>(len) + 5;
  wire[body_len] = calc_checksum(wire, body_len);

  this->write_array(wire, body_len + 1);
  [[maybe_unused]] char hex[MAX_PAYLOAD_LEN * 3 + 1];
  ESP_LOGV(TAG, "UART TX cmd=0x%02X len=%u [%s]", cmd, len, hex_(payload, len, hex, sizeof(hex)));
}

void LibreveeH7131::drop_queued_(uint8_t cmd) {
  uint8_t kept = 0;
  for (uint8_t i = 0; i < this->tx_count_; i++) {
    const TxFrame frame = this->tx_queue_[(this->tx_head_ + i) % TX_QUEUE_CAPACITY];
    if (frame.cmd != cmd) {
      this->tx_queue_[(this->tx_head_ + kept) % TX_QUEUE_CAPACITY] = frame;
      kept++;
    }
  }
  this->tx_count_ = kept;
  this->tx_tail_ = (this->tx_head_ + kept) % TX_QUEUE_CAPACITY;
}

uint32_t LibreveeH7131::mcu_timeout_ms_() const {
  return std::max<uint32_t>(this->status_interval_ms_ * 3, 15000);
}

void LibreveeH7131::on_shutdown() {
  // About to reboot, or a firmware transfer is about to block the loop (the YAML calls
  // this from ota.on_begin). Nothing regulates the heater meanwhile, so deliver a power
  // OFF that is not confirmed yet, and otherwise never leave an Auto heat gear latched in
  // the MCU whenever it could be in Auto. Both go through the normal bookkeeping, so the
  // state machine carries on correctly if the loop resumes (failed update): the OFF is
  // still confirmed, and the controller sets the Auto gear again.
  const uint32_t called = millis();
  const bool auto_requested = this->mode_want_ == MCU_MODE_AUTO &&
                              (this->mode_tries_ > 0 || this->mode_tx_queued_ ||
                               called - this->mode_sent_ms_ < AUTO_REQUEST_WINDOW_MS);
  const bool auto_possible = !this->has_status_ || this->power_on_recent_(called) || auto_requested ||
                             this->mcu_mode_ == MCU_MODE_AUTO;
  if (!this->off_pending_ && !auto_possible) {
    this->ddp_shutdown_();
    return;
  }
  const uint32_t since_tx = called - this->last_tx_ms_;
  if (since_tx < this->tx_spacing_ms_) {
    delay(this->tx_spacing_ms_ - since_tx);
  }
  if (this->off_pending_) {
    this->send_off_now_(millis());
  } else {
    this->send_idle_now_(millis());
  }
  this->flush();
  this->ddp_shutdown_();
}

// ---------------------------------------------------------------------------
// Confirmed intents: power OFF and operating mode are checked against what the MCU
// reports and sent again, on a timer, until they are confirmed
// ---------------------------------------------------------------------------

// True while an ON that went out moments ago may still be starting the heater. Only a
// status frame that shows it running ends this early; the MCU's echo of the ON does not.
bool LibreveeH7131::power_on_recent_(uint32_t now) {
  if (this->power_on_unconfirmed_ && now - this->power_on_sent_ms_ >= POWER_ON_CONFIRM_MS) {
    this->power_on_unconfirmed_ = false;
  }
  return this->power_on_unconfirmed_;
}

void LibreveeH7131::service_off_(uint32_t now) {
  this->power_on_recent_(now);
  if (!this->off_pending_ || this->off_tx_due_) {
    return;
  }
  if (this->off_seems_done_ && !this->power_on_recent_(now)) {
    // The start-up window is over: ask again, and repeat the OFF if "not running" is not
    // confirmed afresh.
    this->off_seems_done_ = false;
    this->off_ref_ms_ = now;
    this->off_poll_sent_ = false;
    this->off_poll_txd_ = false;
  }
  const uint32_t waited = now - this->off_ref_ms_;
  if (!this->off_poll_sent_ && waited >= OFF_CONFIRM_MS) {
    // Give the MCU time to act, then ask for a status that cannot predate the request /
    // the last OFF frame (flush_tx_queue_() discards everything older when it goes out).
    this->off_poll_sent_ = true;
    this->poll_tx_due_ = true;
  }
  if (this->off_tx_count_ == 0) {
    // The heater looked off, so no OFF went out yet. No confirmation in time: send it.
    if (waited >= OFF_VERIFY_MS) {
      this->off_tx_due_ = true;
    }
    return;
  }
  // Sent but not confirmed: repeat on a timer, unless the MCU already reports "not
  // running" and we are only waiting out a possible start-up. The attempts are capped (an
  // MCU that ignores six OFFs will not obey a seventh); the request stays pending and
  // keeps blocking all heat, and a new OFF request re-arms it.
  if (this->off_seems_done_ || this->off_tx_count_ >= OFF_MAX_TRIES) {
    return;
  }
  if (waited >= (this->off_tx_count_ < OFF_FAST_TRIES ? OFF_RETRY_MS : OFF_SLOW_RETRY_MS)) {
    this->off_tx_due_ = true;
  }
}

void LibreveeH7131::on_power_report_(bool running, bool echo, uint32_t now) {
  if (running != this->appliance_running_) {
    this->last_wifi_led_state_ = 0xFF;  // the MCU redraws its panel: send the Wi-Fi LED again
  }
  this->appliance_running_ = running;
  if (running && !echo) {
    this->power_on_unconfirmed_ = false;
  }
  if (!this->off_pending_) {
    return;
  }
  if (running) {
    // Before any OFF went out, this answers "is it really off?": no, so send it now.
    // Afterwards service_off_() repeats the OFF on its timer.
    this->off_seems_done_ = false;
    if (this->off_tx_count_ == 0) {
      this->off_tx_due_ = true;
    }
    return;
  }
  // "Not running" counts when it is the MCU's echo of our OFF, or a status that arrived
  // after the verification poll went out (never one that was already waiting to be read).
  if (!(echo && this->off_tx_count_ > 0) && !this->off_poll_txd_) {
    return;
  }
  if (this->power_on_recent_(now)) {
    // An ON went out moments ago, so the heater may merely not have started yet: keep
    // the OFF pending until that window has passed.
    this->off_seems_done_ = true;
    return;
  }
  this->off_pending_ = false;
  this->off_tx_due_ = false;
}

void LibreveeH7131::cancel_mode_retries_() {
  if (this->mode_retry_queued_) {
    this->drop_queued_(CMD_MODE);
    this->mode_retry_queued_ = false;
    this->mode_tx_queued_ = false;
  }
  this->mode_tries_ = 0;
}

void LibreveeH7131::service_mode_(uint32_t now) {
  // A lost mode frame must not leave the heater in another (hotter) mode than asked.
  // Some time after the frame went out, a status that arrived after it must show the
  // requested mode; otherwise the frame is sent again, a few times at most.
  if (this->mode_tries_ == 0 || this->mode_tx_queued_ || now - this->mode_sent_ms_ < MODE_CONFIRM_MS) {
    return;
  }
  if (this->mode_status_seen_ && this->mcu_mode_ == this->mode_want_) {
    this->mode_tries_ = 0;
    return;
  }
  this->mode_tries_--;
  this->mode_tx_queued_ = true;
  this->mode_retry_queued_ = true;
  this->enqueue_frame_(CMD_MODE, &this->mode_want_, 1, true);
}

// Low, Medium and High heat until something ends them, and what does (a thermostat automation, a
// person with the app) sits in Home Assistant. When that has been gone for UNWATCHED_HEAT_MS, the
// heater goes on in Auto, which holds the target on its own sensor. Asked for until the MCU reports
// it. A level chosen at the panel during the outage is somebody's own choice and stays.
void LibreveeH7131::service_unwatched_heat_(uint32_t now) {
#ifdef USE_API
  if (!this->has_status_) {
    return;
  }
  const uint8_t level = this->appliance_running_ && this->mcu_mode_ <= MCU_MODE_HIGH ? this->mcu_mode_ : 0;
  const bool connected = api::global_api_server != nullptr && api::global_api_server->is_connected(true);
  if (connected || this->watched_level_ == 0xFF) {
    this->watched_level_ = level;
    this->watched_ms_ = now;
    return;
  }
  if (level != this->watched_level_) {
    this->watched_level_ = 0;
    return;
  }
  if (level == 0 || now - this->watched_ms_ < UNWATCHED_HEAT_MS || this->mode_tries_ > 0 || this->mode_tx_queued_ ||
      !this->is_heating_allowed() || this->off_pending_) {
    return;
  }
  ESP_LOGW(TAG, "Home Assistant is gone while heating at a fixed level: going on in Auto (target %.1f°C)",
           this->target_temp_c_);
  this->set_mode(MCU_MODE_AUTO);
#endif
}

// ---------------------------------------------------------------------------
// Non-blocking RX parser (with 10 s partial-tail timeout)
// ---------------------------------------------------------------------------

void LibreveeH7131::reset_rx_() {
  this->rx_state_ = RX_WAIT_AA;
  this->rx_cmd_ = 0;
  this->rx_len_ = 0;
  this->rx_idx_ = 0;
}

// One byte from the UART ring. LibreTiny's RingBufferN keeps its element count in a plain
// int that the RX interrupt increments and read_char() decrements (load, subtract, store)
// with no lock. An interrupt landing between the load and the store loses its increment, and
// the reader then stays one byte behind: the last byte of a frame (its checksum) is held
// back until the next frame starts, so status arrives up to a second late. Masking
// interrupts for the available()/read_byte() pair makes the decrement atomic. (Lamp fix
// 8a7ab65; the heater runs at 9600 baud, so it is rarer here, but it is the same driver.)
bool LibreveeH7131::read_rx_byte_(uint8_t *byte) {
  InterruptLock lock;
  return this->available() > 0 && this->read_byte(byte);
}

void LibreveeH7131::poll_rx_(uint32_t now) {
  if (this->rx_state_ != RX_WAIT_AA && (now - this->rx_last_byte_ms_ > RX_PARTIAL_TIMEOUT_MS)) {
    ESP_LOGW(TAG, "RX partial frame timed out in state %u; resetting parser",
             static_cast<unsigned>(this->rx_state_));
    this->reset_rx_();
  }

  uint8_t byte = 0;
  while (this->read_rx_byte_(&byte)) {
    this->rx_last_byte_ms_ = now;

    switch (this->rx_state_) {
      case RX_WAIT_AA:
        if (byte == FRAME_RX_HEAD) {
          this->rx_buf_[0] = byte;
          this->rx_state_ = RX_WAIT_10;
        }
        break;

      case RX_WAIT_10:
        if (byte == FRAME_TAG) {
          this->rx_buf_[1] = byte;
          this->rx_state_ = RX_READ_CMD;
        } else if (byte == FRAME_RX_HEAD) {
          this->rx_buf_[0] = byte;
          this->rx_state_ = RX_WAIT_10;
        } else {
          this->reset_rx_();
        }
        break;

      case RX_READ_CMD:
        this->rx_cmd_ = byte;
        this->rx_buf_[2] = byte;
        this->rx_state_ = RX_READ_LEN_HI;
        break;

      case RX_READ_LEN_HI:
        this->rx_len_ = static_cast<uint16_t>(byte) << 8;
        this->rx_buf_[3] = byte;
        this->rx_state_ = RX_READ_LEN_LO;
        break;

      case RX_READ_LEN_LO:
        this->rx_len_ |= byte;
        this->rx_buf_[4] = byte;
        if (this->rx_len_ > MAX_PAYLOAD_LEN) {
          ESP_LOGW(TAG, "RX invalid payload len=%u for cmd=0x%02X", this->rx_len_, this->rx_cmd_);
          this->reset_rx_();
        } else if (this->rx_len_ == 0) {
          this->rx_idx_ = 0;
          this->rx_state_ = RX_READ_CHK;
        } else {
          this->rx_idx_ = 0;
          this->rx_state_ = RX_READ_PAYLOAD;
        }
        break;

      case RX_READ_PAYLOAD:
        this->rx_buf_[5 + this->rx_idx_] = byte;
        this->rx_idx_++;
        if (this->rx_idx_ >= this->rx_len_) {
          this->rx_state_ = RX_READ_CHK;
        }
        break;

      case RX_READ_CHK: {
        const size_t body_len = static_cast<size_t>(this->rx_len_) + 5;
        const uint8_t expected = calc_checksum(this->rx_buf_, body_len);
        if (byte == expected) {
          this->dispatch_frame_(this->rx_cmd_, &this->rx_buf_[5], this->rx_len_, now);
        } else {
          ESP_LOGW(TAG, "RX checksum mismatch cmd=0x%02X len=%u got=0x%02X exp=0x%02X",
                   this->rx_cmd_, this->rx_len_, byte, expected);
        }
        this->reset_rx_();
        break;
      }
    }
  }
}

// ---------------------------------------------------------------------------
// Frame dispatch & status parsing
// ---------------------------------------------------------------------------

void LibreveeH7131::dispatch_frame_(uint8_t cmd, const uint8_t *payload, uint16_t len, uint32_t now) {
  this->last_rx_valid_ms_ = now;
  if (!this->mcu_connected_) {
    this->mcu_connected_ = true;
    ESP_LOGI(TAG, "MCU connected");
#ifdef USE_BINARY_SENSOR
    if (this->mcu_connected_bs_ != nullptr) {
      this->mcu_connected_bs_->publish_state(true);
    }
#endif
    // Force Wi-Fi LED refresh upon reconnect
    this->last_wifi_led_state_ = 0xFF;
  }

  [[maybe_unused]] char hex[MAX_PAYLOAD_LEN * 3 + 1];
  ESP_LOGV(TAG, "UART RX cmd=0x%02X len=%u [%s]", cmd, len,
           hex_(payload, std::min<size_t>(len, MAX_PAYLOAD_LEN), hex, sizeof(hex)));

  switch (cmd) {
    case CMD_HEARTBEAT:
      // MCU replies 0x00 on first boot heartbeat, 0x01 thereafter
      if (len >= 1 && payload[0] == 0x00) {
        ESP_LOGD(TAG, "MCU reported first boot heartbeat; polling full status & version");
        this->enqueue_frame_(CMD_STATUS_POLL, nullptr, 0, true);
        this->enqueue_frame_(CMD_TEMP_POLL, nullptr, 0, true);
        const uint8_t ver_sw = 0x01;
        this->enqueue_frame_(CMD_MCU_VERSION, &ver_sw, 1, true);
      }
      break;

    case CMD_STATUS_POLL:
      if (len == 14) {
        this->parse_status_14_(payload, now);
      }
      break;

    case CMD_STATUS_PUSH:
      if (len == 14) {
        this->parse_status_14_(payload, now);
      }
      // No reply. A zero-length F2 is NOT an acknowledgement: the MCU switches the heater
      // off when it receives one (found on hardware, MCU 1.00.02).
      break;

    case CMD_TEMP_POLL:
      if (len >= 2) {
        const uint16_t raw = (static_cast<uint16_t>(payload[0]) << 8) | payload[1];
        if (raw == 0xFFFF || raw < TEMP_VALID_MIN_F100 || raw > TEMP_VALID_MAX_F100) {
          ESP_LOGW(TAG, "Ignoring invalid onboard temperature raw=0x%04X (%u)", raw, raw);
        } else {
          const float temp_c = centi_f_to_c(raw);
          this->onboard_temp_c_ = temp_c;
          this->onboard_temp_rx_ms_ = now;
#ifdef USE_SENSOR
          if (this->temperature_sensor_ != nullptr) {
            this->temperature_sensor_->publish_state(temp_c);
          }
#endif
          this->publish_climate_();
        }
      }
      break;

    case CMD_MCU_VERSION:
      if (len >= 4 && payload[0] == 0x01) {
        char buf[20];
        if (payload[1] > 9) {
          std::snprintf(buf, sizeof(buf), "%02u.%02u.%02u", payload[1], payload[2], payload[3]);
        } else {
          std::snprintf(buf, sizeof(buf), "%u.%02u.%02u", payload[1], payload[2], payload[3]);
        }
        this->mcu_fw_version_ = buf;
        this->mcu_version_received_ = true;
        ESP_LOGI(TAG, "MCU firmware version: %s", buf);
#ifdef USE_TEXT_SENSOR
        if (this->mcu_fw_version_ts_ != nullptr) {
          this->mcu_fw_version_ts_->publish_state(this->mcu_fw_version_);
        }
#endif
      }
      break;

    case CMD_POWER:
      if (len >= 1) {
        // NEVER echo 01 00 back on OFF: repeating OFF restarts MCU fan cooldown!
        this->on_power_report_(payload[0] != 0, true, now);
#ifdef USE_BINARY_SENSOR
        if (this->appliance_running_bs_ != nullptr) {
          this->appliance_running_bs_->publish_state(this->appliance_running_);
        }
#endif
        this->publish_climate_();
      }
      break;

    case CMD_MODE:
      if (len >= 1 && payload[0] >= MCU_MODE_LOW && payload[0] <= MCU_MODE_AUTO) {
        this->mcu_mode_ = payload[0];
        this->publish_climate_();
      }
      break;

    case CMD_SWING:
      if (len >= 1) {
        this->oscillation_ = (payload[0] != 0);
        this->publish_switches_();
        this->publish_climate_();
      }
      break;

    case CMD_SHUTDOWN_TIMER:
      if (len >= 2) {
        const uint16_t mins =
            std::min<uint16_t>(1440, static_cast<uint16_t>(((payload[0] << 8) | payload[1]) & 0x7FFF));
        this->shutdown_timer_min_ = mins;
#ifdef USE_NUMBER
        if (this->shutdown_timer_number_ != nullptr) {
          this->shutdown_timer_number_->publish_state(static_cast<float>(mins));
        }
#endif
      }
      break;

    case CMD_CHILD_LOCK:
      if (len >= 1) {
        this->child_lock_ = (payload[0] != 0);
        this->publish_switches_();
      }
      break;

    case CMD_DISPLAY_SLEEP:
      if (len >= 1) {
        this->on_display_sleep_report_(payload[0] != 0, now);
        this->publish_switches_();
      }
      break;

    case CMD_AUTO_OUTPUT:
      if (len >= 1 && payload[0] <= 3) {
        this->auto_output_ = payload[0];
        this->publish_climate_();
      }
      break;

    case CMD_TARGET_TEMP:
      if (len >= 2) {
        const uint16_t raw = (static_cast<uint16_t>(payload[0]) << 8) | payload[1];
        // Boot-zero protection: ignore 0 or out-of-range MCU boot targets
        if (raw >= TARGET_MIN_F100 && raw <= TARGET_MAX_F100) {
          this->target_temp_c_ = centi_f_to_c(raw);
          this->publish_climate_();
        } else {
          ESP_LOGD(TAG, "Ignoring MCU target temp raw=%u (boot-zero/out-of-range protection)", raw);
        }
      }
      break;

    default:
      ESP_LOGV(TAG, "Unhandled UART RX cmd=0x%02X len=%u", cmd, len);
      break;
  }
}

void LibreveeH7131::parse_status_14_(const uint8_t *p, uint32_t now) {
  this->has_status_ = true;
  this->last_status_rx_ms_ = now;

  this->on_power_report_(p[0] != 0, false, now);
  if (p[1] >= MCU_MODE_LOW && p[1] <= MCU_MODE_AUTO) {
    this->mcu_mode_ = p[1];
    if (this->mode_tries_ > 0 && !this->mode_tx_queued_ && now - this->mode_sent_ms_ >= MODE_SETTLE_MS) {
      this->mode_status_seen_ = true;
    }
  }
  if (p[2] <= 3) {
    this->auto_output_ = p[2];
  }

  const uint8_t func = p[3];
  this->child_lock_ = (func & FUNC_CHILD_LOCK) != 0;
  this->oscillation_ = (func & FUNC_OSCILLATION) != 0;
  this->on_display_sleep_report_((func & FUNC_DISPLAY_SLEEP) != 0, now);
  this->display_temp_awake_ = (func & FUNC_DISPLAY_TEMP_AWAKE) != 0;

  // F2[5..6]: shutdown timer remaining (BE16 minutes, lower 15 bits, 0..1440)
  const uint16_t raw_timer = (static_cast<uint16_t>(p[5]) << 8) | p[6];
  this->shutdown_timer_min_ = std::min<uint16_t>(1440, static_cast<uint16_t>(raw_timer & 0x7FFF));

  // F2[11..12]: 24h auto-shutdown cutoff remaining (BE16 minutes)
  this->cutoff_remaining_min_ = (static_cast<uint16_t>(p[11]) << 8) | p[12];

  // F2[13]: warning & panel interaction flags
  const uint8_t warn_byte = p[13];
  this->warnings_raw_ = warn_byte;
  const bool prev_inhibited = this->control_inhibited_;
  this->control_inhibited_ = (warn_byte & WARN_INHIBIT_MASK) != 0;

  if (this->control_inhibited_ && !prev_inhibited) {
    ESP_LOGW(TAG, "Safety fault active (F2[13]=0x%02X): heating control inhibited", warn_byte);
  } else if (!this->control_inhibited_ && prev_inhibited) {
    ESP_LOGI(TAG, "Safety faults cleared (F2[13]=0x%02X)", warn_byte);
  }

  // Overheat / tip-over while running: switch the heater off as well, so it cannot
  // resume heating on its own once the fault clears. It stays off until someone turns
  // it on again.
  if ((warn_byte & WARN_SHUTDOWN_MASK) != 0 && this->appliance_running_ && !this->off_pending_) {
    ESP_LOGW(TAG, "Overheat or tip-over reported (F2[13]=0x%02X): switching the heater off", warn_byte);
    this->set_power(false);
  }

  // Bit 7 (0x80) = front-panel key interaction event (NOT a fault!)
  if ((warn_byte & WARN_PANEL_INTERACTION) != 0) {
    this->cancel_mode_retries_();  // someone is using the panel: never replay our mode over theirs
    ESP_LOGD(TAG, "Front-panel interaction detected (F2[13] bit 7)");
#ifdef USE_EVENT
    if (this->panel_interaction_event_ != nullptr) {
      this->panel_interaction_event_->trigger("pressed");
    }
#endif
  }

  // F2[4]: the light button. Like bit 7, it is set in exactly one frame per press.
  const bool light_key = p[4] != 0;
  if (light_key || (warn_byte & WARN_PANEL_INTERACTION) != 0) {
    this->on_key_press_(light_key, now);
  }

  this->publish_all_entities_();
}

void LibreveeH7131::publish_all_entities_() {
  this->publish_switches_();
  this->publish_warnings_(this->warnings_raw_);

#ifdef USE_BINARY_SENSOR
  if (this->appliance_running_bs_ != nullptr) {
    this->appliance_running_bs_->publish_state(this->appliance_running_);
  }
  if (this->display_temp_awake_bs_ != nullptr) {
    this->display_temp_awake_bs_->publish_state(this->display_temp_awake_);
  }
#endif

#ifdef USE_NUMBER
  if (this->shutdown_timer_number_ != nullptr) {
    this->shutdown_timer_number_->publish_state(static_cast<float>(this->shutdown_timer_min_));
  }
#endif

#ifdef USE_SENSOR
  if (this->cutoff_remaining_sensor_ != nullptr) {
    this->cutoff_remaining_sensor_->publish_state(static_cast<float>(this->cutoff_remaining_min_));
  }
  if (this->warnings_raw_sensor_ != nullptr) {
    this->warnings_raw_sensor_->publish_state(static_cast<float>(this->warnings_raw_));
  }
#endif

  this->publish_climate_();
}

void LibreveeH7131::publish_switches_() {
#ifdef USE_SWITCH
  if (this->child_lock_switch_ != nullptr) {
    this->child_lock_switch_->publish_state(this->child_lock_);
  }
  if (this->display_sleep_switch_ != nullptr) {
    this->display_sleep_switch_->publish_state(this->display_sleep_);
  }
  if (this->oscillation_switch_ != nullptr) {
    this->oscillation_switch_->publish_state(this->oscillation_);
  }
#endif
}

void LibreveeH7131::publish_warnings_(uint8_t raw_flags) {
#ifdef USE_BINARY_SENSOR
  if (this->overheat_bs_ != nullptr) {
    this->overheat_bs_->publish_state((raw_flags & WARN_OVERHEAT) != 0);
  }
  if (this->auto_shutdown_24h_bs_ != nullptr) {
    this->auto_shutdown_24h_bs_->publish_state((raw_flags & WARN_AUTO_SHUTDOWN_24H) != 0);
  }
  if (this->tip_over_bs_ != nullptr) {
    this->tip_over_bs_->publish_state((raw_flags & WARN_TIP_OVER) != 0);
  }
  if (this->sensor_fault_bs_ != nullptr) {
    this->sensor_fault_bs_->publish_state((raw_flags & WARN_SENSOR_FAULT) != 0);
  }
  if (this->safety_guard_bs_ != nullptr) {
    this->safety_guard_bs_->publish_state((raw_flags & WARN_SAFETY_GUARD) != 0);
  }
  if (this->control_inhibited_bs_ != nullptr) {
    this->control_inhibited_bs_->publish_state(this->control_inhibited_);
  }
#endif
}

void LibreveeH7131::publish_climate_() {
#ifdef USE_CLIMATE
  if (this->climate_ != nullptr) {
    this->climate_->sync_from_hub();
  }
#endif
}

// ---------------------------------------------------------------------------
// Wi-Fi LED (CMD_WIFI_LED = 0xF3), panel keys & night mode
// ---------------------------------------------------------------------------

bool LibreveeH7131::connection_ok_(uint32_t now) {
#ifdef USE_NETWORK
  if (!network::is_connected()) {
    return false;
  }
#endif
#ifdef USE_API
  if (api::global_api_server != nullptr && api::global_api_server->is_connected(true)) {
    this->ha_seen_ = true;
    this->ha_seen_ms_ = now;
  } else if (this->ha_seen_ && now - this->ha_seen_ms_ >= WIFI_LED_HA_LOST_MS) {
    return false;
  }
#endif
  return true;
}

void LibreveeH7131::update_wifi_led_(uint32_t now) {
  const bool ok = this->connection_ok_(now);
  const uint8_t desired = this->display_sleep_ ? WIFI_LED_OFF : (ok ? WIFI_LED_ON : WIFI_LED_BLINK);
  if (desired == this->last_wifi_led_state_ && now - this->last_wifi_led_ms_ < WIFI_LED_REFRESH_MS) {
    return;
  }
  this->last_wifi_led_state_ = desired;
  this->last_wifi_led_ms_ = now;
  this->enqueue_frame_(CMD_WIFI_LED, &desired, 1, true);
}

void LibreveeH7131::on_key_press_(bool light_key, uint32_t now) {
  if (this->display_sleep_) {
    // The MCU itself ignores the key and only lights the panel for 15 s. Here it ends night mode.
    if (now - this->display_sleep_since_ms_ >= NIGHT_MODE_GUARD_MS) {
      this->set_display_sleep(false);
    }
    this->light_presses_ = 0;
    return;
  }
  if (!light_key) {
    return;
  }

  if (this->light_presses_ == 3 || now - this->light_press_ms_ > MULTI_PRESS_MS) {
    this->light_presses_ = 0;
  }
#ifdef USE_LIGHT
  if (this->light_presses_ == 0 && this->night_light_ != nullptr) {
    this->light_before_press_ = this->night_light_state_();
  }
#endif
  this->light_press_ms_ = now;
  this->light_presses_++;
  static const char *const TYPES[] = {"pressed", "double_pressed", "triple_pressed"};
  ESP_LOGI(TAG, "Light button: %s", TYPES[this->light_presses_ - 1]);
#ifdef USE_EVENT
  if (this->light_button_event_ != nullptr) {
    this->light_button_event_->trigger(TYPES[this->light_presses_ - 1]);
  }
#endif

#ifdef USE_LIGHT
  // Every press acts at once; the second and third take back what the ones before them did.
  if (this->night_light_ == nullptr || this->light_looks_.empty()) {
    return;
  }
  if (this->light_presses_ == 1) {
    this->night_light_->toggle().perform();
  } else if (this->light_presses_ == 2) {
    this->next_light_look_();
  } else {
    this->set_display_sleep(true);
  }
#endif
}

void LibreveeH7131::next_light_look_() {
#ifdef USE_LIGHT
  const size_t count = this->light_looks_.size();
  // Go on from the effect that was running before the presses, also when it was chosen elsewhere.
  if (this->light_before_press_.effect != 0) {
    for (size_t i = 0; i < count; i++) {
      const char *effect = this->light_looks_[i].effect;
      if (effect != nullptr &&
          this->night_light_->get_effect_index(effect, std::strlen(effect)) == this->light_before_press_.effect) {
        this->light_look_ = i;
      }
    }
  }
  for (size_t step = 0; step < count; step++) {
    this->light_look_ = (this->light_look_ + 1) % count;
    const LightLook &look = this->light_looks_[this->light_look_];
    uint32_t effect = 0;
    if (look.effect != nullptr) {
      effect = this->night_light_->get_effect_index(look.effect, std::strlen(look.effect));
      if (effect == 0) {
        continue;  // not one of this light's effects
      }
    }
    auto call = this->night_light_->turn_on();
    call.set_effect(effect);
    if (look.rgb != 0) {
      const float r = static_cast<float>((look.rgb >> 16) & 0xFF) / 255.0f;
      const float g = static_cast<float>((look.rgb >> 8) & 0xFF) / 255.0f;
      const float b = static_cast<float>(look.rgb & 0xFF) / 255.0f;
      const float max_c = std::max(r, std::max(g, b));
      call.set_rgb(r / max_c, g / max_c, b / max_c);
      call.set_color_brightness(max_c);
    }
    call.perform();
    return;
  }
#endif
}

void LibreveeH7131::on_display_sleep_report_(bool sleeping, uint32_t now) {
  const bool changed = this->display_sleep_known_ && sleeping != this->display_sleep_;
  this->display_sleep_known_ = true;
  this->display_sleep_ = sleeping;
  if (!changed) {
    return;
  }
  this->display_sleep_since_ms_ = now;
#ifdef USE_LIGHT
  if (this->night_light_ == nullptr) {
    return;
  }
  if (sleeping) {
    // Started with three presses: the first two changed the light, so go by what it was before them.
    const bool by_button = this->light_presses_ == 3 && now - this->light_press_ms_ < 3 * MULTI_PRESS_MS;
    const NightLightState before = by_button ? this->light_before_press_ : this->night_light_state_();
    auto call = this->night_light_->make_call();
    call.from_light_color_values(before.values);
    call.set_state(false);
    call.perform();
    this->night_mode_effect_ = before.effect;
    this->night_mode_resume_ = before.values.is_on();  // after perform(), which reports a change of the light
  } else if (this->night_mode_resume_) {
    this->night_mode_resume_ = false;
    auto call = this->night_light_->turn_on();
    call.set_effect(this->night_mode_effect_);
    call.perform();
  }
#endif
}

// ---------------------------------------------------------------------------
// Staged Auto heat output controller (CMD_AUTO_OUTPUT = 0x09)
// ---------------------------------------------------------------------------

float LibreveeH7131::auto_room_temp_c_() const {
#ifdef USE_CLIMATE
  if (this->climate_ != nullptr) {
    return this->climate_->get_effective_temperature_c();
  }
#endif
  return this->onboard_temp_c_;
}

// Every condition for a non-zero Auto heat gear. Checked when the controller decides
// and again at the moment a gear frame is sent.
bool LibreveeH7131::auto_heat_permitted_() const {
  if (!this->has_status_ || !this->appliance_running_ || this->mcu_mode_ != MCU_MODE_AUTO ||
      this->control_inhibited_ || this->off_pending_) {
    return false;
  }
  // Another mode was asked for and is not confirmed yet: the MCU is only passing through
  // Auto (it wakes up in the mode it was last used in), so it must not be given heat.
  if (this->mode_want_ != MCU_MODE_AUTO && (this->mode_tries_ > 0 || this->mode_tx_queued_)) {
    return false;
  }
  // The heater's own sensor must be fresh even when an external room sensor regulates,
  // and it caps the heat if that room sensor is wrong.
  if (std::isnan(this->onboard_temp_c_) || std::isnan(this->target_temp_c_) ||
      this->onboard_temp_c_ >= this->target_temp_c_ + AUTO_ONBOARD_OVERSHOOT_C - 0.01f) {
    return false;
  }
  return !std::isnan(this->auto_room_temp_c_());
}

uint8_t LibreveeH7131::auto_stage_for_(float delta) const {
  const float hyst = this->auto_hysteresis_c_;

  float thresh_med = 0.8f;
  float thresh_high = 1.8f;
  if (this->auto_profile_ == AUTO_PROFILE_GENTLE) {
    thresh_med = 1.2f;
    thresh_high = 2.5f;
  } else if (this->auto_profile_ == AUTO_PROFILE_FAST) {
    thresh_med = 0.4f;
    thresh_high = 1.0f;
  }

  // Ensure thresholds are strictly ordered above hysteresis
  if (thresh_med < hyst + 0.3f) {
    thresh_med = hyst + 0.3f;
  }
  if (thresh_high < thresh_med + 0.5f) {
    thresh_high = thresh_med + 0.5f;
  }

  const float step_margin = 0.25f;

  if (this->gear_cmd_ == 0) {
    // Currently idle: require delta >= +hysteresis to start heating
    if (delta >= thresh_high) {
      return 3;
    }
    if (delta >= thresh_med) {
      return 2;
    }
    return delta >= hyst ? 1 : 0;
  }
  // Currently heating: hold until delta <= -hysteresis * 0.5 to stop, with step hysteresis
  if (delta <= -(hyst * 0.5f)) {
    return 0;
  }
  if (delta >= thresh_high || (this->gear_cmd_ == 3 && delta >= (thresh_high - step_margin))) {
    return 3;
  }
  if (delta >= thresh_med || (this->gear_cmd_ >= 2 && delta >= (thresh_med - step_margin))) {
    return 2;
  }
  return 1;
}

void LibreveeH7131::update_auto_controller_(uint32_t now) {
  // How long the room has been asking for heat without a break, used to spot a frozen room sensor.
  // A pause forced by the onboard limit is no break: in a small room that is how a frozen one looks.
  const bool asks_for_heat =
      this->has_status_ && this->appliance_running_ && this->mcu_mode_ == MCU_MODE_AUTO &&
      (this->auto_output_ != 0 || this->target_temp_c_ - this->auto_room_temp_c_() >= this->auto_hysteresis_c_);
  if (!asks_for_heat) {
    this->heat_asked_since_ms_ = now;
  }
#if defined(USE_CLIMATE) && defined(USE_SENSOR)
  if (this->climate_ != nullptr) {
    this->climate_->check_external_sensor(now, now - this->heat_asked_since_ms_);
  }
#endif

  if (!this->has_status_) {
    // Blind: the MCU may still hear us, so keep telling it to stop heating in Auto.
    this->gear_cmd_ = 0;
    if (now - this->last_blind_idle_ms_ >= this->mcu_timeout_ms_()) {
      this->last_blind_idle_ms_ = now;
      this->idle_tx_due_ = true;
    }
    return;
  }
  if (!this->appliance_running_ || this->mcu_mode_ != MCU_MODE_AUTO) {
    this->gear_cmd_ = 0;
    return;
  }

  if (!this->auto_heat_permitted_()) {
    // Fail safe, effective at once (no stage hold): safety fault, pending power OFF, no
    // fresh temperature, or the onboard sensor far above the target.
    if (this->gear_cmd_ != 0) {
      ESP_LOGW(TAG, "Auto mode: heating is not permitted right now; forcing output to 0");
      this->gear_cmd_ = 0;
      this->last_stage_change_ms_ = now;
    }
  } else {
    const float current_c = this->auto_room_temp_c_();
    const float delta = this->target_temp_c_ - current_c;
    const uint8_t desired = this->auto_stage_for_(delta);
    // Stopping is immediate; raising or changing a heat gear waits for the minimum stage
    // hold, which prevents rapid PTC/relay chattering.
    if (desired != this->gear_cmd_ &&
        (desired == 0 || now - this->last_stage_change_ms_ >= this->auto_stage_hold_ms_)) {
      ESP_LOGD(TAG, "Auto stage %u -> %u (cur=%.1f°C, target=%.1f°C, delta=%.2f°C)", this->gear_cmd_, desired,
               current_c, this->target_temp_c_, delta);
      this->gear_cmd_ = desired;
      this->last_stage_change_ms_ = now;
    }
  }

  // Reconcile, on every evaluation, with the gear the MCU reports and with the last gear
  // that went out (its echo may have been lost): a lost frame is simply sent again.
  if (this->auto_output_ != this->gear_cmd_ || this->gear_last_tx_ != this->gear_cmd_) {
    if (this->gear_cmd_ == 0) {
      this->idle_tx_due_ = true;
    } else {
      this->enqueue_frame_(CMD_AUTO_OUTPUT, &this->gear_cmd_, 1, true);
    }
  }
}

// ---------------------------------------------------------------------------
// High-level command API (with MCU safety guardrails)
// ---------------------------------------------------------------------------

bool LibreveeH7131::set_power(bool on) {
  if (on) {
    if (!this->is_heating_allowed()) {
      ESP_LOGW(TAG, "Refusing power ON: %s (warnings=0x%02X)",
               this->has_status_ ? "safety interlock active" : "no current MCU status", this->warnings_raw_);
      return false;
    }
    // An explicit ON supersedes a pending OFF. A frame is only needed when the heater
    // is off, or when an OFF already went out.
    const bool off_was_sent = this->off_pending_ && this->off_tx_count_ > 0;
    this->off_pending_ = false;
    this->off_tx_due_ = false;
    if (!this->appliance_running_ || off_was_sent) {
      // The MCU keeps its last Auto heat gear while it is off and wakes up in the mode it
      // was last used in: clear the gear first, so it can never start on old heat.
      this->idle_tx_due_ = true;
      const uint8_t val = 0x01;
      this->enqueue_frame_(CMD_POWER, &val, 1, true);
    }
    return true;
  }

  // OFF wins over every heat-related frame still waiting to be sent, and it stays
  // pending (blocking all heat) until the MCU confirms it; see service_off_().
  this->drop_queued_(CMD_POWER);
  this->drop_queued_(CMD_MODE);
  this->drop_queued_(CMD_AUTO_OUTPUT);
  this->mode_tries_ = 0;
  this->mode_tx_queued_ = false;
  this->mode_retry_queued_ = false;
  this->gear_cmd_ = 0;
  if (this->off_pending_ && this->off_tx_count_ < OFF_MAX_TRIES) {
    return true;  // already being worked on
  }
  const uint32_t now = millis();
  this->off_pending_ = true;
  this->off_tx_count_ = 0;
  this->off_ref_ms_ = now;
  this->off_poll_sent_ = false;
  this->off_poll_txd_ = false;
  this->off_seems_done_ = false;
  // If it looks off already (and no ON went out moments ago), a repeated 01 00 would only
  // restart the fan cooldown: service_off_() first asks for a fresh status and sends the
  // OFF after all if the heater turns out to be running or does not answer.
  this->off_tx_due_ = !(this->has_status_ && !this->appliance_running_ && !this->power_on_recent_(now));
  return true;
}

bool LibreveeH7131::set_mode(uint8_t mode) {
  if (mode < MCU_MODE_LOW || mode > MCU_MODE_AUTO) {
    ESP_LOGW(TAG, "Invalid mode requested: %u", mode);
    return false;
  }
  if (mode != MCU_MODE_FAN && (!this->is_heating_allowed() || this->off_pending_)) {
    ESP_LOGW(TAG, "Refusing heating mode %u: %s (warnings=0x%02X)", mode,
             this->has_status_ ? "safety interlock or pending power OFF" : "no current MCU status",
             this->warnings_raw_);
    return false;
  }
  if (mode == MCU_MODE_AUTO) {
    this->idle_tx_due_ = true;  // never enter Auto on a heat gear left over from earlier
  }
  this->mode_want_ = mode;
  this->mode_retry_queued_ = false;
  this->mode_tries_ = MODE_RETRIES;
  this->mode_tx_queued_ = true;
  this->enqueue_frame_(CMD_MODE, &mode, 1, true);
  return true;
}

bool LibreveeH7131::set_oscillation(bool on) {
  const uint8_t val = on ? 0x01 : 0x00;
  this->enqueue_frame_(CMD_SWING, &val, 1, true);
  return true;
}

bool LibreveeH7131::set_shutdown_timer(uint16_t minutes) {
  const uint16_t clamped = std::min<uint16_t>(1440, minutes);
  const uint8_t payload[2] = {
      static_cast<uint8_t>((clamped >> 8) & 0xFF),
      static_cast<uint8_t>(clamped & 0xFF),
  };
  this->enqueue_frame_(CMD_SHUTDOWN_TIMER, payload, 2, true);
  this->shutdown_timer_min_ = clamped;
  return true;
}

bool LibreveeH7131::set_child_lock(bool on) {
  const uint8_t val = on ? 0x01 : 0x00;
  this->enqueue_frame_(CMD_CHILD_LOCK, &val, 1, true);
  return true;
}

bool LibreveeH7131::set_display_sleep(bool on) {
  const uint8_t val = on ? 0x01 : 0x00;
  this->enqueue_frame_(CMD_DISPLAY_SLEEP, &val, 1, true);
  return true;
}

bool LibreveeH7131::set_target_temp_c(float temp_c, bool /*send_to_mcu*/) {
  if (std::isnan(temp_c)) {
    return false;
  }
  const float clamped = std::max(TARGET_MIN_C, std::min(TARGET_MAX_C, temp_c));
  this->target_temp_c_ = clamped;
  // Disassembly of stock 1.00.29 confirmed it never transmits CMD_TARGET_TEMP (0x15)
  // and the MCU ignores it silently. Keep target temperature locally and publish immediately.
  this->publish_climate_();
  return true;
}

void LibreveeH7131::set_restored_target_temp_c(float temp_c) {
  if (!std::isnan(temp_c) && temp_c >= TARGET_MIN_C && temp_c <= TARGET_MAX_C) {
    this->target_temp_c_ = temp_c;
  }
}

// ---------------------------------------------------------------------------
// Read-only HTTP flash backup
// ---------------------------------------------------------------------------

void LibreveeH7131::configure_flash_backup(const std::string &token, uint16_t port, uint32_t window_ms) {
#if defined(USE_LIBRETINY) && defined(USE_LIBREVEE_H7131_FLASH_BACKUP)
  this->flash_backup_.configure(token, port, window_ms);
#else
  (void) token;
  (void) port;
  (void) window_ms;
#endif
}

void LibreveeH7131::start_flash_backup() {
#if defined(USE_LIBRETINY) && defined(USE_LIBREVEE_H7131_FLASH_BACKUP)
  if (!this->flash_backup_.configured()) {
    ESP_LOGW(TAG, "Flash backup is not configured");
    return;
  }
#ifdef USE_NETWORK
  if (!network::is_connected()) {
    ESP_LOGW(TAG, "Flash backup needs Wi-Fi");
    return;
  }
#elif defined(USE_WIFI)
  if (wifi::global_wifi_component == nullptr || !wifi::global_wifi_component->is_connected()) {
    ESP_LOGW(TAG, "Flash backup needs Wi-Fi");
    return;
  }
#endif
  this->flash_backup_.open_window(millis());
#else
  ESP_LOGW(TAG, "Flash backup is not enabled in this build");
#endif
}

// ---------------------------------------------------------------------------
// Night light custom effect engine, Heater Glow & DDP receiver (UDP :4048)
// Never touches MCU UART.
// ---------------------------------------------------------------------------

bool LibreveeH7131::set_night_light_custom(const std::string &motion, int speed, const std::string &colors) {
  if (!this->night_light_custom_.configure(motion, speed, colors)) {
    ESP_LOGW(TAG, "Rejected invalid night light custom spec: motion='%s' speed=%d colors='%s'",
             motion.c_str(), speed, colors.c_str());
    return false;
  }
  ESP_LOGI(TAG, "Night light custom effect updated: %s", this->night_light_custom_.spec_string().c_str());
#ifdef USE_TEXT_SENSOR
  if (this->night_light_custom_ts_ != nullptr) {
    this->night_light_custom_ts_->publish_state(this->night_light_custom_.spec_string());
  }
#endif
  return true;
}

void LibreveeH7131::apply_night_light_rgb_(float r, float g, float b, float bri_scale) {
#ifdef USE_LIGHT
  if (this->night_light_ == nullptr) {
    return;
  }
  const float cr = std::max(0.0f, std::min(1.0f, r));
  const float cg = std::max(0.0f, std::min(1.0f, g));
  const float cb = std::max(0.0f, std::min(1.0f, b));
  const float cbri = std::max(0.0f, std::min(1.0f, bri_scale));
  const float max_c = std::max(cr, std::max(cg, cb));
  auto call = this->night_light_->turn_on();
  call.set_transition_length(0);
  if (max_c <= 0.0f || cbri <= 0.0f) {
    call.set_color_brightness(0.0f);
  } else {
    call.set_rgb(cr / max_c, cg / max_c, cb / max_c);
    call.set_color_brightness(cbri * max_c);
  }
  call.set_publish(false);
  call.set_save(false);
  call.perform();
#else
  (void) r;
  (void) g;
  (void) b;
  (void) bri_scale;
#endif
}

void LibreveeH7131::apply_night_light_custom(uint32_t now_ms) {
  float r = 0.0f, g = 0.0f, b = 0.0f, bri = 1.0f;
  this->night_light_custom_.sample(now_ms, r, g, b, bri);
  this->apply_night_light_rgb_(r, g, b, bri);
}

void LibreveeH7131::apply_heater_glow(uint32_t now_ms) {
  float r = 0.0f, g = 0.0f, b = 0.0f, bri = 1.0f;
  sample_heater_glow(now_ms, this->appliance_running_, this->mcu_mode_, this->auto_output_,
                     this->control_inhibited_, r, g, b, bri);
  this->apply_night_light_rgb_(r, g, b, bri);
}

#ifdef USE_LIBRETINY
bool LibreveeH7131::ddp_open_socket_() {
  auto s = socket::socket_loop_monitored(AF_INET, SOCK_DGRAM, IPPROTO_IP);
  if (s == nullptr) {
    return false;
  }
  int enable = 1;
  s->setsockopt(SOL_SOCKET, SO_REUSEADDR, &enable, sizeof(enable));
  struct sockaddr_storage addr;
  socklen_t len =
      socket::set_sockaddr(reinterpret_cast<struct sockaddr *>(&addr), sizeof(addr), "0.0.0.0", this->ddp_port_);
  if (len == 0 || s->setblocking(false) != 0 || s->bind(reinterpret_cast<struct sockaddr *>(&addr), len) != 0) {
    ESP_LOGE(TAG, "Cannot bind night light DDP UDP %u (errno %d)", this->ddp_port_, errno);
    return false;
  }
  this->ddp_sock_ = std::move(s);
  return true;
}

void LibreveeH7131::ddp_service_(uint32_t now) {
  static constexpr int DDP_DATAGRAMS_PER_LOOP = 8;
  std::vector<uint8_t> reply;
  for (int i = 0; i < DDP_DATAGRAMS_PER_LOOP; i++) {
    struct sockaddr_storage from;
    socklen_t from_len = sizeof(from);
    ssize_t n = this->ddp_sock_->recvfrom(this->ddp_buf_, sizeof(this->ddp_buf_),
                                          reinterpret_cast<struct sockaddr *>(&from), &from_len);
    if (n <= 0) {
      return;
    }
    if (from.ss_family != AF_INET) {
      this->ddp_.rx++;
      this->ddp_.bad++;
      continue;
    }
    reply.clear();
    const NightLightDdpReceiver::Result res =
        this->ddp_.feed(this->ddp_buf_, static_cast<size_t>(n), now, reply);
    if (res == NightLightDdpReceiver::Result::QUERY_REPLY && !reply.empty()) {
      this->ddp_sock_->sendto(reply.data(), reply.size(), 0, reinterpret_cast<struct sockaddr *>(&from), from_len);
    } else if (res == NightLightDdpReceiver::Result::PUSH) {
      this->ddp_handle_push_();
    }
  }
}
#endif  // USE_LIBRETINY

void LibreveeH7131::ddp_loop_(uint32_t now) {
#ifdef USE_LIBRETINY
  bool net_up = false;
#ifdef USE_NETWORK
  net_up = network::is_connected();
#elif defined(USE_WIFI)
  net_up = (wifi::global_wifi_component != nullptr && wifi::global_wifi_component->is_connected());
#endif
  if (net_up) {
    if (this->ddp_sock_ == nullptr) {
      if (this->ddp_retry_ms_ == 0 || now - this->ddp_retry_ms_ >= 10000) {
        this->ddp_retry_ms_ = now == 0 ? 1 : now;
        if (this->ddp_open_socket_()) {
          ESP_LOGI(TAG, "Night light DDP receiver listening on UDP %u", this->ddp_port_);
        }
      }
    }
    if (this->ddp_sock_ != nullptr) {
      this->ddp_service_(now);
    }
  }
#endif
  if (this->ddp_.expired(now)) {
    this->ddp_end_stream_();
  }
}

void LibreveeH7131::on_night_light_user_update_() {
  if (this->ddp_writing_) {
    return;
  }
#ifdef USE_LIGHT
  this->night_mode_resume_ = false;  // someone set the light during night mode: leave it like that afterwards
#endif
  if (this->ddp_.active() || this->ddp_snapshot_.valid) {
    this->ddp_user_override_ = true;
    this->ddp_snapshot_.valid = false;
    ESP_LOGI(TAG, "Night light changed by user; yielding active DDP stream");
  }
}

void LibreveeH7131::ddp_handle_push_() {
#ifdef USE_LIGHT
  if (this->night_light_ == nullptr || this->ddp_user_override_ || this->display_sleep_) {
    return;
  }
  this->ddp_writing_ = true;
  if (!this->ddp_snapshot_.valid) {
    const auto &rv = this->night_light_->remote_values;
    this->ddp_snapshot_.valid = true;
    this->ddp_snapshot_.was_on = rv.is_on();
    this->ddp_snapshot_.r = rv.get_red();
    this->ddp_snapshot_.g = rv.get_green();
    this->ddp_snapshot_.b = rv.get_blue();
    this->ddp_snapshot_.brightness = rv.get_brightness();
    this->ddp_snapshot_.color_brightness = rv.get_color_brightness();
    const auto fx = this->night_light_->get_effect_name();
    this->ddp_snapshot_.effect_name.assign(fx.c_str(), fx.size());

    if (this->night_light_->get_current_effect_index() != 0) {
      auto stop_fx = this->night_light_->make_call();
      stop_fx.set_effect(static_cast<uint32_t>(0));
      stop_fx.set_publish(false);
      stop_fx.set_save(false);
      stop_fx.perform();
    }
  }

  const float rf = static_cast<float>(this->ddp_.r()) / 255.0f;
  const float gf = static_cast<float>(this->ddp_.g()) / 255.0f;
  const float bf = static_cast<float>(this->ddp_.b()) / 255.0f;
  const float max_c = std::max(rf, std::max(gf, bf));

  auto call = this->night_light_->turn_on();
  call.set_transition_length(0);
  call.set_brightness(1.0f);
  if (max_c <= 0.0f) {
    call.set_color_brightness(0.0f);
  } else {
    call.set_rgb(rf / max_c, gf / max_c, bf / max_c);
    call.set_color_brightness(max_c);
  }
  call.set_publish(false);
  call.set_save(false);
  call.perform();
  this->ddp_writing_ = false;
#endif
}

void LibreveeH7131::ddp_end_stream_() {
  this->ddp_.clear_active();
  this->ddp_user_override_ = false;
#ifdef USE_LIGHT
  if (!this->ddp_snapshot_.valid || this->night_light_ == nullptr) {
    this->ddp_snapshot_.valid = false;
    return;
  }
  const DdpLightSnapshot snap = this->ddp_snapshot_;
  this->ddp_snapshot_.valid = false;

  this->ddp_writing_ = true;
  if (!snap.was_on) {
    auto call = this->night_light_->turn_off();
    call.set_transition_length(0);
    call.set_publish(false);
    call.set_save(false);
    call.perform();
    this->ddp_writing_ = false;
    return;
  }

  auto call = this->night_light_->turn_on();
  call.set_transition_length(0);
  call.set_rgb(snap.r, snap.g, snap.b);
  call.set_brightness(snap.brightness);
  call.set_color_brightness(snap.color_brightness);
  call.set_publish(false);
  call.set_save(false);
  call.perform();

  if (!snap.effect_name.empty() && snap.effect_name != "None") {
    auto fx = this->night_light_->make_call();
    fx.set_effect(snap.effect_name);
    fx.set_publish(false);
    fx.set_save(false);
    fx.perform();
  }
  this->ddp_writing_ = false;
#else
  this->ddp_snapshot_.valid = false;
#endif
}

void LibreveeH7131::ddp_shutdown_() {
  const bool had_snapshot = this->ddp_snapshot_.valid;
  if (this->ddp_.active() || this->ddp_snapshot_.valid) {
    this->ddp_end_stream_();
  }
  this->ddp_user_override_ = false;
#ifdef USE_LIGHT
  if (had_snapshot && this->night_light_ != nullptr) {
    this->night_light_->loop();
  }
#else
  (void) had_snapshot;
#endif
#ifdef USE_LIBRETINY
  this->ddp_sock_.reset();
#endif
}

// ---------------------------------------------------------------------------
// Climate entity
// ---------------------------------------------------------------------------

#ifdef USE_CLIMATE

void LibreveeH7131Climate::setup() {
  // Only the target temperature is restored. Mode and action always come from the MCU,
  // so a reboot never shows (or acts on) a heating state the heater is not in.
  auto restore = this->restore_state_();
  if (restore.has_value()) {
    this->target_temperature = restore->target_temperature;
  }
  if (std::isnan(this->target_temperature) || this->target_temperature < TARGET_MIN_C ||
      this->target_temperature > TARGET_MAX_C) {
    this->target_temperature = DEFAULT_TARGET_C;
  }
  if (this->parent_ != nullptr) {
    this->parent_->set_restored_target_temp_c(this->target_temperature);
  }
#ifdef USE_SENSOR
  if (this->ext_temp_sensor_ != nullptr) {
    this->ext_temp_rx_ms_ = millis();
    this->ext_temp_sensor_->add_on_state_callback([this](float /*val*/) {
      this->ext_temp_rx_ms_ = millis();
      this->ext_frozen_ = false;
      this->sync_from_hub();
    });
  }
#endif
}

void LibreveeH7131Climate::dump_config() {
  LOG_CLIMATE("", "Librevee H7131 Climate", this);
#ifdef USE_SENSOR
  if (this->ext_temp_sensor_ != nullptr) {
    ESP_LOGCONFIG(TAG, "  External room temperature sensor configured (fallback: onboard NTC)");
  }
#endif
}

#ifdef USE_SENSOR
// The external room sensor is dropped, until it reports a new value, when:
//  - Home Assistant is not connected (its sensors keep their last value forever), or
//  - it has not reported once while asking for heat for 30 minutes (frozen).
// The onboard sensor regulates meanwhile.
void LibreveeH7131Climate::check_external_sensor(uint32_t now, uint32_t asking_ms) {
  if (this->ext_temp_sensor_ == nullptr || this->ext_frozen_) {
    return;
  }
#ifdef USE_API
  if (api::global_api_server == nullptr || !api::global_api_server->is_connected(true)) {
    ESP_LOGW(TAG, "Home Assistant is not connected; using the onboard sensor until the room sensor reports again");
    this->ext_frozen_ = true;
    return;
  }
#endif
  if (asking_ms > EXT_SENSOR_FROZEN_MS && (now - this->ext_temp_rx_ms_) > EXT_SENSOR_FROZEN_MS) {
    ESP_LOGW(TAG, "External room sensor asked for heat for 30 min without a new reading; using the onboard sensor");
    this->ext_frozen_ = true;
  }
}
#endif

#ifdef USE_SENSOR
// Checked on every read as well, so a heat gear about to be sent never relies on a room
// value whose source just went away.
static bool room_sensor_source_live() {
#ifdef USE_API
  return api::global_api_server != nullptr && api::global_api_server->is_connected(true);
#else
  return true;
#endif
}
#endif

float LibreveeH7131Climate::get_effective_temperature_c() const {
#ifdef USE_SENSOR
  if (this->ext_temp_sensor_ != nullptr && this->ext_temp_sensor_->has_state() && !this->ext_frozen_) {
    if (!room_sensor_source_live()) {
      // Latched at the moment the source is seen gone, however briefly: the old value
      // is not used again until the sensor publishes a new one.
      this->ext_frozen_ = true;
    } else {
      const float ext = this->ext_temp_sensor_->state;
      if (!std::isnan(ext) && ext >= -20.0f && ext <= 60.0f) {
        return ext;
      }
    }
  }
#endif
  if (this->parent_ != nullptr) {
    return this->parent_->get_onboard_temp_c();
  }
  return NAN;
}

climate::ClimateTraits LibreveeH7131Climate::traits() {
  climate::ClimateTraits traits;
  traits.add_feature_flags(climate::CLIMATE_SUPPORTS_CURRENT_TEMPERATURE |
                           climate::CLIMATE_SUPPORTS_ACTION);
  traits.set_visual_min_temperature(TARGET_MIN_C);
  traits.set_visual_max_temperature(TARGET_MAX_C);
  traits.set_visual_temperature_step(0.5f);
  traits.set_supported_modes({
      climate::CLIMATE_MODE_OFF,
      climate::CLIMATE_MODE_HEAT,
      climate::CLIMATE_MODE_HEAT_COOL,
      climate::CLIMATE_MODE_FAN_ONLY,
  });
  traits.set_supported_fan_modes({
      climate::CLIMATE_FAN_LOW,
      climate::CLIMATE_FAN_MEDIUM,
      climate::CLIMATE_FAN_HIGH,
      climate::CLIMATE_FAN_AUTO,
  });
  traits.set_supported_swing_modes({
      climate::CLIMATE_SWING_OFF,
      climate::CLIMATE_SWING_HORIZONTAL,
  });
  return traits;
}

void LibreveeH7131Climate::control(const climate::ClimateCall &call) {
  if (this->parent_ == nullptr) {
    return;
  }

  // Handle target temperature first so Auto mode starts with the requested setpoint
  if (call.get_target_temperature().has_value()) {
    const float tgt = *call.get_target_temperature();
    const float prev = this->target_temperature;
    this->parent_->set_target_temp_c(tgt, true);
    this->target_temperature = this->parent_->get_target_temp_c();
    // set_target_temp_c() already published via sync_from_hub() when the value changed;
    // only mark dirty if target didn't move so an explicit user call still confirms once.
    if (!std::isnan(prev) && std::fabs(prev - this->target_temperature) < 0.05f) {
      this->target_dirty_ = true;
    }
  }

  // Handle horizontal oscillation / swing
  if (call.get_swing_mode().has_value()) {
    const bool osc = (*call.get_swing_mode() == climate::CLIMATE_SWING_HORIZONTAL);
    this->parent_->set_oscillation(osc);
  }

  // Determine desired MCU mode from fan_mode and/or climate mode
  bool mode_requested = false;
  uint8_t desired_mcu_mode = this->parent_->get_mode();
  bool want_power_on = false;
  bool want_power_off = false;

  if (call.get_fan_mode().has_value()) {
    mode_requested = true;
    want_power_on = true;
    switch (*call.get_fan_mode()) {
      case climate::CLIMATE_FAN_LOW:
        desired_mcu_mode = MCU_MODE_LOW;
        this->last_manual_heat_mode_ = MCU_MODE_LOW;
        break;
      case climate::CLIMATE_FAN_MEDIUM:
        desired_mcu_mode = MCU_MODE_MEDIUM;
        this->last_manual_heat_mode_ = MCU_MODE_MEDIUM;
        break;
      case climate::CLIMATE_FAN_HIGH:
        desired_mcu_mode = MCU_MODE_HIGH;
        this->last_manual_heat_mode_ = MCU_MODE_HIGH;
        break;
      case climate::CLIMATE_FAN_AUTO:
        desired_mcu_mode = MCU_MODE_AUTO;
        break;
      default:
        break;
    }
  }

  if (call.get_mode().has_value()) {
    switch (*call.get_mode()) {
      case climate::CLIMATE_MODE_OFF:
        want_power_off = true;
        want_power_on = false;
        mode_requested = false;
        break;
      case climate::CLIMATE_MODE_HEAT:
        want_power_on = true;
        if (!mode_requested || desired_mcu_mode == MCU_MODE_AUTO || desired_mcu_mode == MCU_MODE_FAN) {
          desired_mcu_mode = this->last_manual_heat_mode_;
        }
        mode_requested = true;
        break;
      case climate::CLIMATE_MODE_HEAT_COOL:
        want_power_on = true;
        desired_mcu_mode = MCU_MODE_AUTO;
        mode_requested = true;
        break;
      case climate::CLIMATE_MODE_FAN_ONLY:
        want_power_on = true;
        desired_mcu_mode = MCU_MODE_FAN;
        mode_requested = true;
        break;
      default:
        break;
    }
  }

  if (want_power_off) {
    this->parent_->set_power(false);
  } else if (want_power_on) {
    if (desired_mcu_mode != MCU_MODE_FAN && !this->parent_->is_heating_allowed()) {
      ESP_LOGW(TAG, "Ignoring climate ON/HEAT request: safety interlock active or no current MCU status");
      this->sync_from_hub();
      return;
    }
    // Already running with no OFF pending: only the mode changes (so fan-only can still
    // take over from a heat mode while a safety fault blocks power-on).
    if (this->parent_->needs_power_on() && !this->parent_->set_power(true)) {
      this->sync_from_hub();
      return;
    }
    if (mode_requested) {
      this->parent_->set_mode(desired_mcu_mode);
      if (desired_mcu_mode == MCU_MODE_AUTO) {
        this->parent_->set_target_temp_c(this->target_temperature, true);
      }
    }
  }

  this->sync_from_hub();
}

void LibreveeH7131Climate::sync_from_hub() {
  if (this->parent_ == nullptr) {
    return;
  }

  climate::ClimateMode next_mode = climate::CLIMATE_MODE_OFF;
  climate::ClimateAction next_action = climate::CLIMATE_ACTION_OFF;
  climate::ClimateFanMode next_fan = climate::CLIMATE_FAN_MEDIUM;

  const uint8_t m = this->parent_->get_mode();
  if (m == MCU_MODE_LOW) {
    next_fan = climate::CLIMATE_FAN_LOW;
    this->last_manual_heat_mode_ = MCU_MODE_LOW;
  } else if (m == MCU_MODE_MEDIUM) {
    next_fan = climate::CLIMATE_FAN_MEDIUM;
    this->last_manual_heat_mode_ = MCU_MODE_MEDIUM;
  } else if (m == MCU_MODE_HIGH) {
    next_fan = climate::CLIMATE_FAN_HIGH;
    this->last_manual_heat_mode_ = MCU_MODE_HIGH;
  } else if (m == MCU_MODE_AUTO) {
    next_fan = climate::CLIMATE_FAN_AUTO;
  } else {
    next_fan = climate::CLIMATE_FAN_LOW;
  }

  if (!this->parent_->is_running()) {
    next_mode = climate::CLIMATE_MODE_OFF;
    next_action = climate::CLIMATE_ACTION_OFF;
  } else if (m == MCU_MODE_FAN) {
    next_mode = climate::CLIMATE_MODE_FAN_ONLY;
    next_action = climate::CLIMATE_ACTION_FAN;
  } else if (m == MCU_MODE_AUTO) {
    next_mode = climate::CLIMATE_MODE_HEAT_COOL;
    if (this->parent_->is_control_inhibited() || this->parent_->get_auto_output() == 0) {
      next_action = climate::CLIMATE_ACTION_IDLE;
    } else {
      next_action = climate::CLIMATE_ACTION_HEATING;
    }
  } else {
    next_mode = climate::CLIMATE_MODE_HEAT;
    next_action = this->parent_->is_control_inhibited() ? climate::CLIMATE_ACTION_IDLE
                                                        : climate::CLIMATE_ACTION_HEATING;
  }

  const climate::ClimateSwingMode next_swing =
      this->parent_->is_oscillating() ? climate::CLIMATE_SWING_HORIZONTAL : climate::CLIMATE_SWING_OFF;
  const float next_cur = this->get_effective_temperature_c();
  const float next_tgt = this->parent_->get_target_temp_c();

  const bool cur_changed =
      (std::isnan(this->current_temperature) != std::isnan(next_cur)) ||
      (!std::isnan(next_cur) && std::fabs(this->current_temperature - next_cur) >= 0.05f);
  const bool tgt_changed =
      (std::isnan(this->target_temperature) != std::isnan(next_tgt)) ||
      (!std::isnan(next_tgt) && std::fabs(this->target_temperature - next_tgt) >= 0.05f);

  // A target the user just set is published even though control() already copied it into
  // this->target_temperature (so tgt_changed is false): ClimateCall::perform() publishes
  // nothing, and Home Assistant would otherwise keep showing the old target until some
  // unrelated value moved (and a restart would restore the old one).
  const bool changed = this->mode != next_mode || this->action != next_action ||
                       !this->fan_mode.has_value() || *this->fan_mode != next_fan ||
                       this->swing_mode != next_swing || cur_changed || tgt_changed || this->target_dirty_;
  this->target_dirty_ = false;

  this->mode = next_mode;
  this->action = next_action;
  this->fan_mode = next_fan;
  this->swing_mode = next_swing;
  this->current_temperature = next_cur;
  this->target_temperature = next_tgt;

  if (changed) {
    this->publish_state();
  }
}

#endif  // USE_CLIMATE

// ---------------------------------------------------------------------------
// Switch entity
// ---------------------------------------------------------------------------

#ifdef USE_SWITCH

void LibreveeH7131Switch::dump_config() { LOG_SWITCH("", "Librevee H7131 Switch", this); }

void LibreveeH7131Switch::write_state(bool state) {
  if (this->parent_ == nullptr) {
    return;
  }
  switch (this->kind_) {
    case SWITCH_CHILD_LOCK:
      this->parent_->set_child_lock(state);
      break;
    case SWITCH_DISPLAY_SLEEP:
      this->parent_->set_display_sleep(state);
      break;
    case SWITCH_OSCILLATION:
      this->parent_->set_oscillation(state);
      break;
  }
  this->publish_state(state);
}

#endif  // USE_SWITCH

// ---------------------------------------------------------------------------
// Shutdown timer number entity
// ---------------------------------------------------------------------------

#ifdef USE_NUMBER

void LibreveeH7131ShutdownTimerNumber::dump_config() {
  LOG_NUMBER("", "Librevee H7131 Shutdown Timer", this);
}

void LibreveeH7131ShutdownTimerNumber::control(float value) {
  if (this->parent_ == nullptr || std::isnan(value)) {
    return;
  }
  const long rounded = std::lround(value);
  const uint16_t clamped =
      static_cast<uint16_t>(std::max<long>(0, std::min<long>(1440, rounded)));
  this->parent_->set_shutdown_timer(clamped);
  this->publish_state(static_cast<float>(clamped));
}

#endif  // USE_NUMBER

// ---------------------------------------------------------------------------
// Flash backup button entity
// ---------------------------------------------------------------------------

#ifdef USE_BUTTON

void LibreveeH7131FlashBackupButton::dump_config() {
  LOG_BUTTON("", "Librevee H7131 Flash Backup", this);
}

void LibreveeH7131FlashBackupButton::press_action() {
  if (this->parent_ != nullptr) {
    this->parent_->start_flash_backup();
  }
}

#endif  // USE_BUTTON

}  // namespace librevee_h7131
}  // namespace esphome
