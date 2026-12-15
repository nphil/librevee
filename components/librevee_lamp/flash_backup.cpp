#include "flash_backup.h"

#ifdef USE_LIBRETINY

#include <libretiny.h>

#include <cerrno>
#include <cinttypes>
#include <cstdio>
#include <cstdlib>
#include <cstring>

#include "esphome/core/log.h"

namespace esphome {
namespace librevee_lamp {

static const char *const TAG = "librevee_lamp.flash";

static constexpr size_t CHUNK = 1024;
static constexpr uint32_t REQUEST_TIMEOUT_MS = 5000;
static constexpr uint32_t STALL_TIMEOUT_MS = 15000;
static constexpr uint8_t MAX_AUTH_FAILURES = 5;

static uint32_t crc32_update(uint32_t crc, const uint8_t *data, size_t len) {
  // Nibble table: 16 entries instead of 256, fast enough for 2 MB spread over a transfer.
  static const uint32_t TABLE[16] = {0x00000000, 0x1DB71064, 0x3B6E20C8, 0x26D930AC, 0x76DC4190, 0x6B6B51F4,
                                     0x4DB26158, 0x5005713C, 0xEDB88320, 0xF00F9344, 0xD6D6A3E8, 0xCB61B38C,
                                     0x9B64C2B0, 0x86D3D2D4, 0xA00AE278, 0xBDBDF21C};
  for (size_t i = 0; i < len; i++) {
    crc ^= data[i];
    crc = (crc >> 4) ^ TABLE[crc & 0x0F];
    crc = (crc >> 4) ^ TABLE[crc & 0x0F];
  }
  return crc;
}

static bool equal_constant_time(const std::string &a, const std::string &b) {
  if (a.size() != b.size())
    return false;
  uint8_t diff = 0;
  for (size_t i = 0; i < a.size(); i++)
    diff |= static_cast<uint8_t>(a[i] ^ b[i]);
  return diff == 0;
}

void FlashBackupServer::set_status_(const std::string &text) {
  if (text == this->status_)
    return;
  this->status_ = text;
  this->status_dirty_ = true;
}

bool FlashBackupServer::take_status(std::string &out) {
  if (!this->status_dirty_)
    return false;
  this->status_dirty_ = false;
  out = this->status_;
  return true;
}

void FlashBackupServer::open_window(uint32_t now) {
  if (!this->configured())
    return;
  this->close_client_();
  this->listen_.reset();
  this->auth_failures_ = 0;

  auto sock = socket::socket(AF_INET, SOCK_STREAM, IPPROTO_IP);
  if (sock == nullptr) {
    ESP_LOGE(TAG, "Cannot create the backup socket");
    this->set_status_("failed: no socket");
    return;
  }
  int enable = 1;
  sock->setsockopt(SOL_SOCKET, SO_REUSEADDR, &enable, sizeof(enable));
  struct sockaddr_storage addr;
  socklen_t len = socket::set_sockaddr_any(reinterpret_cast<struct sockaddr *>(&addr), sizeof(addr), this->port_);
  if (len == 0 || sock->setblocking(false) != 0 || sock->bind(reinterpret_cast<struct sockaddr *>(&addr), len) != 0 ||
      sock->listen(1) != 0) {
    ESP_LOGE(TAG, "Cannot listen on port %u (errno %d)", this->port_, errno);
    this->set_status_("failed: cannot listen");
    return;
  }
  this->listen_ = std::move(sock);
  this->window_end_ms_ = now + this->window_ms_;
  ESP_LOGW(TAG, "Flash backup open on port %u for %" PRIu32 " s: GET /flash.bin?token=...", this->port_,
           this->window_ms_ / 1000);
  this->set_status_("open for " + std::to_string(this->window_ms_ / 60000) + " min on port " +
                    std::to_string(this->port_));
}

void FlashBackupServer::close_window_(const char *why) {
  this->close_client_();
  if (this->listen_ != nullptr) {
    this->listen_.reset();
    ESP_LOGI(TAG, "Flash backup closed (%s)", why);
  }
}

void FlashBackupServer::close_client_() {
  this->client_.reset();
  this->phase_ = Phase::NONE;
  this->sha_.reset();
  this->chunk_.reset();
  this->out_.clear();
  this->out_pos_ = 0;
  this->req_len_ = 0;
}

void FlashBackupServer::loop(uint32_t now) {
  if (this->listen_ == nullptr)
    return;
  if (this->phase_ == Phase::NONE && static_cast<int32_t>(now - this->window_end_ms_) >= 0) {
    this->close_window_("window ended");
    if (this->status_.compare(0, 4, "done") != 0)
      this->set_status_("closed");
    return;
  }
  switch (this->phase_) {
    case Phase::NONE:
      this->accept_(now);
      break;
    case Phase::READ_REQUEST:
      this->read_request_(now);
      break;
    case Phase::SEND_RESPONSE:
      this->send_response_(now);
      break;
    case Phase::STREAM:
      this->stream_(now);
      break;
  }
}

void FlashBackupServer::accept_(uint32_t now) {
  struct sockaddr_storage peer;
  socklen_t peer_len = sizeof(peer);
  auto client = this->listen_->accept(reinterpret_cast<struct sockaddr *>(&peer), &peer_len);
  if (client == nullptr)
    return;
  if (client->setblocking(false) != 0)
    return;
  this->client_ = std::move(client);
  this->req_len_ = 0;
  this->phase_ = Phase::READ_REQUEST;
  this->phase_ms_ = now;
}

bool FlashBackupServer::authorized_(const std::string &query, const std::string &auth_header) const {
  std::string given;
  size_t pos = query.find("token=");
  while (pos != std::string::npos && pos != 0 && query[pos - 1] != '&')
    pos = query.find("token=", pos + 1);
  if (pos != std::string::npos) {
    size_t end = query.find('&', pos);
    given = query.substr(pos + 6, end == std::string::npos ? std::string::npos : end - pos - 6);
  } else if (auth_header.compare(0, 7, "Bearer ") == 0) {
    given = auth_header.substr(7);
  }
  return equal_constant_time(given, this->token_);
}

void FlashBackupServer::respond_(const char *code_line, const std::string &body) {
  this->out_ = std::string("HTTP/1.1 ") + code_line + "\r\nContent-Type: text/plain\r\nContent-Length: " +
               std::to_string(body.size()) + "\r\nConnection: close\r\n\r\n" + body;
  this->out_pos_ = 0;
  this->close_after_response_ = true;
  this->phase_ = Phase::SEND_RESPONSE;
}

void FlashBackupServer::read_request_(uint32_t now) {
  if (now - this->phase_ms_ > REQUEST_TIMEOUT_MS) {
    this->close_client_();
    return;
  }
  ssize_t n = this->client_->read(this->req_ + this->req_len_, sizeof(this->req_) - 1 - this->req_len_);
  if (n == 0) {
    this->close_client_();
    return;
  }
  if (n < 0) {
    if (errno != EWOULDBLOCK && errno != EAGAIN)
      this->close_client_();
    return;
  }
  this->req_len_ += static_cast<size_t>(n);
  this->req_[this->req_len_] = 0;
  if (strstr(this->req_, "\r\n\r\n") == nullptr) {
    if (this->req_len_ >= sizeof(this->req_) - 1)
      this->respond_("431 Request Header Fields Too Large", "too large\n");
    return;
  }

  // Request line: GET /flash.bin?token=... HTTP/1.x
  std::string text(this->req_);
  size_t line_end = text.find("\r\n");
  std::string line = text.substr(0, line_end);
  std::string auth_header;
  uint32_t start = 0;
  bool has_range = false;
  bool range_ok = true;
  size_t p = line_end + 2;
  while (p < text.size()) {
    size_t e = text.find("\r\n", p);
    if (e == std::string::npos || e == p)
      break;
    std::string h = text.substr(p, e - p);
    p = e + 2;
    size_t colon = h.find(':');
    if (colon == std::string::npos)
      continue;
    std::string name = h.substr(0, colon);
    for (auto &c : name)
      c = static_cast<char>(tolower(static_cast<unsigned char>(c)));
    size_t vs = colon + 1;
    while (vs < h.size() && h[vs] == ' ')
      vs++;
    std::string value = h.substr(vs);
    if (name == "authorization") {
      auth_header = value;
    } else if (name == "range") {
      has_range = true;
      // Only "bytes=N-" (resume) is supported.
      unsigned long long from = 0;
      char dash = 0;
      if (sscanf(value.c_str(), "bytes=%llu%c", &from, &dash) != 2 || dash != '-' ||
          value.back() != '-' || from >= 0xFFFFFFFFull) {
        range_ok = false;
      } else {
        start = static_cast<uint32_t>(from);
      }
    }
  }

  if (line.compare(0, 4, "GET ") != 0) {
    this->respond_("405 Method Not Allowed", "GET only\n");
    return;
  }
  size_t sp = line.find(' ', 4);
  std::string target = line.substr(4, sp == std::string::npos ? std::string::npos : sp - 4);
  size_t q = target.find('?');
  std::string path = target.substr(0, q);
  std::string query = q == std::string::npos ? "" : target.substr(q + 1);

  if (!this->authorized_(query, auth_header)) {
    ESP_LOGW(TAG, "Backup request refused (bad token)");
    if (++this->auth_failures_ >= MAX_AUTH_FAILURES) {
      this->close_window_("too many bad tokens");
      this->set_status_("closed: too many bad tokens");
      return;
    }
    this->respond_("403 Forbidden", "forbidden\n");
    return;
  }
  if (path != "/flash.bin") {
    this->respond_("404 Not Found", "GET /flash.bin\n");
    return;
  }

  uint32_t size = lt_flash_get_size();
#ifdef FLASH_ROOT_LENGTH
  // The root partition is what lt_flash_read can address; it spans the chip when the build
  // declares the trailing sector (see esphome/librevee-h6072.yaml).
  if (size == 0 || size > static_cast<uint32_t>(FLASH_ROOT_LENGTH))
    size = static_cast<uint32_t>(FLASH_ROOT_LENGTH);
#endif
  if (size == 0) {
    this->respond_("500 Internal Server Error", "unknown flash size\n");
    return;
  }
  if (!range_ok || start >= size) {
    this->respond_("416 Range Not Satisfiable", "bad range\n");
    return;
  }

  this->chunk_.reset(new (std::nothrow) uint8_t[CHUNK]);
  this->sha_.reset(new (std::nothrow) sha256::SHA256());
  if (this->chunk_ == nullptr || this->sha_ == nullptr) {
    this->respond_("503 Service Unavailable", "out of memory\n");
    return;
  }
  this->flash_size_ = size;
  this->offset_ = start;
  this->hashing_ = start == 0;
  this->crc_ = 0xFFFFFFFFu;
  this->sha_->init();
  this->chunk_len_ = 0;
  this->chunk_pos_ = 0;
  this->last_percent_ = 0;

  uint32_t body = size - start;
  char hdr[256];
  int n_hdr;
  if (has_range) {
    n_hdr = snprintf(hdr, sizeof(hdr),
                     "HTTP/1.1 206 Partial Content\r\nContent-Type: application/octet-stream\r\n"
                     "Content-Length: %" PRIu32 "\r\nContent-Range: bytes %" PRIu32 "-%" PRIu32 "/%" PRIu32
                     "\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",
                     body, start, size - 1, size);
  } else {
    n_hdr = snprintf(hdr, sizeof(hdr),
                     "HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Length: %" PRIu32
                     "\r\nContent-Disposition: attachment; filename=\"h6072-flash.bin\"\r\nAccept-Ranges: bytes\r\n"
                     "Cache-Control: no-store\r\nConnection: close\r\n\r\n",
                     body);
  }
  this->out_.assign(hdr, static_cast<size_t>(n_hdr));
  this->out_pos_ = 0;
  this->close_after_response_ = false;
  this->phase_ = Phase::SEND_RESPONSE;
  this->progress_ms_ = now;
  ESP_LOGI(TAG, "Streaming %" PRIu32 " flash bytes from offset %" PRIu32, body, start);
  this->set_status_("sending 0%");
}

void FlashBackupServer::send_response_(uint32_t now) {
  if (now - this->phase_ms_ > STALL_TIMEOUT_MS + REQUEST_TIMEOUT_MS && this->close_after_response_) {
    this->close_client_();
    return;
  }
  while (this->out_pos_ < this->out_.size()) {
    ssize_t n = this->client_->write(this->out_.data() + this->out_pos_, this->out_.size() - this->out_pos_);
    if (n < 0) {
      if (errno == EWOULDBLOCK || errno == EAGAIN)
        return;
      this->close_client_();
      return;
    }
    this->out_pos_ += static_cast<size_t>(n);
  }
  this->out_.clear();
  this->out_pos_ = 0;
  if (this->close_after_response_) {
    this->close_client_();
    return;
  }
  this->phase_ = Phase::STREAM;
  this->progress_ms_ = now;
}

void FlashBackupServer::fail_stream_(const char *why) {
  ESP_LOGE(TAG, "Backup transfer failed: %s", why);
  this->set_status_(std::string("failed: ") + why);
  this->close_client_();
}

void FlashBackupServer::stream_(uint32_t now) {
  if (now - this->progress_ms_ > STALL_TIMEOUT_MS) {
    this->fail_stream_("client stalled");
    return;
  }
  // A few chunks per pass keeps the main loop (UART, Wi-Fi) responsive.
  for (int pass = 0; pass < 6; pass++) {
    if (this->chunk_pos_ >= this->chunk_len_) {
      if (this->offset_ >= this->flash_size_) {
        char sha_hex[65] = {};
        uint32_t crc = this->crc_ ^ 0xFFFFFFFFu;
        bool full = this->hashing_;
        if (full) {
          this->sha_->calculate();
          this->sha_->get_hex(sha_hex);
        }
        char msg[128];
        if (full)
          snprintf(msg, sizeof(msg), "done crc32=%08" PRIX32 " sha256=%s", crc, sha_hex);
        else
          snprintf(msg, sizeof(msg), "done (resumed transfer, no checksum)");
        ESP_LOGW(TAG, "Backup transfer complete: %s", msg);
        this->set_status_(msg);
        this->close_client_();
        return;
      }
      size_t want = this->flash_size_ - this->offset_;
      if (want > CHUNK)
        want = CHUNK;
      uint32_t got = lt_flash_read(this->offset_, this->chunk_.get(), want);
      if (got != want) {
        this->fail_stream_("flash read error");
        return;
      }
      if (this->hashing_) {
        this->crc_ = crc32_update(this->crc_, this->chunk_.get(), want);
        this->sha_->add(this->chunk_.get(), want);
      }
      this->chunk_len_ = want;
      this->chunk_pos_ = 0;
      this->offset_ += static_cast<uint32_t>(want);
    }
    ssize_t n = this->client_->write(this->chunk_.get() + this->chunk_pos_, this->chunk_len_ - this->chunk_pos_);
    if (n < 0) {
      if (errno == EWOULDBLOCK || errno == EAGAIN)
        return;
      this->fail_stream_("connection lost");
      return;
    }
    this->chunk_pos_ += static_cast<size_t>(n);
    if (n > 0)
      this->progress_ms_ = now;
    uint8_t percent = static_cast<uint8_t>((static_cast<uint64_t>(this->offset_) * 100) / this->flash_size_);
    if (percent >= this->last_percent_ + 10) {
      this->last_percent_ = static_cast<uint8_t>(percent - percent % 10);
      this->set_status_("sending " + std::to_string(this->last_percent_) + "%");
    }
  }
}

}  // namespace librevee_lamp
}  // namespace esphome

#endif  // USE_LIBRETINY
