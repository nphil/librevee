// Keeps a LibreTiny (lwIP 2.1.3) device reachable:
//  * lwIP only checks for an address clash while a lease is offered. This watches ARP for another
//    computer claiming our address for as long as we hold it, declines the lease and gets another.
//  * lwIP's mDNS responder stops answering for good on any response naming us while it probes (a
//    router's mDNS reflector is enough) and LibreTiny does not restart it. Incoming mDNS responses
//    are only used for that check, so they are dropped, and the responder is restarted until it
//    reports that it has announced, after every address or link change.
//  * The SDK waits for a DHCP lease inside the Wi-Fi join, longer than the watchdog allows, so a
//    router that boots slowly meant a reboot loop. The wait is ended after 8 s and ESPHome retries.
#pragma once

#include "esphome/core/component.h"

#ifdef USE_LIBRETINY

#include <atomic>
#include "esphome/components/text_sensor/text_sensor.h"
#include "ip_guard_core.h"

struct netif;

namespace esphome {
namespace librevee_ip_guard {

class IpGuard : public Component {
 public:
  void setup() override;
  void loop() override;
  void dump_config() override;
  // After mdns, so that our probing-result callback replaces LibreTiny's log-only one.
  float get_setup_priority() const override { return setup_priority::LATE; }
  void set_status_sensor(text_sensor::TextSensor *sensor) { this->status_ = sensor; }

  // Called from the Wi-Fi receive thread.
  uint32_t own_ip() const { return this->own_ip_.load(std::memory_order_relaxed); }
  void note_claim(const core::Mac &mac);
  // Called from the lwIP thread.
  void note_announced() { this->announced_.store(true, std::memory_order_release); }

 protected:
  void handle_(core::Action action, const core::Mac &mac);
  void publish_status_();
  static void send_probe_(void *self);
  static void give_up_(void *self);
  static void get_address_(void *self);

  core::ConflictGuard guard_;
  core::AnnounceKeeper announce_;
  core::Mac claim_{};
  core::Mac gateway_{};  // written by the lwIP thread when the router's address is learned
  core::Mac rival_{};
  text_sensor::TextSensor *status_{nullptr};
  uint32_t give_up_ip_{0};
  uint32_t kept_ip_{0};
  std::atomic<uint32_t> own_ip_{0};
  std::atomic<bool> claim_pending_{false};
  std::atomic<bool> announced_{false};
  core::Action last_event_{core::Action::NONE};
  bool status_dirty_{true};
};

}  // namespace librevee_ip_guard
}  // namespace esphome

#endif  // USE_LIBRETINY
