#include "librevee_lamp.h"

#include <cerrno>
#include <cinttypes>
#include <cstdio>
#include <cstring>

#include "esphome/components/network/util.h"
#include "esphome/core/application.h"
#include "esphome/core/hal.h"
#include "esphome/core/helpers.h"
#include "esphome/core/log.h"
#ifdef USE_LIBRETINY
#include "esphome/components/uart/uart_component_libretiny.h"
#include <Serial.h>
#endif

namespace esphome {
namespace librevee_lamp {

static const char *const TAG = "librevee_lamp";

static constexpr uint16_t LAN_SCAN_PORT = 4001;
static constexpr uint16_t LAN_REPLY_PORT = 4002;
static constexpr uint16_t LAN_CONTROL_PORT = 4003;
static constexpr const char *LAN_MULTICAST_GROUP = "239.255.255.250";

static constexpr uint32_t TX_SPACING_MS = 20;  // the stock chip sleeps 20 ms between direct sends
static constexpr size_t TX_QUEUE_MAX_ITEMS = 16;
static constexpr size_t TX_QUEUE_MAX_BYTES = 4096;
static constexpr size_t UART_BYTES_PER_LOOP = 512;
static constexpr int LAN_DATAGRAMS_PER_LOOP = 4;
static constexpr int DDP_DATAGRAMS_PER_LOOP = 6;

// --- setup / loop ---------------------------------------------------------------------------

void LibreveeLamp::setup() {
  this->boot_ms_ = millis();
  this->last_tx_ms_ = this->boot_ms_;
  if (this->wifi_hard_.empty())
    this->wifi_hard_ = this->profile_->wifi_hard;
  this->handshake_.start(this->profile_, this->boot_ms_);
  this->planner_.set_lease(this->stream_lease_ms_);
  this->h6072_planner_.set_lease(this->stream_lease_ms_);
  this->h6072_planner_.set_min_interval_ms(
      core::H6072StreamPlanner::min_interval_for_baud(core::BaudManager::BASE_BAUD));
  this->baud_.configure(this->fast_baud_);
  this->ddp_.configure(this->profile_);
  if (this->link_ok_bs_ != nullptr)
    this->link_ok_bs_->publish_state(false);
  if (this->flash_ts_ != nullptr && this->flash_.configured())
    this->flash_ts_->publish_state("idle");
  if (this->guard_ != nullptr) {
    this->guard_->set_normal_boot();
    if (this->guard_ts_ != nullptr)
      this->guard_ts_->publish_state(this->guard_->status());
  }
  if (this->patch_ts_ != nullptr && !this->probe_patched_)
    this->patch_ts_->publish_state("not probed (probe_patched_controller is off)");
  if (this->mic_switch_ != nullptr)
    this->mic_switch_->publish_state(false);
}

void LibreveeLamp::dump_config() {
  const char *lan_str = this->lan_api_mode_ == core::LanApiMode::FULL
                            ? "FULL"
                            : (this->lan_api_mode_ == core::LanApiMode::STREAM_ONLY ? "STREAM_ONLY" : "off");
  ESP_LOGCONFIG(TAG,
                "Librevee lamp (%s):\n"
                "  Boot handshake: %s\n"
                "  Answer controller requests: %s\n"
                "  Wi-Fi version reported: hw %s sw %s\n"
                "  State poll: %" PRIu32 " ms (0 = off)\n"
                "  LAN API (stage 2): %s\n"
                "  Patched controller probe (E3): %s\n"
                "  Razer over direct frames when patched: %s\n"
                "  Stream lease: %" PRIu32 " ms\n"
                "  Fast UART baud (E4): %" PRIu32 " (0 = off)\n"
                "  Flash backup: %s\n"
                "  Payload logging: %s",
                this->profile_->sku, YESNO(this->boot_handshake_), YESNO(this->answer_requests_),
                this->wifi_hard_.c_str(), this->wifi_soft_.c_str(), this->state_poll_ms_, lan_str,
                YESNO(this->probe_patched_), YESNO(this->razer_direct_), this->stream_lease_ms_, this->fast_baud_,
                this->flash_.configured() ? "configured" : "off", this->log_payloads_ ? "ON (private)" : "off");
  if (this->ddp_enabled_) {
    ESP_LOGCONFIG(TAG,
                  "  DDP receiver: YES (UDP %u, reverse=%s, rx=%" PRIu32 " push=%" PRIu32 " bad=%" PRIu32
                  " query=%" PRIu32 ")",
                  this->ddp_port_, YESNO(this->ddp_reverse_), this->ddp_.rx, this->ddp_.push, this->ddp_.bad,
                  this->ddp_.query);
  } else {
    ESP_LOGCONFIG(TAG, "  DDP receiver: off");
  }
}

void LibreveeLamp::loop() {
  uint32_t now = millis();
  this->read_uart_(now);
  if (this->parser_.tick(now))
    this->handle_frames_(now);
  this->watch_network_(now);
  this->run_handshake_(now);
  this->check_razer_lease_(now);
  this->update_link_(now);
  if (this->ddp_enabled_)
    this->ddp_loop_(now);
  this->run_patch_(now);
  this->run_zone_refresh_(now);
  if (this->lan_api_mode_ != core::LanApiMode::DISABLED)
    this->lan_loop_(now);
  this->process_tx_(now);
  this->flash_.loop(now);
  std::string status;
  if (this->flash_.take_status(status) && this->flash_ts_ != nullptr)
    this->flash_ts_->publish_state(status);
  if (this->guard_ != nullptr && this->guard_->take_status(status) && this->guard_ts_ != nullptr)
    this->guard_ts_->publish_state(status);
  this->publish_stats_(now);
}

void LibreveeLamp::start_flash_backup() {
  if (!this->flash_.configured()) {
    ESP_LOGW(TAG, "Flash backup is not configured");
    return;
  }
  if (!network::is_connected()) {
    ESP_LOGW(TAG, "Flash backup needs Wi-Fi");
    return;
  }
  this->flash_.open_window(millis());
}

void LibreveeLamp::rollback_to_stock() {
  if (this->guard_ == nullptr) {
    ESP_LOGW(TAG, "Rollback refused: boot_guard is not configured");
    return;
  }
  this->guard_->rollback_to_stock();
  if (this->guard_ts_ != nullptr)
    this->guard_ts_->publish_state(this->guard_->status());
}

// --- UART receive -------------------------------------------------------------------------

void LibreveeLamp::read_uart_(uint32_t now) {
  size_t budget = UART_BYTES_PER_LOOP;
  while (budget-- != 0) {
    uint8_t byte = 0;
    bool got = false;
    {
      // LibreTiny's arduino::RingBufferN updates `_numElems` non-atomically in both
      // the UART0 RX ISR (`store_char`) and main loop (`read_char`). Mask IRQs across
      // `available()` + `read_byte()` so a concurrent RX IRQ can never desync `_numElems`.
      InterruptLock lock;
      if (this->available() > 0 && this->read_byte(&byte))
        got = true;
    }
    if (!got)
      break;
    if (this->parser_.feed(byte, now))
      this->handle_frames_(now);
  }
}

void LibreveeLamp::handle_frames_(uint32_t now) {
  do {
    this->handle_frame_(this->parser_.cmd(), this->parser_.payload(), this->parser_.length(), now);
  } while (this->parser_.consume());
}

void LibreveeLamp::log_payload_(const char *dir, uint8_t cmd, const uint8_t *p, size_t len) {
  if (!this->log_payloads_)
    return;
  char hex[3 * 48 + 1];
  size_t n = len < 48 ? len : 48;
  for (size_t i = 0; i < n; i++)
    snprintf(hex + i * 3, 4, "%02X ", p[i]);
  hex[n * 3] = 0;
  ESP_LOGI(TAG, "%s %02X len=%u: %s%s", dir, cmd, static_cast<unsigned>(len), hex, n < len ? "..." : "");
}

void LibreveeLamp::handle_frame_(uint8_t cmd, const uint8_t *p, size_t len, uint32_t now) {
  using namespace core;
  this->have_frame_ = true;
  this->request_pending_ = false;
  this->baud_.on_rx(now);
  ESP_LOGV(TAG, "RX %02X len=%u", cmd, static_cast<unsigned>(len));
  this->log_payload_("RX", cmd, p, len);

  switch (cmd) {
    case RX_IDENTITY:
      this->on_identity_(p, len);
      break;
    case RX_STATE:
    case RX_BRIGHTNESS:
    case RX_COLOR:
      this->on_state_(cmd, p, len, now);
      break;
    case RX_PASSTHROUGH_BLOB:
      // Opaque blob the stock chip hands back as `status.pt`. Cached and pushed to state_json.
      if (len <= 128) {
        this->pt_blob_.assign(p, p + len);
        if (this->light_.valid)
          this->publish_light_();
      } else {
        this->stats_.rx_malformed++;
      }
      break;
    case RX_APP_REPLY:
    case RX_APP_REPLY_UPLOAD:
      // Replies to 20-byte app frames (0x63/0x64). Exposed locally over ESPHome API when configured.
      this->publish_pt_reply_(p, len);
      break;
    case RX_TIME_REQUEST:
      if (this->answer_requests_ && this->time_valid_())
        this->send_epoch_();
      break;
    case RX_VERSIONS_REQUEST:
      if (this->answer_requests_)
        this->send_versions_();
      break;
    case RX_CLOCK_REQUEST:
      if (this->answer_requests_ && this->time_valid_())
        this->send_clock_();
      break;
    case RX_LINK_REQUEST:
      // 0xCC asks for cloud connectivity; there is none in this firmware.
      if (this->answer_requests_)
        this->queue_(TX_LINK_STATE, {0x00});
      break;
    case RX_PING:
      if (this->answer_requests_)
        this->queue_(TX_PING_REPLY, {0x01});
      break;
    case RX_SERVICE_CONFIG:
      this->on_service_config_(p, len);
      break;
    case RX_TIMEZONE:
      this->stats_.rx_ignored++;
      break;
    // Provisioning, cloud, reset and upload requests. Never emulated: acknowledging them would
    // pretend to the controller that credentials, resets or uploads were handled.
    case RX_WIFI_CONFIG:
    case RX_WIFI_JOB:
    case RX_FACTORY_RESET:
    case RX_BASE_URL:
    case RX_GID_CHUNK:
    case RX_MATTER_REQUEST:
    case RX_IGNORED:
    case RX_HTTP_UPLOAD:
      this->stats_.rx_ignored++;
      ESP_LOGW(TAG, "Controller sent 0x%02X (%u B): not supported, not acknowledged", cmd,
               static_cast<unsigned>(len));
      break;
    default:
      if (this->probe_patched_ && this->on_patch_frame_(cmd, p, len, now))
        break;
      this->stats_.rx_unknown++;
      this->stats_.last_unknown_cmd = cmd;
      ESP_LOGD(TAG, "Unknown controller command 0x%02X (%u B)", cmd, static_cast<unsigned>(len));
      break;
  }
}

void LibreveeLamp::on_identity_(const uint8_t *p, size_t len) {
  core::Identity id;
  if (!core::decode_identity(p, len, id)) {
    this->stats_.rx_malformed++;
    ESP_LOGW(TAG, "Malformed identity frame (%u B)", static_cast<unsigned>(len));
    return;
  }
  if (this->identity_.valid) {
    bool same = strcmp(id.device_id, this->identity_.device_id) == 0 && strcmp(id.sku, this->identity_.sku) == 0;
    if (!same) {
      // A controller that changes identity mid-run is not the lamp this firmware negotiated with.
      this->identity_conflict_ = true;
      this->gate_.reset();
      this->planner_.reset();
      this->h6072_planner_.reset();
      this->mic_.reset();
      this->motor_ = core::MotorState{};
      this->power_budget_ = 0;
      if (this->baud_.force_base(millis()))
        this->apply_uart_baud_(core::BaudManager::BASE_BAUD);
      ESP_LOGE(TAG, "Controller identity changed; LAN writes stay blocked until reboot");
    }
    return;
  }
  this->identity_ = id;
  if (strcmp(this->profile_->sku, id.sku) != 0)
    ESP_LOGE(TAG, "Controller reports SKU %s, expected %s: LAN API disabled", id.sku, this->profile_->sku);
  ESP_LOGI(TAG, "Controller: %s BLE hw %s sw %s", id.sku, id.ble_hard, id.ble_soft);
  this->publish_identity_();
}

void LibreveeLamp::on_state_(uint8_t cmd, const uint8_t *p, size_t len, uint32_t now) {
  bool ok;
  if (cmd == core::RX_STATE)
    ok = core::decode_state(p, len, this->light_);
  else if (cmd == core::RX_BRIGHTNESS)
    ok = core::decode_brightness(p, len, this->light_);
  else
    ok = core::decode_color(p, len, this->light_);
  if (!ok) {
    this->stats_.rx_malformed++;
    return;
  }
  uint8_t mode;
  if (cmd == core::RX_STATE && core::decode_lamp_mode(p, len, mode))
    this->mic_.set_music(core::is_music_mode(*this->profile_, mode));
  if (this->light_.valid) {
    this->state_ms_ = now;
    if (!this->light_.on) {
      this->planner_.stop();
      this->h6072_planner_.stop();
      this->tx_bytes_ -= core::drop_queued_leases(this->tx_);
      if (this->motor_.valid && this->motor_.mode != 0) {
        this->motor_.mode = 0;
        this->motor_.freq_hz = 0;
      }
    }
    if (cmd == core::RX_STATE && this->profile_->zones)
      this->on_zones_(p, len);
    this->publish_light_();
  }
}

void LibreveeLamp::on_service_config_(const uint8_t *p, size_t len) {
  core::ServiceConfig cfg;
  if (!core::decode_service_config(p, len, cfg, this->profile_->service_max_version)) {
    this->stats_.rx_malformed++;
    ESP_LOGW(TAG, "Unsupported service request (%u B); not acknowledged", static_cast<unsigned>(len));
    return;
  }
  if (cfg.subcontract_99 || cfg.indexed_8c) {
    // Index and subcontract modes change how the Wi-Fi side must send; this firmware sends none of them.
    this->stats_.rx_ignored++;
    ESP_LOGW(TAG, "Service request v%u asks for subcontract/indexed sending; not supported, not acknowledged",
             cfg.version);
    return;
  }
  this->service_ = cfg;
  this->service_seen_ = true;
  if (cfg.wake_enable) {
    // The wake line would be a GPIO this firmware has no verified wiring for. It is never driven.
    this->stats_.wake_requests++;
    ESP_LOGW(TAG, "Controller asked for a wake line (pin index %u); not driven, request not acknowledged",
             cfg.wake_pin_index);
    return;
  }
  if (this->answer_requests_)
    this->queue_(core::TX_SERVICE_REPLY, {0x01});
}

// --- handshake ---------------------------------------------------------------------------------

void LibreveeLamp::mark_request_(uint32_t now) {
  if (!this->request_pending_) {
    this->request_pending_ = true;
    this->request_ms_ = now;
  }
}

void LibreveeLamp::run_handshake_(uint32_t now) {
  // Boot order from the stock Wi-Fi firmware, per lamp profile (core::Handshake): versions after
  // 1 s, then identity and state requests, plus one razer-state query on the H60B0. Reads only.
  if (!this->boot_handshake_)
    return;
  uint32_t age = this->light_.valid ? now - this->state_ms_ : 0;
  switch (this->handshake_.poll(now, this->identity_.valid, this->light_.valid, age, this->state_poll_ms_)) {
    case core::HsAction::VERSIONS:
      this->send_versions_();
      break;
    case core::HsAction::IDENTITY:
      this->mark_request_(now);
      this->queue_(core::TX_IDENTITY_REQUEST, {});
      break;
    case core::HsAction::STATE:
      this->mark_request_(now);
      this->queue_(core::TX_STATE_REQUEST, {});
      break;
    case core::HsAction::STATE_QUERY: {
      // BB 00 01 B3 00 09: read-only razer state query, answered with a 0x03 blob.
      static const uint8_t QUERY[] = {0xBB, 0x00, 0x01, 0xB3, 0x00, 0x09};
      this->queue_(core::TX_RAZER, std::vector<uint8_t>(QUERY, QUERY + sizeof(QUERY)));
      break;
    }
    case core::HsAction::NONE:
      break;
  }
}

void LibreveeLamp::update_link_(uint32_t now) {
  bool ok = this->have_frame_ && !(this->request_pending_ && now - this->request_ms_ > this->link_timeout_ms_);
  if (ok != this->link_ok_) {
    this->link_ok_ = ok;
    ESP_LOGI(TAG, "Controller link %s", ok ? "ok" : "lost");
    if (this->link_ok_bs_ != nullptr)
      this->link_ok_bs_->publish_state(ok);
    this->on_link_change_(ok, now);
  }
  // If a request ever timed out, retry TX_STATE_REQUEST every 5 s so the link self-heals
  // automatically instead of staying marked lost forever.
  if (this->have_frame_ && !this->link_ok_ && this->identity_.valid &&
      now - this->last_recover_ms_ >= 5000) {
    this->last_recover_ms_ = now;
    this->queue_(core::TX_STATE_REQUEST, {});
  }
}

void LibreveeLamp::watch_network_(uint32_t now) {
  bool up = network::is_connected();
  if (this->network_seen_ && up == this->network_up_)
    return;
  bool first = !this->network_seen_;
  this->network_seen_ = true;
  this->network_up_ = up;
  if (!up) {
    // Join again on a new socket: lwIP gives every join on one socket another of its few
    // membership slots, and only closing the socket frees them.
    this->multicast_joined_ = false;
    this->scan_sock_.reset();
    this->ctl_sock_.reset();
    this->lan_retry_ms_ = 0;
  }
  // The controller asked for link-change pushes in 0xCF; Wi-Fi alone is state 1.
  if (!first && this->answer_requests_ && this->service_seen_ && this->service_.push_link_changes)
    this->queue_(core::TX_LINK_STATE, {static_cast<uint8_t>(up ? 1 : 0)});
}

// --- sending to the controller ------------------------------------------------------------------

bool LibreveeLamp::time_valid_() {
#ifdef USE_TIME
  return this->time_ != nullptr && this->time_->now().is_valid();
#else
  return false;
#endif
}

void LibreveeLamp::send_versions_() {
  // 0xA8: HW[7] NUL SW[7] NUL MAC[6] 14 zeros
  std::vector<uint8_t> p(36, 0);
  strncpy(reinterpret_cast<char *>(p.data()), this->wifi_hard_.c_str(), 7);
  strncpy(reinterpret_cast<char *>(p.data()) + 8, this->wifi_soft_.c_str(), 7);
  get_mac_address_raw(p.data() + 16);
  this->queue_(core::TX_VERSIONS, std::move(p));
}

void LibreveeLamp::send_clock_() {
#ifdef USE_TIME
  ESPTime t = this->time_->now();
  uint8_t wd = t.day_of_week == 1 ? 7 : static_cast<uint8_t>(t.day_of_week - 1);  // ESPTime: Sunday = 1
  this->queue_(core::TX_CLOCK, {t.second, t.minute, t.hour, t.day_of_month, t.month,
                                static_cast<uint8_t>(t.year & 0xFF), static_cast<uint8_t>(t.year >> 8), wd});
#endif
}

void LibreveeLamp::send_epoch_() {
#ifdef USE_TIME
  uint32_t utc = static_cast<uint32_t>(this->time_->timestamp_now());
  ESPTime local = this->time_->now();
  local.recalc_timestamp_utc(false);
  int32_t offset_min = (static_cast<int32_t>(local.timestamp) - static_cast<int32_t>(utc)) / 60;
  // Total minutes / 60 toward zero, signed remainder (-210 -> -3 h, -30 min), as the stock chip does.
  int8_t hours = static_cast<int8_t>(offset_min / 60);
  int8_t minutes = static_cast<int8_t>(offset_min % 60);
  this->queue_(core::TX_TIME_EPOCH,
               {static_cast<uint8_t>(utc), static_cast<uint8_t>(utc >> 8), static_cast<uint8_t>(utc >> 16),
                static_cast<uint8_t>(utc >> 24), static_cast<uint8_t>(hours), static_cast<uint8_t>(minutes)});
#endif
}

bool LibreveeLamp::queue_(uint8_t cmd, std::vector<uint8_t> payload, bool latest_wins, bool priority) {
  if (cmd == core::TX_APP_FRAMES || cmd == core::TX_TURN || cmd == core::TX_COLOR) {
    const uint32_t now = millis();
    if (cmd == core::TX_APP_FRAMES && core::starts_music(*this->profile_, payload.data(), payload.size())) {
      // The microphone reports go off ahead of the music command (see MicControl).
      this->mic_.set_music(true);
      std::vector<uint8_t> off;
      if (this->mic_.poll(this->gate_, now, off))
        this->queue_(core::TXRX_E_MIC_CONTROL, std::move(off));
    }
    this->mic_.nudge(now);
  }
  if (latest_wins && !this->tx_.empty()) {
    // Razer data frames: only the newest unsent B0 packet matters.
    core::Outgoing &last = this->tx_.back();
    bool same = last.cmd == cmd && (cmd != core::TX_RAZER || (last.payload.size() > 3 && payload.size() > 3 &&
                                                              last.payload[3] == payload[3]));
    if (same) {
      this->tx_bytes_ = this->tx_bytes_ - last.payload.size() + payload.size();
      last.payload = std::move(payload);
      return true;
    }
  }
  bool full = this->tx_.size() >= TX_QUEUE_MAX_ITEMS || this->tx_bytes_ + payload.size() > TX_QUEUE_MAX_BYTES;
  if (full && priority) {
    // Priority control frames (E4 baud switch, fast-baud E3 keepalive): first evict any expendable
    // queued E0 stream frame, and allow up to 2 reserved control slots so bursty traffic can never
    // drop a baud transition or keepalive.
    for (auto it = this->tx_.begin(); it != this->tx_.end(); ++it) {
      if (it->cmd == core::TX_E_STREAM) {
        this->tx_bytes_ -= it->payload.size();
        this->tx_.erase(it);
        break;
      }
    }
    full = this->tx_.size() >= TX_QUEUE_MAX_ITEMS + 2 ||
           this->tx_bytes_ + payload.size() > TX_QUEUE_MAX_BYTES + 64;
  }
  if (full) {
    this->stats_.tx_dropped++;
    ESP_LOGW(TAG, "Controller TX queue full; dropped 0x%02X", cmd);
    return false;
  }
  core::Outgoing o;
  o.cmd = cmd;
  this->tx_bytes_ += payload.size();
  o.payload = std::move(payload);
  this->tx_.push_back(std::move(o));
  return true;
}

void LibreveeLamp::process_tx_(uint32_t now) {
  if (this->tx_.empty())
    return;
  // Hold non-E4 traffic while waiting for the controller's E4 ACK and UART baud switch.
  if (this->baud_.is_switching() && this->baud_.e4_tx_sent())
    return;
  core::Outgoing &o = this->tx_.front();
  uint32_t spacing = TX_SPACING_MS;
  if (o.cmd == core::TX_E_STREAM && o.payload.size() == core::H6072_STREAM_PAYLOAD_LEN)
    spacing = this->h6072_planner_.min_interval_ms();
  if (now - this->last_tx_ms_ < spacing)
    return;
  size_t n = core::build_frame(o.cmd, o.payload.data(), o.payload.size(), this->tx_buf_, sizeof(this->tx_buf_));
  if (n != 0) {
    this->write_array(this->tx_buf_, n);
    if (o.cmd == core::TXRX_E_BAUD)
      this->baud_.on_e4_tx_sent(millis());
    this->stats_.tx_frames++;
    ESP_LOGV(TAG, "TX %02X len=%u", o.cmd, static_cast<unsigned>(o.payload.size()));
    this->log_payload_("TX", o.cmd, o.payload.data(), o.payload.size());
  }
  this->tx_bytes_ -= o.payload.size();
  this->tx_.pop_front();
  this->last_tx_ms_ = now;
}

void LibreveeLamp::check_razer_lease_(uint32_t now) {
  // Stream mode (razer) is left by an explicit exit packet; if the sender disappears the lamp
  // must not stay in it.
  if (!this->razer_active_ || now - this->last_razer_ms_ < this->razer_lease_ms_)
    return;
  this->razer_active_ = false;
  static const uint8_t EXIT[] = {0xBB, 0x00, 0x01, 0xB1, 0x00, 0x0B};
  this->queue_(core::TX_RAZER, std::vector<uint8_t>(EXIT, EXIT + sizeof(EXIT)));
  ESP_LOGI(TAG, "Razer stream idle; sent exit packet");
}

// --- LAN API (stage 2) ----------------------------------------------------------------------------

bool LibreveeLamp::identity_ok_() const {
  return this->identity_.valid && !this->identity_conflict_ && strcmp(this->profile_->sku, this->identity_.sku) == 0;
}

bool LibreveeLamp::status_ready_() const { return this->identity_ok_() && this->light_.valid && this->link_ok_; }

bool LibreveeLamp::writes_ready_() const { return this->status_ready_(); }

bool LibreveeLamp::lan_open_sockets_() {
  auto make = [](uint16_t port) -> std::unique_ptr<socket::Socket> {
    // Loop-monitored socket hooks LwIP's receive callback to wake Application::loop() immediately
    // (< 1 ms instead of waiting up to the 16 ms loop_interval).
    auto s = socket::socket_loop_monitored(AF_INET, SOCK_DGRAM, IPPROTO_IP);
    if (s == nullptr)
      return nullptr;
    int enable = 1;
    s->setsockopt(SOL_SOCKET, SO_REUSEADDR, &enable, sizeof(enable));
    struct sockaddr_storage addr;
    socklen_t len = socket::set_sockaddr(reinterpret_cast<struct sockaddr *>(&addr), sizeof(addr), "0.0.0.0", port);
    if (len == 0 || s->setblocking(false) != 0 || s->bind(reinterpret_cast<struct sockaddr *>(&addr), len) != 0) {
      ESP_LOGE(TAG, "Cannot bind UDP %u (errno %d)", port, errno);
      return nullptr;
    }
    return s;
  };
  this->scan_sock_ = make(LAN_SCAN_PORT);
  this->ctl_sock_ = make(LAN_CONTROL_PORT);
  if (this->scan_sock_ == nullptr || this->ctl_sock_ == nullptr) {
    this->scan_sock_.reset();
    this->ctl_sock_.reset();
    return false;
  }
  return true;
}

void LibreveeLamp::lan_loop_(uint32_t now) {
  if (!this->network_up_)
    return;
  if (this->scan_sock_ == nullptr) {
    if (this->lan_retry_ms_ != 0 && now - this->lan_retry_ms_ < 10000)
      return;
    this->lan_retry_ms_ = now == 0 ? 1 : now;
    if (!this->lan_open_sockets_())
      return;
    ESP_LOGI(TAG, "LAN API listening on UDP %u and %u", LAN_SCAN_PORT, LAN_CONTROL_PORT);
  }
  if (!this->multicast_joined_) {
    if (socket::join_multicast_group(this->scan_sock_.get(), LAN_MULTICAST_GROUP)) {
      this->multicast_joined_ = true;
      ESP_LOGI(TAG, "Joined multicast %s", LAN_MULTICAST_GROUP);
    } else if (now - this->lan_retry_ms_ >= 10000) {
      this->lan_retry_ms_ = now;
      ESP_LOGW(TAG, "Cannot join multicast %s (errno %d); direct scans still work", LAN_MULTICAST_GROUP, errno);
    }
  }
  this->lan_service_(this->scan_sock_.get());
  this->lan_service_(this->ctl_sock_.get());
}

void LibreveeLamp::lan_service_(socket::Socket *sock) {
  for (int i = 0; i < LAN_DATAGRAMS_PER_LOOP; i++) {
    struct sockaddr_storage from;
    socklen_t from_len = sizeof(from);
    ssize_t n = sock->recvfrom(this->lan_buf_, sizeof(this->lan_buf_), reinterpret_cast<struct sockaddr *>(&from),
                               &from_len);
    if (n <= 0)
      return;
    this->stats_.lan_rx++;
    if (from.ss_family != AF_INET || static_cast<size_t>(n) > core::LanParser::MAX_DOCUMENT) {
      this->stats_.lan_bad++;
      continue;
    }
    this->lan_handle_(this->lan_buf_, static_cast<size_t>(n), *reinterpret_cast<struct sockaddr_in *>(&from));
  }
}

void LibreveeLamp::lan_reply_(const char *text, size_t len, const struct sockaddr_in &from) {
  if (len == 0)
    return;
  struct sockaddr_in to = from;
  to.sin_port = htons(LAN_REPLY_PORT);
  // Replies always go to the sender's address on the fixed reply port; a lost reply is not retried.
  this->ctl_sock_->sendto(text, len, 0, reinterpret_cast<struct sockaddr *>(&to), sizeof(to));
}

void LibreveeLamp::lan_handle_(const uint8_t *data, size_t len, const struct sockaddr_in &from) {
  using namespace core;
  LanRequest req;
  if (!LanParser::parse(reinterpret_cast<const char *>(data), len, req)) {
    this->stats_.lan_bad++;
    return;
  }
  char buf[512];
  switch (req.cmd) {
    case LanCmd::SCAN: {
      if (!this->identity_ok_())
        return;
      char ip[network::IP_ADDRESS_BUFFER_SIZE] = {};
      bool have_ip = false;
      for (auto &addr : network::get_ip_addresses()) {
        if (addr.is_ip4()) {
          addr.str_to(ip);
          have_ip = true;
          break;
        }
      }
      if (!have_ip)
        return;
      size_t n = format_scan_reply(buf, sizeof(buf), ip, this->identity_, this->wifi_hard_.c_str(),
                                   this->wifi_soft_.c_str());
      this->lan_reply_(buf, n, from);
      return;
    }
    case LanCmd::DEV_STATUS:
      if (this->status_ready_())
        this->lan_reply_(buf, format_dev_status_reply(buf, sizeof(buf), this->light_), from);
      return;
    case LanCmd::STATUS:
      if (this->status_ready_()) {
        // Stock replies with the controller's pass-through blob; the fallback is the observed
        // BB 01 00 B2 00 08 record.
        static const uint8_t FALLBACK[] = {0xBB, 0x01, 0x00, 0xB2, 0x00, 0x08};
        std::string pt = base64_encode(this->pt_blob_.empty() ? FALLBACK : this->pt_blob_.data(),
                                       this->pt_blob_.empty() ? sizeof(FALLBACK) : this->pt_blob_.size());
        this->lan_reply_(buf, format_status_reply(buf, sizeof(buf), this->light_, pt), from);
      }
      return;
    case LanCmd::ONLINE:
      if (this->link_ok_)
        this->lan_reply_(buf, format_online_reply(buf, sizeof(buf)), from);
      return;
    case LanCmd::TURN:
    case LanCmd::BRIGHTNESS:
    case LanCmd::COLORWC:
    case LanCmd::PT_REAL:
    case LanCmd::RAZER: {
      if (this->lan_api_mode_ == core::LanApiMode::STREAM_ONLY && req.cmd != LanCmd::RAZER) {
        this->stats_.lan_rejected++;
        return;
      }
      if (!this->writes_ready_()) {
        this->stats_.lan_not_ready++;
        return;
      }
      std::vector<Outgoing> frames;
      uint8_t razer_max =
          (req.cmd == LanCmd::RAZER && this->razer_direct_ && this->is_h6072_stream_()) ? core::H6072_NUM_PIXELS : 0;
      if (translate_write(req, frames, *this->profile_, razer_max) != Reject::NONE) {
        this->stats_.lan_rejected++;
        return;
      }
      if (req.cmd == LanCmd::RAZER && !(this->razer_direct_ && this->gate_.stream_ok())) {
        // Stock Razer path: same gates as the DDP fallback. While the E3 probe is still undecided the
        // controller may turn out to be patched (stream through E0 instead), and a lamp that is off
        // must not be woken by a stray packet. Only "exit" (B1 00) is always let through.
        const std::vector<uint8_t> &p = frames[0].payload;
        bool exit_only = p.size() > 4 && p[3] == core::RAZER_B1 && p[4] == 0;
        bool probing = this->probe_patched_ && (this->gate_.state() == core::PatchGate::State::UNKNOWN ||
                                                this->gate_.state() == core::PatchGate::State::PROBING);
        if (!exit_only && (probing || !this->light_.on)) {
          this->stats_.lan_not_ready++;
          return;
        }
      }
      this->stats_.lan_writes++;
      if (req.cmd == LanCmd::RAZER && this->razer_direct_ && this->gate_.stream_ok()) {
        this->lan_razer_direct_(frames[0].payload);
        return;
      }
      bool razer = req.cmd == LanCmd::RAZER;
      if (req.cmd == LanCmd::TURN && req.value == 0 && this->motor_.valid && this->motor_.mode != 0) {
        this->motor_.mode = 0;
        this->motor_.freq_hz = 0;
        if (this->light_.valid)
          this->publish_light_();
      }
      for (auto &f : frames) {
        if (razer) {
          // B1 data[0] is the stream enable flag; any razer packet refreshes the lease.
          this->last_razer_ms_ = millis();
          if (f.payload[3] == 0xB1 && f.payload.size() > 4)
            this->razer_active_ = f.payload[4] != 0;
          else if (f.payload[3] == 0xB0)
            this->razer_active_ = true;
        }
        bool latest_wins = razer && f.payload[3] == 0xB0;
        this->queue_(f.cmd, std::move(f.payload), latest_wins);
      }
      return;
    }
    default:
      this->stats_.lan_bad++;
      return;
  }
}

// --- DDP direct streaming receiver (UDP 4048) -----------------------------------------------------

bool LibreveeLamp::ddp_open_socket_() {
  auto s = socket::socket_loop_monitored(AF_INET, SOCK_DGRAM, IPPROTO_IP);
  if (s == nullptr)
    return false;
  int enable = 1;
  s->setsockopt(SOL_SOCKET, SO_REUSEADDR, &enable, sizeof(enable));
  struct sockaddr_storage addr;
  socklen_t len =
      socket::set_sockaddr(reinterpret_cast<struct sockaddr *>(&addr), sizeof(addr), "0.0.0.0", this->ddp_port_);
  if (len == 0 || s->setblocking(false) != 0 || s->bind(reinterpret_cast<struct sockaddr *>(&addr), len) != 0) {
    ESP_LOGE(TAG, "Cannot bind DDP UDP %u (errno %d)", this->ddp_port_, errno);
    return false;
  }
  this->ddp_sock_ = std::move(s);
  return true;
}

void LibreveeLamp::ddp_loop_(uint32_t now) {
  if (!this->network_up_)
    return;
  if (this->ddp_sock_ == nullptr) {
    if (this->ddp_retry_ms_ != 0 && now - this->ddp_retry_ms_ < 10000)
      return;
    this->ddp_retry_ms_ = now == 0 ? 1 : now;
    if (!this->ddp_open_socket_())
      return;
    ESP_LOGI(TAG, "DDP receiver listening on UDP %u (%s, reverse=%s)", this->ddp_port_, this->profile_->sku,
             YESNO(this->ddp_reverse_));
  }
  this->ddp_service_();
}

void LibreveeLamp::ddp_service_() {
  std::vector<uint8_t> reply;
  for (int i = 0; i < DDP_DATAGRAMS_PER_LOOP; i++) {
    struct sockaddr_storage from;
    socklen_t from_len = sizeof(from);
    ssize_t n = this->ddp_sock_->recvfrom(this->ddp_buf_, sizeof(this->ddp_buf_),
                                          reinterpret_cast<struct sockaddr *>(&from), &from_len);
    if (n <= 0)
      return;
    if (from.ss_family != AF_INET) {
      this->ddp_.rx++;
      this->ddp_.bad++;
      continue;
    }
    reply.clear();
    core::DdpReceiver::Result res = this->ddp_.feed(this->ddp_buf_, static_cast<size_t>(n), reply);
    if (res == core::DdpReceiver::Result::QUERY_REPLY && !reply.empty()) {
      this->ddp_sock_->sendto(reply.data(), reply.size(), 0, reinterpret_cast<struct sockaddr *>(&from), from_len);
    } else if (res == core::DdpReceiver::Result::PUSH) {
      this->ddp_handle_push_();
    }
  }
}

void LibreveeLamp::ddp_handle_push_() {
  // Never wake or turn on an off lamp from stray UDP packets.
  if (!this->stream_ready_())
    return;
  const uint8_t *buf = this->ddp_.frame_data();
  size_t len = this->ddp_.frame_len();
  if (len == 0)
    return;
  if (this->gate_.patched()) {
    // If a stock Razer lease was somehow armed earlier, exit it before submitting E0 so
    // check_razer_lease_() can never fire a delayed B1 00 exit mid-stream.
    if (this->razer_active_ && this->gate_.stream_ok()) {
      this->razer_active_ = false;
      static const uint8_t EXIT[] = {0xBB, 0x00, 0x01, 0xB1, 0x00, 0x0B};
      this->queue_(core::TX_RAZER, std::vector<uint8_t>(EXIT, EXIT + sizeof(EXIT)));
    }
    if (this->is_h6072_stream_()) {
      core::H6072StreamFrame f;
      if (core::ddp_to_h6072_stream(buf, len, this->ddp_reverse_, this->stream_lease_ms_, f))
        this->submit_h6072_stream_(f);
    } else if (this->is_h60b0_v2_stream_()) {
      core::H60B0StreamFrameV2 f;
      if (core::ddp_to_h60b0_stream_v2(buf, len, this->stream_lease_ms_, f))
        this->submit_h60b0_stream_v2_(f);
    } else if (this->gate_.stream_ok()) {
      core::H60B0StreamFrameV2 v2;
      if (core::ddp_to_h60b0_stream_v2(buf, len, this->stream_lease_ms_, v2)) {
        core::StreamFrame f;
        memcpy(f.ring, v2.ring, sizeof(f.ring));
        f.ripple_a = v2.ripple_ww;
        f.ripple_b = v2.ripple_cw;
        f.warm = v2.bottom_ww;
        f.cold = v2.bottom_cw;
        this->submit_stream_(f);
      }
    }
    return;
  }
  // When E3 probing is enabled, wait until the probe completes (patched or stock) before falling
  // back to stock Razer so continuous DDP traffic at boot never arms razer_active_ prematurely.
  if (this->probe_patched_ &&
      (this->gate_.state() == core::PatchGate::State::UNKNOWN ||
       this->gate_.state() == core::PatchGate::State::PROBING)) {
    return;
  }
  // Stock controller fallback: downsample RGB pixels to a Razer B0 frame.
  std::vector<uint8_t> pkt;
  if (!core::ddp_to_razer_b0(buf, len, *this->profile_, this->ddp_reverse_, pkt))
    return;
  if (!this->razer_active_) {
    static const uint8_t ENTER[] = {0xBB, 0x00, 0x01, 0xB1, 0x01, 0x0A};
    this->queue_(core::TX_RAZER, std::vector<uint8_t>(ENTER, ENTER + sizeof(ENTER)));
    this->razer_active_ = true;
  }
  this->last_razer_ms_ = millis();
  this->queue_(core::TX_RAZER, std::move(pkt), /*latest_wins=*/true);
}

// --- presentation ---------------------------------------------------------------------------------

void LibreveeLamp::publish_identity_() {
  if (this->version_ts_ != nullptr) {
    char text[64];
    snprintf(text, sizeof(text), "%s BLE hw %s sw %s", this->identity_.sku, this->identity_.ble_hard,
             this->identity_.ble_soft);
    this->version_ts_->publish_state(text);
  }
  if (this->device_id_ts_ != nullptr)
    this->device_id_ts_->publish_state(this->identity_.device_id);
}

void LibreveeLamp::publish_light_() {
  if (this->light_ts_ != nullptr) {
    char text[64];
    if (!this->light_.on)
      snprintf(text, sizeof(text), "off (%u%%)", this->light_.brightness);
    else if (this->light_.kelvin != 0)
      snprintf(text, sizeof(text), "on %u%% %uK", this->light_.brightness, this->light_.kelvin);
    else
      snprintf(text, sizeof(text), "on %u%% rgb(%u,%u,%u)", this->light_.brightness, this->light_.r, this->light_.g,
               this->light_.b);
    if (this->last_light_ != text) {
      this->last_light_ = text;
      this->light_ts_->publish_state(text);
    }
  }
  if (this->state_json_ts_ != nullptr) {
    static const uint8_t FALLBACK[] = {0xBB, 0x01, 0x00, 0xB2, 0x00, 0x08};
    std::string pt = core::base64_encode(this->pt_blob_.empty() ? FALLBACK : this->pt_blob_.data(),
                                         this->pt_blob_.empty() ? sizeof(FALLBACK) : this->pt_blob_.size());
    char jbuf[core::MAX_TEXT_STATE + 1];
    size_t n = core::format_state_json(jbuf, sizeof(jbuf), this->light_, pt, this->gate_.patched(), this->gate_.caps(),
                                       this->gate_.num_pixels(), &this->zones_, &this->motor_, this->power_budget_);
    if (n != 0 && this->last_state_json_ != jbuf) {
      this->last_state_json_.assign(jbuf, n);
      this->state_json_ts_->publish_state(this->last_state_json_);
    }
  }
  this->sync_esphome_light_();
}

void LibreveeLamp::sync_esphome_light_() {
#ifdef USE_LIGHT
  if (this->light_state_ == nullptr || !this->light_.valid)
    return;
  auto values = this->light_state_->current_values;
  values.set_state(this->light_.on);
  uint8_t b = this->light_.brightness;
  if (b < 1)
    b = 1;
  if (b > 100)
    b = 100;
  values.set_brightness(static_cast<float>(b) / 100.0f);
  if (this->light_.kelvin != 0) {
    values.set_color_mode(light::ColorMode::COLOR_TEMPERATURE);
    values.set_color_temperature_kelvin(static_cast<float>(this->light_.kelvin));
  } else {
    values.set_color_mode(light::ColorMode::RGB);
    values.set_red(static_cast<float>(this->light_.r) / 255.0f);
    values.set_green(static_cast<float>(this->light_.g) / 255.0f);
    values.set_blue(static_cast<float>(this->light_.b) / 255.0f);
  }
  this->light_state_->set_external_state(values);
#endif
}

void LibreveeLamp::publish_pt_reply_(const uint8_t *p, size_t len) {
  if (this->pt_reply_ts_ == nullptr)
    return;
  const std::string encoded = core::format_pt_reply_b64(p, len);
  if (encoded.empty())
    return;
  const uint32_t now = millis();
  if (now - this->last_pt_reply_ms_ >= core::PT_REPLY_BURST_MS)
    this->pt_reply_burst_.clear();
  this->last_pt_reply_ms_ = now;
  core::append_pt_reply(this->pt_reply_burst_, encoded);
  this->pt_reply_ts_->publish_state(this->pt_reply_burst_);
}

// --- direct ESPHome control commands --------------------------------------------------------------

bool LibreveeLamp::send_turn(bool on) {
  if (!this->writes_ready_()) {
    this->stats_.api_rejected++;
    return false;
  }
  this->queue_(core::TX_TURN, {static_cast<uint8_t>(on ? 1 : 0)});
  if (!on && this->motor_.valid && this->motor_.mode != 0) {
    this->motor_.mode = 0;
    this->motor_.freq_hz = 0;
    if (this->light_.valid)
      this->publish_light_();
  }
  return true;
}

bool LibreveeLamp::send_brightness(int32_t value) {
  if (!this->writes_ready_() || value < 1 || value > 100) {
    this->stats_.api_rejected++;
    return false;
  }
  this->queue_(core::TX_BRIGHTNESS, {static_cast<uint8_t>(value)});
  return true;
}

bool LibreveeLamp::send_colorwc(int32_t r, int32_t g, int32_t b, int32_t kelvin) {
  if (!this->writes_ready_()) {
    this->stats_.api_rejected++;
    return false;
  }
  core::LanRequest req;
  req.cmd = core::LanCmd::COLORWC;
  req.has_r = req.has_g = req.has_b = true;
  req.r = r;
  req.g = g;
  req.b = b;
  req.has_kelvin = true;
  req.kelvin = kelvin;
  std::vector<core::Outgoing> frames;
  uint8_t razer_max = (this->razer_direct_ && this->is_h6072_stream_()) ? core::H6072_NUM_PIXELS : 0;
  if (core::translate_write(req, frames, *this->profile_, razer_max) != core::Reject::NONE) {
    this->stats_.api_rejected++;
    return false;
  }
  for (auto &f : frames)
    this->queue_(f.cmd, std::move(f.payload));
  return true;
}

bool LibreveeLamp::send_pt_real(const std::vector<std::string> &commands) {
  if (!this->writes_ready_() || commands.empty()) {
    this->stats_.api_rejected++;
    return false;
  }
  core::LanRequest req;
  req.cmd = core::LanCmd::PT_REAL;
  req.has_command = true;
  req.command = commands;
  std::vector<core::Outgoing> frames;
  uint8_t razer_max = (this->razer_direct_ && this->is_h6072_stream_()) ? core::H6072_NUM_PIXELS : 0;
  if (core::translate_write(req, frames, *this->profile_, razer_max) != core::Reject::NONE) {
    this->stats_.api_rejected++;
    return false;
  }
  for (auto &f : frames)
    this->queue_(f.cmd, std::move(f.payload));
  return true;
}

bool LibreveeLamp::send_razer(const std::string &pt_b64) {
  if (!this->writes_ready_() || pt_b64.empty()) {
    this->stats_.api_rejected++;
    return false;
  }
  core::LanRequest req;
  req.cmd = core::LanCmd::RAZER;
  req.has_pt = true;
  req.pt = pt_b64;
  std::vector<core::Outgoing> frames;
  uint8_t razer_max = (this->razer_direct_ && this->is_h6072_stream_()) ? core::H6072_NUM_PIXELS : 0;
  if (core::translate_write(req, frames, *this->profile_, razer_max) != core::Reject::NONE) {
    this->stats_.api_rejected++;
    return false;
  }
  if (this->razer_direct_ && this->gate_.stream_ok()) {
    this->lan_razer_direct_(frames[0].payload);
    return true;
  }
  for (auto &f : frames) {
    this->last_razer_ms_ = millis();
    if (f.payload[3] == 0xB1 && f.payload.size() > 4)
      this->razer_active_ = f.payload[4] != 0;
    else if (f.payload[3] == 0xB0)
      this->razer_active_ = true;
    bool latest_wins = f.payload[3] == 0xB0;
    this->queue_(f.cmd, std::move(f.payload), latest_wins);
  }
  return true;
}

bool LibreveeLamp::send_gradient(bool on) {
  if (!this->writes_ready_()) {
    this->stats_.api_rejected++;
    return false;
  }
  uint8_t frame[20];
  core::build_gradient_frame(on, frame);
  this->queue_(core::TX_APP_FRAMES, std::vector<uint8_t>(frame, frame + sizeof(frame)));
  if (this->gradient_switch_ != nullptr)
    this->gradient_switch_->publish_state(on);
  return true;
}

void LibreveeLamp::request_state() {
  if (!this->identity_ok_())
    return;
  this->mark_request_(millis());
  this->queue_(core::TX_STATE_REQUEST, {});
}

void LibreveeLamp::publish_stats_(uint32_t now) {
  if (this->stats_ts_ == nullptr || now - this->last_stats_ms_ < 10000)
    return;
  this->last_stats_ms_ = now;
  char text[core::MAX_TEXT_STATE + 1];  // huge counters truncate rather than lose the whole state
  int n = snprintf(text, sizeof(text),
                   "rx %" PRIu32 " badsum %" PRIu32 " badlen %" PRIu32 " tmo %" PRIu32 " junk %" PRIu32 " unk %" PRIu32
                   " (0x%02X) ign %" PRIu32 " bad %" PRIu32 " | tx %" PRIu32 " drop %" PRIu32 " | lan %" PRIu32
                   " bad %" PRIu32 " wr %" PRIu32 " rej %" PRIu32 " nr %" PRIu32 " | wake %" PRIu32 " | api rej %" PRIu32
                   " zone rej %" PRIu32 " mismatch %" PRIu32,
                   this->parser_.frames_ok, this->parser_.bad_checksum, this->parser_.bad_length,
                   this->parser_.timeouts, this->parser_.garbage_bytes, this->stats_.rx_unknown,
                   this->stats_.last_unknown_cmd, this->stats_.rx_ignored, this->stats_.rx_malformed,
                   this->stats_.tx_frames, this->stats_.tx_dropped, this->stats_.lan_rx, this->stats_.lan_bad,
                   this->stats_.lan_writes, this->stats_.lan_rejected, this->stats_.lan_not_ready,
                   this->stats_.wake_requests, this->stats_.api_rejected, this->stats_.zone_rejected,
                   this->stats_.zone_mismatch);
  if (this->ddp_enabled_ && n > 0 && static_cast<size_t>(n) < sizeof(text)) {
    snprintf(text + n, sizeof(text) - static_cast<size_t>(n), " | ddp %" PRIu32 "/%" PRIu32, this->ddp_.push,
             this->ddp_.bad);
  }
  if (this->last_stats_ != text) {
    this->last_stats_ = text;
    this->stats_ts_->publish_state(text);
  }
}

// --- patched controller: probe, microphone, direct stream ---------------------------------------------

// E-commands (0xE0..0xE3) exist only on the patched controller firmware. Every send below goes
// through core::PatchGate, which opens only after an E3 answer with protocol >= 2.

void LibreveeLamp::on_link_change_(bool ok, uint32_t now) {
  if (!this->probe_patched_)
    return;
  // A controller that was gone may have reset or been swapped: nothing about it is known any more.
  // An open stream lease lapses by itself, and the microphone is off after every controller reset.
  this->planner_.reset();
  this->h6072_planner_.reset();
  this->mic_.reset();
  this->motor_ = core::MotorState{};
  this->power_budget_ = 0;
  if (!ok && this->baud_.force_base(now))
    this->apply_uart_baud_(core::BaudManager::BASE_BAUD);
  if (ok)
    this->gate_.restart(now);
  else
    this->gate_.reset();
}

void LibreveeLamp::run_patch_(uint32_t now) {
  if (!this->probe_patched_)
    return;
  if (this->gate_.probe_due(now)) {
    // Empty request; a stock controller drops the unknown command without any reply.
    this->queue_(core::TXRX_E_PROBE, {});
  }
  this->h6072_planner_.expire(now);
  this->planner_.expire(now);
  std::vector<uint8_t> payload;
  bool want_fast = (this->is_h6072_stream_() && this->h6072_planner_.active_or_pending()) ||
                   (this->is_h60b0_v2_stream_() && this->planner_.active_or_pending());
  switch (this->baud_.poll(this->gate_, now, want_fast, payload)) {
    case core::BaudManager::Action::SEND_E4:
      if (!this->queue_(core::TXRX_E_BAUD, std::move(payload), false, true)) {
        if (this->baud_.force_base(now))
          this->apply_uart_baud_(core::BaudManager::BASE_BAUD);
      }
      break;
    case core::BaudManager::Action::SEND_KEEPALIVE:
      this->queue_(core::TXRX_E_PROBE, {}, false, true);
      break;
    case core::BaudManager::Action::APPLY_BAUD:
      this->apply_uart_baud_(this->baud_.current_baud());
      break;
    case core::BaudManager::Action::NONE:
      break;
  }
  if (this->mic_.state_due(this->gate_, now))
    this->queue_(core::TX_STATE_REQUEST, {});
  payload.clear();
  if (this->mic_.poll(this->gate_, now, payload))
    this->queue_(core::TXRX_E_MIC_CONTROL, std::move(payload));
  payload.clear();
  if (!this->baud_.is_switching()) {
    if (this->h6072_planner_.poll(this->gate_, now, payload))
      this->queue_(core::TX_E_STREAM, std::move(payload), true);
    payload.clear();
    if (this->planner_.poll(this->gate_, now, payload))
      this->queue_(core::TX_E_STREAM, std::move(payload), true);
  }

  // The switch is the user's choice. If the controller turns out to be stock, or never confirms,
  // drop it back to off instead of showing a state that is not true.
  bool unavailable = this->gate_.state() == core::PatchGate::State::STOCK ||
                     (this->gate_.mic_ok() && this->mic_.gave_up(now));
  if (this->mic_.wanted() && unavailable) {
    ESP_LOGW(TAG, "Microphone reports unavailable (controller not patched or no E2 answer); switch set back to off");
    this->mic_.set_wanted(false);
    if (this->mic_switch_ != nullptr)
      this->mic_switch_->publish_state(false);
  }
  this->publish_patch_(now);
}

bool LibreveeLamp::on_patch_frame_(uint8_t cmd, const uint8_t *p, size_t len, uint32_t now) {
  switch (cmd) {
    case core::TXRX_E_PROBE: {
      bool was_patched = this->gate_.patched();
      uint8_t old_caps = this->gate_.caps();
      uint8_t old_px = this->gate_.num_pixels();
      if (this->gate_.on_probe_reply(p, len)) {
        if (!was_patched || old_caps != this->gate_.caps() || old_px != this->gate_.num_pixels()) {
          ESP_LOGI(TAG,
                   "Patched controller: protocol %u, patch %u, capabilities 0x%02X, lease limit %u ms, pixels %u",
                   this->gate_.protocol(), this->gate_.patch_id(), this->gate_.caps(), this->gate_.max_lease_ms(),
                   this->gate_.num_pixels());
          if (this->light_.valid)
            this->publish_light_();
        }
      } else {
        this->stats_.rx_ignored++;
        ESP_LOGW(TAG, "Controller answered E3 with an unusable reply (%u B); E-commands stay off",
                 static_cast<unsigned>(len));
      }
      return true;
    }
    case core::TXRX_E_MIC_CONTROL:
      if (this->mic_.on_reply(this->gate_, now, p, len)) {
        ESP_LOGI(TAG, "Microphone reports %s (controller limit %u/s)", this->mic_.confirmed() ? "on" : "off",
                 this->mic_.max_reports_per_s());
        if (!this->mic_.confirmed())
          this->publish_microphone_(0, 0, false);
      } else {
        this->stats_.rx_ignored++;
      }
      return true;
    case core::RX_E_MIC_REPORT: {
      core::MicReport r;
      if (this->mic_.decode_report(this->gate_, now, p, len, r))
        this->publish_microphone_(r.level, r.peak, r.beat);
      else
        this->stats_.rx_ignored++;
      return true;
    }
    case core::TXRX_E_BAUD: {
      uint32_t new_baud = 0;
      if (this->baud_.on_reply(this->gate_, p, len, now, new_baud)) {
        if (new_baud != 0)
          this->apply_uart_baud_(new_baud);
      } else {
        this->stats_.rx_ignored++;
      }
      return true;
    }
    case core::RX_E_RF_KEY: {
      if (len == 1) {
        core::RfKeyEvent ev;
        if (core::decode_rf_key(this->gate_, p, len, this->rf_seq_, ev)) {
          // Controller already released any active E0 lease when an RF remote key was pressed.
          this->h6072_planner_.on_controller_released();
          this->tx_bytes_ -= core::drop_queued_leases(this->tx_);
          this->mic_.nudge(now);  // the remote's music key
          this->publish_rf_event_(ev);
        } else {
          this->stats_.rx_ignored++;
        }
      } else if (len == 2) {
        core::ButtonEvent ev;
        if (core::decode_button_event(this->gate_, p, len, this->rf_seq_, ev)) {
          // Controller already released any active E0 lease when a physical button was pressed.
          this->planner_.on_controller_released();
          this->tx_bytes_ -= core::drop_queued_leases(this->tx_);
          this->mic_.nudge(now);  // the lamp's music button
          this->publish_button_event_(ev);
        } else {
          this->stats_.rx_ignored++;
        }
      } else {
        this->stats_.rx_ignored++;
      }
      return true;
    }
    case core::TXRX_E_MOTOR: {
      core::MotorState m;
      if (core::decode_motor_reply(this->gate_, p, len, m)) {
        this->motor_ = m;
        ESP_LOGI(TAG, "Ripple motor: mode %u freq %u Hz osc %u s dir %u", m.mode, m.freq_hz, m.osc_period_s, m.dir);
        if (this->light_.valid)
          this->publish_light_();
      } else {
        this->stats_.rx_ignored++;
      }
      return true;
    }
    case core::TXRX_E_POWER_BUDGET: {
      uint8_t pct = 0;
      if (core::decode_power_budget_reply(this->gate_, p, len, pct)) {
        this->power_budget_ = pct;
        this->planner_.set_power_budget_pct(pct);
        ESP_LOGI(TAG, "Combined 3-zone power budget confirmed: %u%%", pct);
        if (this->light_.valid)
          this->publish_light_();
      } else {
        this->stats_.rx_ignored++;
      }
      return true;
    }
    default:
      return false;
  }
}

void LibreveeLamp::publish_rf_event_(const core::RfKeyEvent &ev) {
  ESP_LOGI(TAG, "RF remote key: %s (0x%02X, seq %" PRIu32 ")", ev.name, ev.code, ev.seq);
  if (this->rf_key_ts_ != nullptr)
    this->rf_key_ts_->publish_state(ev.name);
  if (this->rf_event_ts_ != nullptr) {
    char jbuf[96];
    if (core::format_rf_event_json(jbuf, sizeof(jbuf), ev) != 0)
      this->rf_event_ts_->publish_state(jbuf);
  }
}

void LibreveeLamp::publish_button_event_(const core::ButtonEvent &ev) {
  ESP_LOGI(TAG, "Physical button: %s %s (btn=%u evt=%u seq %" PRIu32 ")", ev.button, ev.event, ev.btn_id, ev.event_id,
           ev.seq);
  if (this->rf_key_ts_ != nullptr) {
    char label[40];
    snprintf(label, sizeof(label), "%s_%s", ev.button, ev.event);
    this->rf_key_ts_->publish_state(label);
  }
  if (this->rf_event_ts_ != nullptr || this->button_event_ts_ != nullptr) {
    char jbuf[128];
    if (core::format_button_event_json(jbuf, sizeof(jbuf), ev) != 0) {
      if (this->rf_event_ts_ != nullptr)
        this->rf_event_ts_->publish_state(jbuf);
      if (this->button_event_ts_ != nullptr)
        this->button_event_ts_->publish_state(jbuf);
    }
  }
}

bool LibreveeLamp::apply_uart_baud_(uint32_t baud) {
  this->h6072_planner_.set_min_interval_ms(core::H6072StreamPlanner::min_interval_for_baud(baud));
#ifdef USE_LIBRETINY
  auto *lt_uart = static_cast<uart::LibreTinyUARTComponent *>(this->parent_);
  if (lt_uart == nullptr || lt_uart->get_hw_serial_number() < 0 || lt_uart->get_hw_serial() == nullptr)
    return false;
  this->flush();
  delayMicroseconds(200);
  auto *ser = static_cast<SerialClass *>(lt_uart->get_hw_serial());
  ser->configure(baud, lt_uart->get_config());
  {
    InterruptLock lock;
    uint8_t dummy = 0;
    while (this->available() > 0 && this->read_byte(&dummy)) {
    }
  }
  this->parser_.reset();
  ESP_LOGI(TAG, "Controller UART0 switched to %" PRIu32 " baud", baud);
  return true;
#else
  (void) baud;
  return false;
#endif
}

void LibreveeLamp::publish_microphone_(uint8_t level, uint8_t peak, bool beat) {
  if (this->mic_level_ != nullptr)
    this->mic_level_->publish_state(level);
  if (this->mic_peak_ != nullptr)
    this->mic_peak_->publish_state(peak);
  if (this->mic_beat_ != nullptr)
    this->mic_beat_->publish_state(beat);
}

void LibreveeLamp::publish_patch_(uint32_t now) {
  if (this->patch_ts_ == nullptr || now - this->last_patch_ms_ < 1000)
    return;
  this->last_patch_ms_ = now;
  char text[160];
  using State = core::PatchGate::State;
  switch (this->gate_.state()) {
    case State::UNKNOWN:
      snprintf(text, sizeof(text), "unknown (controller link down)");
      break;
    case State::PROBING:
      snprintf(text, sizeof(text), "probing");
      break;
    case State::STOCK:
      snprintf(text, sizeof(text), "stock (no E3 answer): E-commands off");
      break;
    case State::PATCHED: {
      uint32_t s_sent = this->is_h6072_stream_() ? this->h6072_planner_.sent() : this->planner_.sent();
      uint32_t s_stop = this->is_h6072_stream_() ? this->h6072_planner_.stops() : this->planner_.stops();
      uint32_t s_drop = this->is_h6072_stream_() ? this->h6072_planner_.coalesced() : this->planner_.coalesced();
      uint32_t s_rej = this->is_h6072_stream_()
                           ? (this->h6072_planner_.rejected_stock() + this->h6072_planner_.rejected_not_ready())
                           : (this->planner_.rejected_stock() + this->planner_.rejected_not_ready());
      snprintf(text, sizeof(text),
               "patched proto %u id %u caps 0x%02X px %u lease %u ms baud %" PRIu32 " | stream %" PRIu32
               " stop %" PRIu32 " drop %" PRIu32 " rej %" PRIu32 " | mic %s",
               this->gate_.protocol(), this->gate_.patch_id(), this->gate_.caps(), this->gate_.num_pixels(),
               this->gate_.max_lease_ms(), this->baud_.current_baud(), s_sent, s_stop, s_drop, s_rej,
               this->mic_.confirmed() ? "on" : "off");
      break;
    }
  }
  if (this->last_patch_ != text) {
    this->last_patch_ = text;
    this->patch_ts_->publish_state(text);
  }
}

bool LibreveeLamp::stream_ready_() const { return this->writes_ready_() && this->light_.on; }

bool LibreveeLamp::submit_stream_(const core::StreamFrame &f) {
  if (this->planner_.submit(this->gate_, this->stream_ready_(), f) == core::StreamPlanner::Submit::ACCEPTED)
    return true;
  uint32_t now = millis();
  if (now - this->last_stream_warn_ms_ >= 10000) {
    this->last_stream_warn_ms_ = now;
    ESP_LOGW(TAG, "Stream frame refused: %s", this->gate_.stream_ok() ? "lamp not ready or off" : "controller is not patched");
  }
  return false;
}

bool LibreveeLamp::stream_frame(const std::vector<int32_t> &ring, int32_t ripple_a, int32_t ripple_b, int32_t warm,
                                int32_t cold) {
  auto bad = [](int32_t v) { return v < 0 || v > 255; };
  bool ok = ring.size() == sizeof(core::StreamFrame::ring) && !bad(ripple_a) && !bad(ripple_b) && !bad(warm) && !bad(cold);
  for (size_t i = 0; ok && i < ring.size(); i++)
    ok = !bad(ring[i]);
  if (!ok) {
    this->stats_.api_rejected++;
    ESP_LOGW(TAG, "stream: needs 24 ring values and four channels, all 0-255; frame ignored");
    return false;
  }
  core::StreamFrame f;
  for (size_t i = 0; i < ring.size(); i++)
    f.ring[i] = static_cast<uint8_t>(ring[i]);
  f.ripple_a = static_cast<uint8_t>(ripple_a);
  f.ripple_b = static_cast<uint8_t>(ripple_b);
  f.warm = static_cast<uint8_t>(warm);
  f.cold = static_cast<uint8_t>(cold);
  return this->submit_stream_(f);
}

bool LibreveeLamp::submit_h6072_stream_(const core::H6072StreamFrame &f, uint16_t lease_override) {
  if (this->h6072_planner_.submit(this->gate_, this->stream_ready_(), f, lease_override) ==
      core::H6072StreamPlanner::Submit::ACCEPTED)
    return true;
  uint32_t now = millis();
  if (now - this->last_stream_warn_ms_ >= 10000) {
    this->last_stream_warn_ms_ = now;
    ESP_LOGW(TAG, "H6072 stream frame refused: %s",
             this->is_h6072_stream_() ? "lamp not ready or off" : "controller is not H6072 Patch 2");
  }
  return false;
}

bool LibreveeLamp::stream_frame_h6072(const std::string &pixels_b64, int32_t ww, int32_t cw, int32_t lease_ms) {
  if (lease_ms == 0) {
    if (!this->is_h6072_stream_()) {
      this->stats_.api_rejected++;
      return false;
    }
    this->stream_stop();
    return true;
  }
  if (ww < 0 || ww > core::H6072_WHITE_CH_CAP || cw < 0 || cw > core::H6072_WHITE_CH_CAP || lease_ms < -1 ||
      lease_ms > 1000) {
    this->stats_.api_rejected++;
    ESP_LOGW(TAG, "stream_h6072: ww/cw must be 0..2399 and lease_ms -1..1000; frame ignored");
    return false;
  }
  core::H6072StreamFrame f;
  int decoded = core::base64_decode(pixels_b64, f.pixels, core::H6072_RGB_BYTES);
  if (decoded != static_cast<int>(core::H6072_RGB_BYTES)) {
    this->stats_.api_rejected++;
    ESP_LOGW(TAG, "stream_h6072: pixels_b64 must decode to exactly 396 bytes (got %d); frame ignored", decoded);
    return false;
  }
  f.ww = static_cast<uint16_t>(ww);
  f.cw = static_cast<uint16_t>(cw);
  uint16_t lease_override = lease_ms > 0 ? static_cast<uint16_t>(lease_ms) : 0;
  return this->submit_h6072_stream_(f, lease_override);
}

bool LibreveeLamp::submit_h60b0_stream_v2_(const core::H60B0StreamFrameV2 &f, uint16_t lease_override) {
  if (this->planner_.submit_v2(this->gate_, this->stream_ready_(), f, lease_override) ==
      core::StreamPlanner::Submit::ACCEPTED)
    return true;
  uint32_t now = millis();
  if (now - this->last_stream_warn_ms_ >= 10000) {
    this->last_stream_warn_ms_ = now;
    ESP_LOGW(TAG, "H60B0 stream frame refused: %s",
             this->is_h60b0_v2_stream_() ? "lamp not ready or off" : "controller is not H60B0 Patch 2");
  }
  return false;
}

bool LibreveeLamp::stream_frame_h60b0(const std::string &pixels_b64, int32_t ripple_r, int32_t ripple_g,
                                      int32_t ripple_b, int32_t ripple_ww, int32_t ripple_cw, int32_t bottom_ww,
                                      int32_t bottom_cw, int32_t lease_ms) {
  if (lease_ms == 0) {
    if (!this->is_h60b0_v2_stream_()) {
      this->stats_.api_rejected++;
      return false;
    }
    this->stream_stop();
    return true;
  }
  auto bad = [](int32_t v) { return v < 0 || v > 255; };
  if (bad(ripple_r) || bad(ripple_g) || bad(ripple_b) || bad(ripple_ww) || bad(ripple_cw) || bad(bottom_ww) ||
      bad(bottom_cw) || lease_ms < -1 || lease_ms > 1000) {
    this->stats_.api_rejected++;
    ESP_LOGW(TAG, "stream_h60b0: channels must be 0..255 and lease_ms -1..1000; frame ignored");
    return false;
  }
  core::H60B0StreamFrameV2 f;
  int decoded = core::base64_decode(pixels_b64, f.ring, core::H60B0_RING_BYTES);
  if (decoded != static_cast<int>(core::H60B0_RING_BYTES)) {
    this->stats_.api_rejected++;
    ESP_LOGW(TAG, "stream_h60b0: pixels_b64 must decode to exactly 24 bytes (got %d); frame ignored", decoded);
    return false;
  }
  f.ripple_r = static_cast<uint8_t>(ripple_r);
  f.ripple_g = static_cast<uint8_t>(ripple_g);
  f.ripple_b = static_cast<uint8_t>(ripple_b);
  f.ripple_ww = static_cast<uint8_t>(ripple_ww);
  f.ripple_cw = static_cast<uint8_t>(ripple_cw);
  f.bottom_ww = static_cast<uint8_t>(bottom_ww);
  f.bottom_cw = static_cast<uint8_t>(bottom_cw);
  uint16_t lease_override = lease_ms > 0 ? static_cast<uint16_t>(lease_ms) : 0;
  return this->submit_h60b0_stream_v2_(f, lease_override);
}

bool LibreveeLamp::send_motor(int32_t mode, int32_t freq_hz, int32_t osc_period_s) {
  std::vector<uint8_t> payload;
  if (!this->writes_ready_() || !core::build_motor_payload(this->gate_, mode, freq_hz, osc_period_s, payload)) {
    this->stats_.api_rejected++;
    ESP_LOGW(TAG, "set_motor refused (not ready, controller lacks motor cap, or invalid args)");
    return false;
  }
  return this->queue_(core::TXRX_E_MOTOR, std::move(payload));
}

bool LibreveeLamp::send_power_budget(int32_t percent) {
  std::vector<uint8_t> payload;
  if (!this->writes_ready_() || !core::build_power_budget_payload(this->gate_, percent, payload)) {
    this->stats_.api_rejected++;
    ESP_LOGW(TAG, "set_power_budget refused (not ready, controller lacks power_budget cap, or invalid args)");
    return false;
  }
  return this->queue_(core::TXRX_E_POWER_BUDGET, std::move(payload));
}

void LibreveeLamp::stream_stop() {
  this->planner_.stop();
  this->h6072_planner_.stop();
}

void LibreveeLamp::lan_razer_direct_(const std::vector<uint8_t> &packet) {
  // On a patched controller, LAN razer packets drive the LEDs through E0 instead of the stock
  // stream mode: B0 colours become an E0 frame (132-pixel on H6072, 8-ring + PC6 ripple RGB on
  // H60B0 Patch 2, 8-ring on legacy H60B0), B1 exit ends the lease with lease_ms = 0, and B3 has
  // nothing to ask.
  switch (packet[3]) {
    case core::RAZER_B0: {
      if (this->is_h6072_stream_()) {
        core::H6072StreamFrame f;
        if (core::razer_to_h6072_stream(packet.data(), packet.size(), f))
          this->submit_h6072_stream_(f);
      } else if (this->is_h60b0_v2_stream_()) {
        core::H60B0StreamFrameV2 f;
        if (core::razer_to_h60b0_stream_v2(packet.data(), packet.size(), *this->profile_, f))
          this->submit_h60b0_stream_v2_(f);
      } else {
        core::StreamFrame f;
        if (core::razer_to_stream(packet.data(), packet.size(), *this->profile_, f))
          this->submit_stream_(f);
      }
      break;
    }
    case core::RAZER_B1:
      if (packet[4] == 0)
        this->stream_stop();
      break;
    default:
      break;
  }
}

void LibreveeLamp::set_microphone(bool on) {
  if (on && !this->probe_patched_) {
    ESP_LOGW(TAG, "Microphone reports need probe_patched_controller: true");
    if (this->mic_switch_ != nullptr)
      this->mic_switch_->publish_state(false);
    return;
  }
  this->mic_.set_wanted(on);
  if (!on)
    this->publish_microphone_(0, 0, false);
  if (this->mic_switch_ != nullptr)
    this->mic_switch_->publish_state(on);
}

void LibreveeLamp::on_shutdown() {
  // Hand the lamp back to its own effect now instead of waiting for the lease to lapse.
  this->planner_.stop();
  std::vector<uint8_t> payload;
  if (this->planner_.poll(this->gate_, millis() + core::StreamPlanner::MIN_INTERVAL_MS, payload)) {
    size_t n = core::build_frame(core::TX_E_STREAM, payload.data(), payload.size(), this->tx_buf_, sizeof(this->tx_buf_));
    if (n != 0) {
      this->write_array(this->tx_buf_, n);
      this->flush();
    }
  }
  this->h6072_planner_.stop();
  payload.clear();
  if (this->h6072_planner_.poll(this->gate_, millis() + core::H6072StreamPlanner::MIN_INTERVAL_SLOW_MS, payload)) {
    size_t n = core::build_frame(core::TX_E_STREAM, payload.data(), payload.size(), this->tx_buf_, sizeof(this->tx_buf_));
    if (n != 0) {
      this->write_array(this->tx_buf_, n);
      this->flush();
    }
  }
  if (this->baud_.current_baud() != core::BaudManager::BASE_BAUD) {
    uint8_t base_idx = core::BaudManager::BASE_IDX;
    size_t n = core::build_frame(core::TXRX_E_BAUD, &base_idx, 1, this->tx_buf_, sizeof(this->tx_buf_));
    if (n != 0)
      this->write_array(this->tx_buf_, n);
    this->baud_.force_base(millis());
    this->apply_uart_baud_(core::BaudManager::BASE_BAUD);
  }
}

// --- zones (H60B0) -------------------------------------------------------------------------------------

bool LibreveeLamp::set_zone(uint8_t zone, bool on) {
  uint8_t frame[core::APP_FRAME_LEN];
  if (!this->profile_->zones || !this->writes_ready_() || !this->zones_.valid ||
      !core::build_zone_frame(zone, on, frame)) {
    this->stats_.zone_rejected++;
    ESP_LOGW(TAG, "Zone write refused: lamp state not known yet");
    this->publish_zones_(true);
    return false;
  }
  this->queue_(core::TX_APP_FRAMES, std::vector<uint8_t>(frame, frame + core::APP_FRAME_LEN));
  // Compare with the lamp's two-of-three rule once the lamp reports back. The reported state, not
  // this prediction, is what the switches show.
  this->zone_expect_ = this->zones_;
  core::zones_after_write(this->zone_expect_, zone, on);
  this->zone_expect_valid_ = true;
  this->zone_refresh_ms_ = millis() + 300;
  this->zone_refresh_pending_ = true;
  return true;
}

void LibreveeLamp::run_zone_refresh_(uint32_t now) {
  if (!this->zone_refresh_pending_ || static_cast<int32_t>(now - this->zone_refresh_ms_) < 0)
    return;
  this->zone_refresh_pending_ = false;
  this->mark_request_(now);
  this->queue_(core::TX_STATE_REQUEST, {});
}

void LibreveeLamp::on_zones_(const uint8_t *p, size_t len) {
  core::Zones z;
  if (!core::decode_zones(p, len, z))
    return;
  this->zones_ = z;
  if (this->zone_expect_valid_) {
    this->zone_expect_valid_ = false;
    const core::Zones &e = this->zone_expect_;
    if (e.ripple != z.ripple || e.side != z.side || e.bottom != z.bottom) {
      this->stats_.zone_mismatch++;
      ESP_LOGW(TAG, "Zones after write differ from the two-of-three rule: expected r%d s%d b%d, lamp reports r%d s%d b%d",
               e.ripple, e.side, e.bottom, z.ripple, z.side, z.bottom);
    }
  }
  this->publish_zones_(false);
}

void LibreveeLamp::publish_zones_(bool force) {
  if (!this->zones_.valid)
    return;
  const bool now_state[3] = {this->zones_.ripple, this->zones_.side, this->zones_.bottom};
  for (int i = 0; i < 3; i++) {
    if (this->zone_switch_[i] == nullptr)
      continue;
    if (force || this->zone_published_[i] != static_cast<int8_t>(now_state[i])) {
      this->zone_published_[i] = static_cast<int8_t>(now_state[i]);
      this->zone_switch_[i]->publish_state(now_state[i]);
    }
  }
}

}  // namespace librevee_lamp
}  // namespace esphome
