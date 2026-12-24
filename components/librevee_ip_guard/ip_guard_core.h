// Portable part of librevee_ip_guard: frame inspection, ARP probe / DHCPDECLINE builders and the
// decisions for an address another computer also uses. No SDK headers, so it is tested on the
// host (tests/firmware/sim_ip_guard.cpp).
//
// Addresses are IPv4 in network byte order exactly as lwIP keeps them (ip4_addr_t::addr).
#pragma once

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <cstring>

namespace esphome {
namespace librevee_ip_guard {
namespace core {

struct Mac {
  uint8_t b[6]{};
  bool operator==(const Mac &o) const { return std::memcmp(this->b, o.b, 6) == 0; }
  bool operator!=(const Mac &o) const { return !(*this == o); }
  // Unicast and not all zero: only such an address can be a real owner.
  bool is_host() const {
    static constexpr uint8_t ZERO[6]{};
    return (this->b[0] & 0x01) == 0 && std::memcmp(this->b, ZERO, 6) != 0;
  }
};

static constexpr size_t ETH_HEADER_LEN = 14;
static constexpr size_t ARP_FRAME_LEN = ETH_HEADER_LEN + 28;
// Headers inspect_frame() needs: Ethernet + longest IPv4 header + UDP + the DNS flags word.
static constexpr size_t INSPECT_LEN = ETH_HEADER_LEN + 60 + 8 + 4;
static constexpr uint16_t MDNS_PORT = 5353;
static constexpr size_t DHCP_PACKET_LEN = 300;  // BOOTP minimum; some servers drop shorter

inline uint16_t read_be16(const uint8_t *p) { return static_cast<uint16_t>((p[0] << 8) | p[1]); }

enum class Frame : uint8_t {
  OTHER,
  FOREIGN_CLAIM,  // ARP whose sender says it owns our address, from another hardware address
  MDNS_RESPONSE,  // multicast DNS answer addressed to port 5353
};

// `data` is the start of a received Ethernet frame with `len` contiguous bytes.
inline Frame inspect_frame(const uint8_t *data, size_t len, uint32_t own_ip, const Mac &own_mac, Mac *claimant) {
  if (len < ETH_HEADER_LEN)
    return Frame::OTHER;
  const uint16_t type = read_be16(data + 12);
  if (type == 0x0806) {
    if (own_ip == 0 || len < ARP_FRAME_LEN)
      return Frame::OTHER;
    const uint8_t *arp = data + ETH_HEADER_LEN;
    uint32_t sender_ip;
    std::memcpy(&sender_ip, arp + 14, 4);
    if (sender_ip != own_ip)
      return Frame::OTHER;
    Mac sender;
    std::memcpy(sender.b, arp + 8, 6);
    if (sender == own_mac || !sender.is_host())
      return Frame::OTHER;
    *claimant = sender;
    return Frame::FOREIGN_CLAIM;
  }
  if (type != 0x0800 || len < ETH_HEADER_LEN + 20)
    return Frame::OTHER;
  const uint8_t *ip = data + ETH_HEADER_LEN;
  const size_t ihl = static_cast<size_t>(ip[0] & 0x0F) * 4;
  // UDP, first fragment only (later fragments carry no UDP header).
  if (ip[9] != 17 || ihl < 20 || (read_be16(ip + 6) & 0x1FFF) != 0 || len < ETH_HEADER_LEN + ihl + 8 + 3)
    return Frame::OTHER;
  const uint8_t *udp = ip + ihl;
  if (read_be16(udp + 2) != MDNS_PORT || (udp[8 + 2] & 0x80) == 0)
    return Frame::OTHER;
  return Frame::MDNS_RESPONSE;
}

// The address the Realtek SDK gives the interface when its DHCP wait ends without a lease
// (IP_ADDR0..3 in the SDK's main.h): 192.168.1.80, whoever really owns it.
static constexpr uint8_t SDK_FALLBACK_IP[4] = {192, 168, 1, 80};

// An ARP frame (request, gratuitous or reply) whose sender claims the SDK's fallback address.
inline bool is_fallback_arp(const uint8_t *data, size_t len) {
  return len >= ARP_FRAME_LEN && read_be16(data + 12) == 0x0806 &&
         std::memcmp(data + ETH_HEADER_LEN + 14, SDK_FALLBACK_IP, 4) == 0;
}

// The SDK waits for a lease inside the joining task, about 62 s when no DHCP server answers, and
// nothing feeds the 10 s watchdog meanwhile. This says when to end that wait. begin()/end() come
// from the joining task, due() from a timer.
class JoinWatch {
 public:
  static constexpr uint32_t LIMIT_MS = 8000;

  void begin(uint32_t now) {
    this->started_ = now;
    this->stopped_ = false;
    this->active_ = true;
  }
  void end() { this->active_ = false; }
  bool active() const { return this->active_; }
  // True once per join that has waited too long without an address.
  bool due(uint32_t now, bool has_address) {
    if (!this->active_ || this->stopped_ || has_address || now - this->started_ < LIMIT_MS)
      return false;
    this->stopped_ = true;
    return true;
  }
  // The stop could not be handed on: say so again at the next tick.
  void retry() { this->stopped_ = false; }

 protected:
  std::atomic<uint32_t> started_{0};
  std::atomic<bool> active_{false};
  std::atomic<bool> stopped_{false};
};

// RFC 5227 ARP probe: sender address 0.0.0.0, so no neighbour learns anything from it.
inline void build_arp_probe(uint8_t (&frame)[ARP_FRAME_LEN], const Mac &own_mac, uint32_t target_ip) {
  std::memset(frame, 0, ARP_FRAME_LEN);
  std::memset(frame, 0xFF, 6);
  std::memcpy(frame + 6, own_mac.b, 6);
  static constexpr uint8_t ARP_HEAD[] = {0x08, 0x06, 0x00, 0x01, 0x08, 0x00, 0x06, 0x04, 0x00, 0x01};
  std::memcpy(frame + 12, ARP_HEAD, sizeof(ARP_HEAD));
  std::memcpy(frame + 22, own_mac.b, 6);
  std::memcpy(frame + 38, &target_ip, 4);
}

// DHCPDECLINE payload (RFC 2131 4.4.4). The server identifier is mandatory: without it dnsmasq
// (and so most routers) silently ignores the message and offers the same address again.
inline void build_dhcp_decline(uint8_t (&out)[DHCP_PACKET_LEN], const Mac &own_mac, uint32_t address,
                               uint32_t server, uint32_t xid) {
  std::memset(out, 0, DHCP_PACKET_LEN);
  out[0] = 1;  // BOOTREQUEST
  out[1] = 1;  // Ethernet
  out[2] = 6;
  std::memcpy(out + 4, &xid, 4);
  std::memcpy(out + 28, own_mac.b, 6);
  static constexpr uint8_t COOKIE[] = {99, 130, 83, 99};
  std::memcpy(out + 236, COOKIE, 4);
  uint8_t *o = out + 240;
  *o++ = 53, *o++ = 1, *o++ = 4;  // message type: DECLINE
  *o++ = 50, *o++ = 4;            // requested address
  std::memcpy(o, &address, 4), o += 4;
  *o++ = 54, *o++ = 4;  // server identifier
  std::memcpy(o, &server, 4), o += 4;
  *o = 255;
}

enum class Action : uint8_t {
  NONE,
  SEND_PROBE,
  GIVE_UP,      // decline the address, drop it, and ask for another after the back-off
  GET_ADDRESS,  // back-off over: start DHCP again
  WARN_PROXY,   // something answers ARP on behalf of others: keep the address
  WARN_STATIC,  // address is configured by hand: keep it
};

// Decides about an address clash from the foreign ARP sightings. Two sightings from the same
// hardware address at least MIN_GAP_MS apart confirm it.
class ConflictGuard {
 public:
  static constexpr uint32_t FIRST_PROBE_MS = 1000;
  static constexpr uint32_t SECOND_PROBE_MS = 2000;
  static constexpr uint32_t PROBE_PERIOD_MS = 60000;
  static constexpr uint32_t CONFIRM_DELAY_MS = 2000;
  static constexpr uint32_t MIN_GAP_MS = 1000;
  static constexpr uint32_t SIGHTING_WINDOW_MS = 90000;
  static constexpr uint32_t FIRST_BACKOFF_MS = 2000;
  static constexpr uint32_t BACKOFF_STEP_MS = 30000;
  static constexpr uint32_t MAX_BACKOFF_MS = 600000;
  static constexpr uint32_t QUIET_RESET_MS = 3600000;
  static constexpr uint32_t STATIC_WARN_PERIOD_MS = 600000;
  // One station may really hold several addresses (a server whose containers share its hardware
  // address), so only the one claiming yet another after this many is answering for others.
  static constexpr uint8_t PROXY_AFTER = 3;

  // Call with the interface's current address (0 while it has none or the link is down).
  void set_address(uint32_t ip, bool from_dhcp, uint32_t now) {
    this->dhcp_ = from_dhcp;
    // The lwIP thread drops a given-up address a moment after GIVE_UP: until then it is not news.
    if (this->dropping_ && ip == this->last_ip_)
      return;
    this->dropping_ = false;
    if (ip == this->ip_)
      return;
    this->ip_ = ip;
    this->sighting_active_ = false;
    this->probes_sent_ = 0;
    if (ip != 0) {
      this->waiting_ = false;
      this->next_probe_ = now + FIRST_PROBE_MS;
    }
  }

  // A foreign ARP claim of our address; `gateway` is the router's hardware address if known.
  Action claimed(const Mac &mac, const Mac *gateway, uint32_t now) {
    if (this->ip_ == 0 || !mac.is_host() || (this->has_proxy_ && mac == this->proxy_))
      return Action::NONE;
    // The router answering for our address, or a station that claims whatever we are given, is
    // proxy ARP: giving addresses up to it would never end.
    if (this->give_ups_ != 0 && now - this->gave_up_at_ > QUIET_RESET_MS) {
      this->give_ups_ = 0;
      this->lost_count_ = 0;
    }
    const bool claims_another = mac == this->last_mac_ && this->lost_count_ >= PROXY_AFTER && !this->lost_(this->ip_);
    if ((gateway != nullptr && mac == *gateway) || claims_another) {
      this->proxy_ = mac;
      this->has_proxy_ = true;
      this->sighting_active_ = false;
      return Action::WARN_PROXY;
    }
    if (!this->sighting_active_ || mac != this->sighting_ || now - this->sighted_at_ > SIGHTING_WINDOW_MS) {
      this->sighting_active_ = true;
      this->sighting_ = mac;
      this->sighted_at_ = now;
      this->next_probe_ = now + CONFIRM_DELAY_MS;
      return Action::NONE;
    }
    if (now - this->sighted_at_ < MIN_GAP_MS)
      return Action::NONE;
    this->sighting_active_ = false;
    if (!this->dhcp_) {
      if (this->static_warned_ && now - this->static_warned_at_ < STATIC_WARN_PERIOD_MS)
        return Action::NONE;
      this->static_warned_ = true;
      this->static_warned_at_ = now;
      return Action::WARN_STATIC;
    }
    uint32_t backoff = FIRST_BACKOFF_MS;
    if (this->give_ups_ != 0) {
      backoff = BACKOFF_STEP_MS;
      for (uint8_t i = 1; i < this->give_ups_ && backoff < MAX_BACKOFF_MS; i++)
        backoff *= 2;
      if (backoff > MAX_BACKOFF_MS)
        backoff = MAX_BACKOFF_MS;
    }
    if (this->give_ups_ < 255)
      this->give_ups_++;
    if (mac != this->last_mac_)
      this->lost_count_ = 0;
    if (this->lost_count_ < PROXY_AFTER && !this->lost_(this->ip_))
      this->lost_ip_[this->lost_count_++] = this->ip_;
    this->last_mac_ = mac;
    this->last_ip_ = this->ip_;
    this->gave_up_at_ = now;
    this->ip_ = 0;
    this->dropping_ = true;
    this->waiting_ = true;
    this->get_address_at_ = now + backoff;
    return Action::GIVE_UP;
  }

  Action tick(uint32_t now, bool link_up) {
    if (this->waiting_ && link_up && reached_(now, this->get_address_at_)) {
      this->waiting_ = false;
      return Action::GET_ADDRESS;
    }
    if (this->ip_ == 0 || !reached_(now, this->next_probe_))
      return Action::NONE;
    this->next_probe_ = now + (this->probes_sent_ == 0 ? SECOND_PROBE_MS : PROBE_PERIOD_MS);
    this->probes_sent_ = 1;
    return Action::SEND_PROBE;
  }

  uint32_t address() const { return this->ip_; }
  uint8_t give_ups() const { return this->give_ups_; }
  uint32_t last_address() const { return this->last_ip_; }
  const Mac &last_claimant() const { return this->last_mac_; }

 protected:
  static bool reached_(uint32_t now, uint32_t deadline) { return static_cast<int32_t>(now - deadline) >= 0; }
  // Whether this address is among those given up to last_mac_.
  bool lost_(uint32_t ip) const {
    for (uint8_t i = 0; i < this->lost_count_; i++) {
      if (this->lost_ip_[i] == ip)
        return true;
    }
    return false;
  }

  Mac sighting_{};
  Mac proxy_{};
  Mac last_mac_{};
  uint32_t ip_{0};
  uint32_t last_ip_{0};
  uint32_t next_probe_{0};
  uint32_t sighted_at_{0};
  uint32_t gave_up_at_{0};
  uint32_t get_address_at_{0};
  uint32_t static_warned_at_{0};
  uint32_t lost_ip_[PROXY_AFTER]{};
  uint8_t lost_count_{0};
  uint8_t give_ups_{0};
  uint8_t probes_sent_{0};
  bool dhcp_{false};
  bool sighting_active_{false};
  bool has_proxy_{false};
  bool dropping_{false};
  bool waiting_{false};
  bool static_warned_{false};
};

// Makes sure the mDNS responder finishes (re)announcing after every address or link change:
// asks for a restart if it has not reported success in time, then less and less often.
class AnnounceKeeper {
 public:
  static constexpr uint32_t SETTLE_MS = 1000;
  static constexpr uint32_t RETRY_MS = 10000;
  static constexpr uint32_t MAX_RETRY_MS = 300000;

  void set_address(uint32_t ip, uint32_t now) {
    if (ip == this->ip_)
      return;
    this->ip_ = ip;
    this->pending_ = ip != 0;
    this->retry_ = RETRY_MS;
    this->deadline_ = now + SETTLE_MS;
  }
  void announced() { this->pending_ = false; }
  // True when the responder should be restarted now.
  bool tick(uint32_t now) {
    if (!this->pending_ || static_cast<int32_t>(now - this->deadline_) < 0)
      return false;
    this->deadline_ = now + this->retry_;
    this->retry_ = this->retry_ >= MAX_RETRY_MS / 2 ? MAX_RETRY_MS : this->retry_ * 2;
    return true;
  }
  bool pending() const { return this->pending_; }

 protected:
  uint32_t ip_{0};
  uint32_t deadline_{0};
  uint32_t retry_{RETRY_MS};
  bool pending_{false};
};

}  // namespace core
}  // namespace librevee_ip_guard
}  // namespace esphome
