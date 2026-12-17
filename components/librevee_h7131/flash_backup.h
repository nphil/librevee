#pragma once

#include "esphome/core/defines.h"

#if defined(USE_LIBRETINY) && defined(USE_LIBREVEE_H7131_FLASH_BACKUP)

#include <cstdint>
#include <memory>
#include <string>

#include "esphome/components/sha256/sha256.h"
#include "esphome/components/socket/socket.h"

namespace esphome {
namespace librevee_h7131 {

/// One-shot flash backup over HTTP. A button opens a time-limited listener; `GET /flash.bin` with the
/// token streams the whole chip flash (read through LibreTiny's lt_flash_read), and the CRC32 and
/// SHA-256 of a complete transfer are published so two downloads can be compared. Read only: nothing
/// in this class can write or erase flash.
class FlashBackupServer {
 public:
  void configure(const std::string &token, uint16_t port, uint32_t window_ms) {
    this->token_ = token;
    this->port_ = port;
    this->window_ms_ = window_ms;
  }
  bool configured() const { return !this->token_.empty(); }

  /// Opens (or re-opens) the listener for the configured window.
  void open_window(uint32_t now);
  void loop(uint32_t now);

  /// Copies a new status line out when it changed since the last call.
  bool take_status(std::string &out);

 protected:
  enum class Phase : uint8_t { NONE, READ_REQUEST, SEND_RESPONSE, STREAM };

  void set_status_(const std::string &text);
  void close_window_(const char *why);
  void close_client_();
  void accept_(uint32_t now);
  void read_request_(uint32_t now);
  void send_response_(uint32_t now);
  void stream_(uint32_t now);
  void respond_(const char *code_line, const std::string &body);
  void fail_stream_(const char *why);
  bool authorized_(const std::string &query, const std::string &auth_header) const;

  std::string token_;
  uint16_t port_{8099};
  uint32_t window_ms_{600000};

  std::unique_ptr<socket::ListenSocket> listen_;
  std::unique_ptr<socket::Socket> client_;
  uint32_t window_end_ms_{0};
  uint8_t auth_failures_{0};

  Phase phase_{Phase::NONE};
  uint32_t phase_ms_{0};
  uint32_t progress_ms_{0};

  char req_[1024]{};
  size_t req_len_{0};
  std::string out_;
  size_t out_pos_{0};
  bool close_after_response_{true};

  // Streaming state
  uint32_t flash_size_{0};
  uint32_t offset_{0};
  bool hashing_{false};
  uint32_t crc_{0xFFFFFFFFu};
  std::unique_ptr<sha256::SHA256> sha_;
  std::unique_ptr<uint8_t[]> chunk_;
  size_t chunk_len_{0};
  size_t chunk_pos_{0};
  uint8_t last_percent_{0};

  std::string status_;
  bool status_dirty_{false};
};

}  // namespace librevee_h7131
}  // namespace esphome

#endif  // USE_LIBRETINY && USE_LIBREVEE_H7131_FLASH_BACKUP
