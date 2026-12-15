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

// --- setup / loop ---------------------------------------------------------------------------

void LibreveeLamp::setup() {
  this->boot_ms_ = millis();
  this->last_tx_ms_ = this->boot_ms_;
  if (this->link_ok_bs_ != nullptr)
    this->link_ok_bs_->publish_state(false);
  if (this->flash_ts_ != nullptr && this->flash_.configured())
    this->flash_ts_->publish_state("idle");
}

void LibreveeLamp::dump_config() {
  ESP_LOGCONFIG(TAG,
                "Librevee H6072 lamp:\n"
                "  Boot handshake: %s\n"
                "  Answer controller requests: %s\n"
                "  Expected SKU: %s\n"
                "  Wi-Fi version reported: hw %s sw %s\n"
                "  State poll: %" PRIu32 " ms (0 = off)\n"
                "  LAN API (stage 2): %s\n"
                "  Flash backup: %s\n"
                "  Payload logging: %s",
                YESNO(this->boot_handshake_), YESNO(this->answer_requests_), this->expected_sku_.c_str(),
                this->wifi_hard_.c_str(), this->wifi_soft_.c_str(), this->state_poll_ms_,
                this->lan_api_ ? "ENABLED" : "off", this->flash_.configured() ? "configured" : "off",
                this->log_payloads_ ? "ON (private)" : "off");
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
  if (this->lan_api_)
    this->lan_loop_(now);
  this->process_tx_(now);
  this->flash_.loop(now);
  std::string status;
  if (this->flash_.take_status(status) && this->flash_ts_ != nullptr)
    this->flash_ts_->publish_state(status);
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

// --- UART receive -------------------------------------------------------------------------

void LibreveeLamp::read_uart_(uint32_t now) {
  size_t budget = UART_BYTES_PER_LOOP;
  uint8_t byte;
  while (budget-- != 0 && this->available() > 0 && this->read_byte(&byte)) {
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
      // Opaque blob the stock chip hands back as `status.pt`. Cached only.
      if (len <= 128)
        this->pt_blob_.assign(p, p + len);
      else
        this->stats_.rx_malformed++;
      break;
    case RX_APP_REPLY:
    case RX_APP_REPLY_UPLOAD:
      // Replies to app frames. The LAN API has no reply channel for them; ignored on purpose.
      this->stats_.rx_ignored++;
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
      ESP_LOGE(TAG, "Controller identity changed; LAN writes stay blocked until reboot");
    }
    return;
  }
  this->identity_ = id;
  if (this->expected_sku_ != id.sku)
    ESP_LOGE(TAG, "Controller reports SKU %s, expected %s: LAN API disabled", id.sku, this->expected_sku_.c_str());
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
  if (this->light_.valid) {
    this->state_ms_ = now;
    this->publish_light_();
  }
}

void LibreveeLamp::on_service_config_(const uint8_t *p, size_t len) {
  core::ServiceConfig cfg;
  if (!core::decode_service_config(p, len, cfg)) {
    this->stats_.rx_malformed++;
    ESP_LOGW(TAG, "Unsupported service request (%u B); not acknowledged", static_cast<unsigned>(len));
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
  // Boot order seen in the stock Wi-Fi firmware (docs/devices/h6072-wifi.md 1.4): versions after
  // 1 s, identity request after 2 s, then a state read once the identity is known. Reads only.
  if (!this->boot_handshake_)
    return;
  uint32_t elapsed = now - this->boot_ms_;
  if (!this->versions_sent_ && elapsed >= 1000) {
    this->versions_sent_ = true;
    this->send_versions_();
  }
  if (!this->identity_.valid) {
    uint32_t interval = this->id_attempts_ < 15 ? 2000 : 30000;
    if (elapsed >= 2000 && (this->id_attempts_ == 0 || now - this->last_id_request_ms_ >= interval)) {
      this->id_attempts_++;
      this->last_id_request_ms_ = now;
      this->mark_request_(now);
      this->queue_(core::TX_IDENTITY_REQUEST, {});
    }
    return;
  }
  bool poll_due = this->state_poll_ms_ != 0 && this->light_.valid && now - this->state_ms_ >= this->state_poll_ms_ &&
                  now - this->last_state_request_ms_ >= this->state_poll_ms_;
  uint32_t interval = this->state_attempts_ < 3 ? 500 : this->state_attempts_ < 8 ? 10000 : 60000;
  bool initial_due = !this->light_.valid && (this->state_attempts_ == 0 || now - this->last_state_request_ms_ >= interval);
  if (initial_due || poll_due) {
    if (!this->light_.valid)
      this->state_attempts_++;
    this->last_state_request_ms_ = now;
    this->mark_request_(now);
    this->queue_(core::TX_STATE_REQUEST, {});
  }
}

void LibreveeLamp::update_link_(uint32_t now) {
  bool ok = this->have_frame_ && !(this->request_pending_ && now - this->request_ms_ > this->link_timeout_ms_);
  if (ok == this->link_ok_)
    return;
  this->link_ok_ = ok;
  ESP_LOGI(TAG, "Controller link %s", ok ? "ok" : "lost");
  if (this->link_ok_bs_ != nullptr)
    this->link_ok_bs_->publish_state(ok);
}

void LibreveeLamp::watch_network_(uint32_t now) {
  bool up = network::is_connected();
  if (this->network_seen_ && up == this->network_up_)
    return;
  bool first = !this->network_seen_;
  this->network_seen_ = true;
  this->network_up_ = up;
  if (!up)
    this->multicast_joined_ = false;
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

void LibreveeLamp::queue_(uint8_t cmd, std::vector<uint8_t> payload, bool latest_wins) {
  if (latest_wins && !this->tx_.empty()) {
    // Razer data frames: only the newest unsent B0 packet matters.
    core::Outgoing &last = this->tx_.back();
    if (last.cmd == cmd && last.payload.size() > 3 && payload.size() > 3 && last.payload[3] == payload[3]) {
      this->tx_bytes_ = this->tx_bytes_ - last.payload.size() + payload.size();
      last.payload = std::move(payload);
      return;
    }
  }
  if (this->tx_.size() >= TX_QUEUE_MAX_ITEMS || this->tx_bytes_ + payload.size() > TX_QUEUE_MAX_BYTES) {
    this->stats_.tx_dropped++;
    ESP_LOGW(TAG, "Controller TX queue full; dropped 0x%02X", cmd);
    return;
  }
  core::Outgoing o;
  o.cmd = cmd;
  this->tx_bytes_ += payload.size();
  o.payload = std::move(payload);
  this->tx_.push_back(std::move(o));
}

void LibreveeLamp::process_tx_(uint32_t now) {
  if (this->tx_.empty() || now - this->last_tx_ms_ < TX_SPACING_MS)
    return;
  core::Outgoing &o = this->tx_.front();
  size_t n = core::build_frame(o.cmd, o.payload.data(), o.payload.size(), this->tx_buf_, sizeof(this->tx_buf_));
  if (n != 0) {
    this->write_array(this->tx_buf_, n);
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
  return this->identity_.valid && !this->identity_conflict_ && this->expected_sku_ == this->identity_.sku;
}

bool LibreveeLamp::status_ready_() const { return this->identity_ok_() && this->light_.valid && this->link_ok_; }

bool LibreveeLamp::writes_ready_() const { return this->status_ready_(); }

bool LibreveeLamp::lan_open_sockets_() {
  auto make = [](uint16_t port) -> std::unique_ptr<socket::Socket> {
    auto s = socket::socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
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
      if (!this->writes_ready_()) {
        this->stats_.lan_not_ready++;
        return;
      }
      std::vector<Outgoing> frames;
      if (translate_write(req, frames) != Reject::NONE) {
        this->stats_.lan_rejected++;
        return;
      }
      this->stats_.lan_writes++;
      bool razer = req.cmd == LanCmd::RAZER;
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
  if (this->light_ts_ == nullptr)
    return;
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

void LibreveeLamp::publish_stats_(uint32_t now) {
  if (this->stats_ts_ == nullptr || now - this->last_stats_ms_ < 10000)
    return;
  this->last_stats_ms_ = now;
  char text[200];
  snprintf(text, sizeof(text),
           "rx %" PRIu32 " badsum %" PRIu32 " badlen %" PRIu32 " tmo %" PRIu32 " junk %" PRIu32 " unk %" PRIu32
           " (0x%02X) ign %" PRIu32 " bad %" PRIu32 " | tx %" PRIu32 " drop %" PRIu32 " | lan %" PRIu32 " bad %" PRIu32
           " wr %" PRIu32 " rej %" PRIu32 " nr %" PRIu32 " | wake %" PRIu32,
           this->parser_.frames_ok, this->parser_.bad_checksum, this->parser_.bad_length, this->parser_.timeouts,
           this->parser_.garbage_bytes, this->stats_.rx_unknown, this->stats_.last_unknown_cmd, this->stats_.rx_ignored,
           this->stats_.rx_malformed, this->stats_.tx_frames, this->stats_.tx_dropped, this->stats_.lan_rx,
           this->stats_.lan_bad, this->stats_.lan_writes, this->stats_.lan_rejected, this->stats_.lan_not_ready,
           this->stats_.wake_requests);
  if (this->last_stats_ != text) {
    this->last_stats_ = text;
    this->stats_ts_->publish_state(text);
  }
}

}  // namespace librevee_lamp
}  // namespace esphome
