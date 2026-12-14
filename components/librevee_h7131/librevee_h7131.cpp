#include "librevee_h7131.h"
#include "esphome/core/log.h"

#ifdef USE_WIFI
#include "esphome/components/wifi/wifi_component.h"
#endif
#ifdef USE_CAPTIVE_PORTAL
#include "esphome/components/captive_portal/captive_portal.h"
#endif

#include <algorithm>
#include <cstdio>
#include <cstring>

namespace esphome {
namespace librevee_h7131 {

static const char *const TAG = "librevee_h7131";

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

#ifdef USE_BINARY_SENSOR
  if (this->mcu_connected_bs_ != nullptr) {
    this->mcu_connected_bs_->publish_state(false);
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
  this->check_uart_settings(9600, 1, uart::UART_CONFIG_PARITY_NONE, 8);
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

  // Check MCU connectivity timeout (3x status interval, minimum 15s)
  const uint32_t timeout_ms = std::max<uint32_t>(this->status_interval_ms_ * 3, 15000);
  if (this->mcu_connected_ && (now - this->last_rx_valid_ms_ > timeout_ms)) {
    this->mcu_connected_ = false;
    ESP_LOGW(TAG, "MCU communication timed out");
#ifdef USE_BINARY_SENSOR
    if (this->mcu_connected_bs_ != nullptr) {
      this->mcu_connected_bs_->publish_state(false);
    }
#endif
  }

  // Sync Wi-Fi status to top-panel Wi-Fi LED (0xF3)
  if (this->wifi_led_sync_ && this->mcu_connected_) {
    this->update_wifi_led_(now);
  }

  // Run staged Auto heat output controller every 2s
  if (now - this->last_auto_eval_ms_ >= 2000) {
    this->last_auto_eval_ms_ = now;
    this->update_auto_controller_(now);
  }

  this->flush_tx_queue_(now);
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
  if (this->tx_count_ == 0) {
    return;
  }
  if (this->last_tx_ms_ != 0 && (now - this->last_tx_ms_ < this->tx_spacing_ms_)) {
    return;
  }

  const TxFrame frame = this->tx_queue_[this->tx_head_];
  this->tx_head_ = (this->tx_head_ + 1) % TX_QUEUE_CAPACITY;
  this->tx_count_--;

  uint8_t wire[MAX_PAYLOAD_LEN + 6];
  wire[0] = FRAME_TX_HEAD;
  wire[1] = FRAME_TAG;
  wire[2] = frame.cmd;
  wire[3] = 0x00;
  wire[4] = frame.len;
  if (frame.len > 0) {
    std::memcpy(&wire[5], frame.data, frame.len);
  }
  const size_t body_len = static_cast<size_t>(frame.len) + 5;
  wire[body_len] = calc_checksum(wire, body_len);

  this->write_array(wire, body_len + 1);
  this->last_tx_ms_ = now;
  ESP_LOGV(TAG, "UART TX cmd=0x%02X len=%u chk=0x%02X", frame.cmd, frame.len, wire[body_len]);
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

void LibreveeH7131::poll_rx_(uint32_t now) {
  if (this->rx_state_ != RX_WAIT_AA && (now - this->rx_last_byte_ms_ > RX_PARTIAL_TIMEOUT_MS)) {
    ESP_LOGW(TAG, "RX partial frame timed out in state %u; resetting parser",
             static_cast<unsigned>(this->rx_state_));
    this->reset_rx_();
  }

  uint8_t byte = 0;
  while (this->available() > 0) {
    if (!this->read_byte(&byte)) {
      break;
    }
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

  ESP_LOGV(TAG, "UART RX cmd=0x%02X len=%u", cmd, len);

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
      if (len >= 14) {
        this->parse_status_14_(payload);
      }
      break;

    case CMD_STATUS_PUSH:
      if (len >= 14) {
        this->parse_status_14_(payload);
      }
      // Acknowledge unsolicited F2 push with 0-byte F2 frame
      this->enqueue_frame_(CMD_STATUS_PUSH, nullptr, 0, true);
      break;

    case CMD_TEMP_POLL:
      if (len >= 2) {
        const uint16_t raw = (static_cast<uint16_t>(payload[0]) << 8) | payload[1];
        if (raw == 0xFFFF || raw < TEMP_VALID_MIN_F100 || raw > TEMP_VALID_MAX_F100) {
          ESP_LOGW(TAG, "Ignoring invalid onboard temperature raw=0x%04X (%u)", raw, raw);
        } else {
          const float temp_c = centi_f_to_c(raw);
          this->onboard_temp_c_ = temp_c;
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
        this->appliance_running_ = (payload[0] != 0);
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
        this->display_sleep_ = (payload[0] != 0);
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

void LibreveeH7131::parse_status_14_(const uint8_t *p) {
  this->has_status_ = true;

  this->appliance_running_ = (p[0] != 0);
  if (p[1] >= MCU_MODE_LOW && p[1] <= MCU_MODE_AUTO) {
    this->mcu_mode_ = p[1];
  }
  if (p[2] <= 3) {
    this->auto_output_ = p[2];
  }

  const uint8_t func = p[3];
  this->child_lock_ = (func & FUNC_CHILD_LOCK) != 0;
  this->oscillation_ = (func & FUNC_OSCILLATION) != 0;
  this->display_sleep_ = (func & FUNC_DISPLAY_SLEEP) != 0;
  this->display_temp_awake_ = (func & FUNC_DISPLAY_TEMP_AWAKE) != 0;

  // F2[4]: physical top-panel light button trigger (fires once per rising edge)
  const bool light_btn_now = (p[4] != 0);
  if (light_btn_now && !this->last_light_btn_active_) {
    ESP_LOGI(TAG, "Physical light button pressed (F2[4]=0x%02X)", p[4]);
#ifdef USE_EVENT
    if (this->light_button_event_ != nullptr) {
      this->light_button_event_->fire_pressed();
    }
#endif
  }
  this->last_light_btn_active_ = light_btn_now;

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

  // Bit 7 (0x80) = front-panel key interaction event (NOT a fault!)
  if ((warn_byte & WARN_PANEL_INTERACTION) != 0) {
    ESP_LOGD(TAG, "Front-panel interaction detected (F2[13] bit 7)");
#ifdef USE_EVENT
    if (this->panel_interaction_event_ != nullptr) {
      this->panel_interaction_event_->fire_pressed();
    }
#endif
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
// Wi-Fi LED auto-sync (CMD_WIFI_LED = 0xF3)
// ---------------------------------------------------------------------------

void LibreveeH7131::update_wifi_led_(uint32_t /*now*/) {
  uint8_t desired = WIFI_LED_OFF;
#ifdef USE_WIFI
  if (wifi::global_wifi_component != nullptr) {
    if (wifi::global_wifi_component->is_connected()) {
      desired = WIFI_LED_SOLID_ON;
    } else {
#ifdef USE_CAPTIVE_PORTAL
      if (captive_portal::global_captive_portal != nullptr &&
          captive_portal::global_captive_portal->is_active()) {
        desired = WIFI_LED_FAST_BLINK;
      } else {
        desired = WIFI_LED_SLOW_BLINK;
      }
#else
      desired = WIFI_LED_SLOW_BLINK;
#endif
    }
  }
#endif
  if (desired != this->last_wifi_led_state_) {
    this->last_wifi_led_state_ = desired;
    this->enqueue_frame_(CMD_WIFI_LED, &desired, 1, true);
  }
}

// ---------------------------------------------------------------------------
// Staged Auto heat output controller (CMD_AUTO_OUTPUT = 0x09)
// ---------------------------------------------------------------------------

void LibreveeH7131::update_auto_controller_(uint32_t now) {
  if (!this->mcu_connected_ || !this->has_status_) {
    return;
  }
  if (!this->appliance_running_ || this->mcu_mode_ != MCU_MODE_AUTO) {
    return;
  }
  if (this->control_inhibited_) {
    if (this->auto_output_ != 0) {
      ESP_LOGW(TAG, "Safety fault active in Auto mode: forcing output to 0");
      this->set_auto_output(0);
      this->last_stage_change_ms_ = now;
    }
    return;
  }

  float current_c = this->onboard_temp_c_;
#ifdef USE_CLIMATE
  if (this->climate_ != nullptr) {
    current_c = this->climate_->get_effective_temperature_c();
  }
#endif
  if (std::isnan(current_c) || std::isnan(this->target_temp_c_)) {
    return;
  }

  const float delta = this->target_temp_c_ - current_c;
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

  uint8_t desired = this->auto_output_;
  const float step_margin = 0.25f;

  if (this->auto_output_ == 0) {
    // Currently idle: require delta >= +hysteresis to start heating
    if (delta >= thresh_high) {
      desired = 3;
    } else if (delta >= thresh_med) {
      desired = 2;
    } else if (delta >= hyst) {
      desired = 1;
    } else {
      desired = 0;
    }
  } else {
    // Currently heating: hold until delta <= -hysteresis * 0.5 to stop, with step hysteresis
    if (delta <= -(hyst * 0.5f)) {
      desired = 0;
    } else if (delta >= thresh_high) {
      desired = 3;
    } else if (this->auto_output_ == 3 && delta >= (thresh_high - step_margin)) {
      desired = 3;
    } else if (delta >= thresh_med) {
      desired = 2;
    } else if (this->auto_output_ >= 2 && delta >= (thresh_med - step_margin)) {
      desired = 2;
    } else {
      desired = 1;
    }
  }

  if (desired != this->auto_output_) {
    // Enforce 30 s minimum stage hold to prevent rapid PTC/relay chattering
    if (now - this->last_stage_change_ms_ >= this->auto_stage_hold_ms_) {
      ESP_LOGD(TAG, "Auto stage %u -> %u (cur=%.1f°C, target=%.1f°C, delta=%.2f°C)",
               this->auto_output_, desired, current_c, this->target_temp_c_, delta);
      this->set_auto_output(desired);
      this->last_stage_change_ms_ = now;
    }
  }
}

// ---------------------------------------------------------------------------
// High-level command API (with MCU safety guardrails)
// ---------------------------------------------------------------------------

bool LibreveeH7131::set_power(bool on) {
  if (on && this->control_inhibited_) {
    ESP_LOGW(TAG, "Refusing power ON: safety interlock active (warnings=0x%02X)", this->warnings_raw_);
    return false;
  }
  if (!on && this->has_status_ && !this->appliance_running_) {
    // Never resend 01 00 when already OFF (would restart the MCU's fan cooldown cycle!)
    ESP_LOGD(TAG, "Skipping redundant power OFF command (MCU already off)");
    return true;
  }
  const uint8_t val = on ? 0x01 : 0x00;
  this->enqueue_frame_(CMD_POWER, &val, 1, true);
  return true;
}

bool LibreveeH7131::set_mode(uint8_t mode) {
  if (mode < MCU_MODE_LOW || mode > MCU_MODE_AUTO) {
    ESP_LOGW(TAG, "Invalid mode requested: %u", mode);
    return false;
  }
  if (mode != MCU_MODE_FAN && this->control_inhibited_) {
    ESP_LOGW(TAG, "Refusing heating mode %u: safety interlock active (warnings=0x%02X)", mode,
             this->warnings_raw_);
    return false;
  }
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

bool LibreveeH7131::set_auto_output(uint8_t output) {
  if (output > 3) {
    output = 3;
  }
  if (output > 0 && this->control_inhibited_) {
    ESP_LOGW(TAG, "Refusing auto output %u: safety interlock active; forcing 0", output);
    output = 0;
  }
  this->enqueue_frame_(CMD_AUTO_OUTPUT, &output, 1, true);
  this->auto_output_ = output;
  return true;
}

bool LibreveeH7131::set_target_temp_c(float temp_c, bool send_to_mcu) {
  if (std::isnan(temp_c)) {
    return false;
  }
  const float clamped = std::max(TARGET_MIN_C, std::min(TARGET_MAX_C, temp_c));
  this->target_temp_c_ = clamped;
  if (send_to_mcu) {
    const uint16_t raw = c_to_centi_f(clamped);
    const uint8_t payload[2] = {
        static_cast<uint8_t>((raw >> 8) & 0xFF),
        static_cast<uint8_t>(raw & 0xFF),
    };
    this->enqueue_frame_(CMD_TARGET_TEMP, payload, 2, true);
  }
  return true;
}

void LibreveeH7131::set_restored_target_temp_c(float temp_c) {
  if (!std::isnan(temp_c) && temp_c >= TARGET_MIN_C && temp_c <= TARGET_MAX_C) {
    this->target_temp_c_ = temp_c;
  }
}

// ---------------------------------------------------------------------------
// Climate entity
// ---------------------------------------------------------------------------

#ifdef USE_CLIMATE

void LibreveeH7131Climate::setup() {
  auto restore = this->restore_state_();
  if (restore.has_value()) {
    restore->apply(this);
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
    this->ext_temp_sensor_->add_on_state_callback([this](float /*val*/) {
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

float LibreveeH7131Climate::get_effective_temperature_c() const {
#ifdef USE_SENSOR
  if (this->ext_temp_sensor_ != nullptr && this->ext_temp_sensor_->has_state()) {
    const float ext = this->ext_temp_sensor_->state;
    if (!std::isnan(ext) && ext >= -20.0f && ext <= 60.0f) {
      return ext;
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
    this->parent_->set_target_temp_c(tgt, true);
    this->target_temperature = this->parent_->get_target_temp_c();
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
    if (desired_mcu_mode != MCU_MODE_FAN && this->parent_->is_control_inhibited()) {
      ESP_LOGW(TAG, "Ignoring climate ON/HEAT request while safety interlock is active");
      this->sync_from_hub();
      return;
    }
    if (!this->parent_->is_running()) {
      if (!this->parent_->set_power(true)) {
        this->sync_from_hub();
        return;
      }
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

  const bool changed = this->mode != next_mode || this->action != next_action ||
                       !this->fan_mode.has_value() || *this->fan_mode != next_fan ||
                       this->swing_mode != next_swing || cur_changed || tgt_changed;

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

}  // namespace librevee_h7131
}  // namespace esphome
