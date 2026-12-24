#include "ip_guard.h"

#ifdef USE_LIBRETINY

#include <cstdio>
#include <cstring>

#include <FreeRTOS.h>
#include <timers.h>

#include <lwip/dhcp.h>
#include <lwip/etharp.h>
#include <lwip/netif.h>
#include <lwip/pbuf.h>
#include <lwip/prot/dhcp.h>
#include <lwip/tcpip.h>
#include <lwip/udp.h>
#ifdef USE_MDNS
#include <lwip/apps/mdns.h>
#endif

#include "esphome/core/hal.h"
#include "esphome/core/log.h"

// The SDK's interfaces (lwip_netconf.c); the station is the first one.
extern "C" struct netif xnetif[];

namespace {

namespace guard_core = esphome::librevee_ip_guard::core;

// DHCP_State_TypeDef values of lwip_netconf.h.
constexpr uint8_t SDK_DHCP_START = 0;
constexpr uint8_t SDK_DHCP_ADDRESS_ASSIGNED = 2;
constexpr uint32_t JOIN_TICK_MS = 250;

guard_core::JoinWatch s_join;
TimerHandle_t s_join_timer = nullptr;
netif_linkoutput_fn s_linkoutput = nullptr;

// Runs in the lwIP thread. The SDK's wait sees DHCP switched off and returns within 10 ms.
void stop_join_dhcp(void *) {
  if (s_join.active() && netif_ip4_addr(&xnetif[0])->addr == 0)
    dhcp_stop(&xnetif[0]);
}

void join_tick(TimerHandle_t) {
  if (s_join.due(esphome::millis(), netif_ip4_addr(&xnetif[0])->addr != 0) &&
      tcpip_try_callback(stop_join_dhcp, nullptr) != ERR_OK)
    s_join.retry();
}

// Keeps the SDK's fallback address off the network: it announces it before it returns.
err_t join_linkoutput(struct netif *n, struct pbuf *p) {
  if (s_join.active() && dhcp_supplied_address(n) == 0 &&
      guard_core::is_fallback_arp(static_cast<const uint8_t *>(p->payload), p->len))
    return ERR_OK;
  return s_linkoutput(n, p);
}

}  // namespace

// Linked with --wrap=LwIP_DHCP: every join, the first one at boot included, passes through here in
// the task that would otherwise sit in the SDK until the watchdog resets the chip.
extern "C" uint8_t __real_LwIP_DHCP(uint8_t idx, uint8_t dhcp_state);
extern "C" uint8_t __wrap_LwIP_DHCP(uint8_t idx, uint8_t dhcp_state) {
  if (idx != 0 || dhcp_state != SDK_DHCP_START)
    return __real_LwIP_DHCP(idx, dhcp_state);
  struct netif *n = &xnetif[0];
  if (n->linkoutput != nullptr && n->linkoutput != join_linkoutput) {
    s_linkoutput = n->linkoutput;
    n->linkoutput = join_linkoutput;
  }
  if (s_join_timer == nullptr)
    s_join_timer = xTimerCreate("dhcpwait", pdMS_TO_TICKS(JOIN_TICK_MS), pdTRUE, nullptr, join_tick);
  s_join.begin(esphome::millis());
  if (s_join_timer != nullptr)
    xTimerStart(s_join_timer, portMAX_DELAY);
  const uint8_t result = __real_LwIP_DHCP(idx, dhcp_state);
  if (s_join_timer != nullptr)
    xTimerStop(s_join_timer, portMAX_DELAY);
  if (result != SDK_DHCP_ADDRESS_ASSIGNED)
    netif_set_addr(n, IP4_ADDR_ANY4, IP4_ADDR_ANY4, IP4_ADDR_ANY4);  // still filtered: drop the fallback
  s_join.end();
  return result;
}

namespace esphome {
namespace librevee_ip_guard {

static const char *const TAG = "ip_guard";

// netif->input has no context argument, and there is one station interface.
static IpGuard *s_guard = nullptr;
static netif_input_fn s_input = nullptr;

static void format_ip(char (&out)[16], uint32_t ip) {
  uint8_t b[4];
  std::memcpy(b, &ip, 4);
  std::snprintf(out, sizeof(out), "%u.%u.%u.%u", b[0], b[1], b[2], b[3]);
}

static void format_mac(char (&out)[18], const core::Mac &mac) {
  std::snprintf(out, sizeof(out), "%02X:%02X:%02X:%02X:%02X:%02X", mac.b[0], mac.b[1], mac.b[2], mac.b[3], mac.b[4],
                mac.b[5]);
}

static core::Mac netif_mac(const struct netif *n) {
  core::Mac mac;
  std::memcpy(mac.b, n->hwaddr, 6);
  return mac;
}

// Every received frame passes here before lwIP: a few comparisons, no allocation, no logging.
static err_t guard_input(struct pbuf *p, struct netif *inp) {
  core::Mac claimant;
  // The first pbuf of the chain holds the headers (pool segments are far longer than INSPECT_LEN).
  switch (core::inspect_frame(static_cast<const uint8_t *>(p->payload), p->len, s_guard->own_ip(), netif_mac(inp),
                              &claimant)) {
    case core::Frame::FOREIGN_CLAIM:
      s_guard->note_claim(claimant);
      break;
#ifdef USE_MDNS
    case core::Frame::MDNS_RESPONSE:
      pbuf_free(p);
      return ERR_OK;
#endif
    default:
      break;
  }
  return s_input(p, inp);
}

#ifdef USE_MDNS
static void mdns_result(struct netif *, uint8_t result) {
  if (result == MDNS_PROBING_SUCCESSFUL)
    s_guard->note_announced();
}

static void restart_mdns(void *) {
  struct netif *n = netif_default;
  if (n != nullptr && netif_is_up(n))
    mdns_resp_restart(n);  // does nothing for an interface the responder was not added to
}
#endif

void IpGuard::setup() {
  s_guard = this;
#ifdef USE_MDNS
  mdns_resp_register_name_result_cb(mdns_result);
#endif
}

void IpGuard::note_claim(const core::Mac &mac) {
  if (this->claim_pending_.load(std::memory_order_acquire))
    return;
  this->claim_ = mac;
  this->claim_pending_.store(true, std::memory_order_release);
}

void IpGuard::loop() {
  struct netif *n = netif_default;
  if (n == nullptr || n->input == nullptr)
    return;
  if (n->input != guard_input) {
    s_input = n->input;
    n->input = guard_input;
  }
  const uint32_t now = millis();
  const bool link_up = netif_is_up(n) && netif_is_link_up(n);
  const uint32_t ip = link_up ? netif_ip4_addr(n)->addr : 0;
  this->own_ip_.store(ip, std::memory_order_relaxed);
  this->guard_.set_address(ip, ip != 0 && dhcp_supplied_address(n) != 0, now);

#ifdef USE_MDNS
  // Before set_address(): a result for the previous address must not count for a new one.
  if (this->announced_.exchange(false, std::memory_order_acq_rel)) {
    this->announce_.announced();
    this->status_dirty_ = true;
  }
  this->announce_.set_address(ip, now);
  if (this->announce_.tick(now) && tcpip_try_callback(restart_mdns, nullptr) == ERR_OK)
    this->status_dirty_ = true;
#endif

  if (this->claim_pending_.load(std::memory_order_acquire)) {
    const core::Mac mac = this->claim_;
    this->claim_pending_.store(false, std::memory_order_release);
    this->handle_(this->guard_.claimed(mac, &this->gateway_, now), mac);
  }
  this->handle_(this->guard_.tick(now, link_up), core::Mac{});

  if (this->status_dirty_)
    this->publish_status_();
}

void IpGuard::handle_(core::Action action, const core::Mac &mac) {
  if (action == core::Action::NONE)
    return;
  if (action == core::Action::SEND_PROBE) {
    tcpip_try_callback(send_probe_, this);  // a lost probe is followed by the next one
    return;
  }
  if (action == core::Action::GET_ADDRESS) {
    tcpip_callback(get_address_, this);
    return;
  }

  struct netif *n = netif_default;
  const uint32_t ip = action == core::Action::GIVE_UP ? this->guard_.last_address() : this->guard_.address();
  char ip_text[16], mac_text[18], own_text[18];
  format_ip(ip_text, ip);
  format_mac(mac_text, mac);
  format_mac(own_text, netif_mac(n));
  switch (action) {
    case core::Action::GIVE_UP:
      ESP_LOGW(TAG, "%s is also used by %s (we are %s): declining it and asking for another address", ip_text,
               mac_text, own_text);
      this->give_up_ip_ = ip;
      this->own_ip_.store(0, std::memory_order_relaxed);
      tcpip_callback(give_up_, this);
      break;
    case core::Action::WARN_PROXY:
      ESP_LOGW(TAG, "%s answers ARP for %s as well as us (%s): treating it as proxy ARP, keeping the address",
               mac_text, ip_text, own_text);
      break;
    case core::Action::WARN_STATIC:
      ESP_LOGW(TAG, "The configured address %s is also used by %s (we are %s): change one of them", ip_text, mac_text,
               own_text);
      break;
    default:
      break;
  }
  this->last_event_ = action;
  this->rival_ = mac;
  this->kept_ip_ = ip;
  this->status_dirty_ = true;
}

void IpGuard::send_probe_(void *self) {
  auto *guard = static_cast<IpGuard *>(self);
  struct netif *n = netif_default;
  if (n == nullptr || !netif_is_up(n) || !netif_is_link_up(n) || netif_ip4_addr(n)->addr == 0)
    return;
  // Remember the router's hardware address: it answering for our address is proxy ARP, not a clash.
  struct eth_addr *eth = nullptr;
  const ip4_addr_t *found = nullptr;
  if (etharp_find_addr(n, netif_ip4_gw(n), &eth, &found) >= 0)
    std::memcpy(guard->gateway_.b, eth->addr, 6);

  uint8_t frame[core::ARP_FRAME_LEN];
  core::build_arp_probe(frame, netif_mac(n), netif_ip4_addr(n)->addr);
  struct pbuf *p = pbuf_alloc(PBUF_RAW, sizeof(frame), PBUF_RAM);
  if (p == nullptr)
    return;
  pbuf_take(p, frame, sizeof(frame));
  n->linkoutput(n, p);
  pbuf_free(p);
}

void IpGuard::give_up_(void *self) {
  auto *guard = static_cast<IpGuard *>(self);
  struct netif *n = netif_default;
  if (n == nullptr || dhcp_supplied_address(n) == 0 || netif_ip4_addr(n)->addr != guard->give_up_ip_)
    return;
  const uint32_t server = ip_2_ip4(&netif_dhcp_data(n)->server_ip_addr)->addr;
  // Stop the client first: it frees UDP port 68 for the DECLINE and cancels the lease timers.
  dhcp_stop(n);

  uint8_t packet[core::DHCP_PACKET_LEN];
  core::build_dhcp_decline(packet, netif_mac(n), guard->give_up_ip_, server, millis());
  struct udp_pcb *pcb = udp_new();
  struct pbuf *p = pbuf_alloc(PBUF_TRANSPORT, sizeof(packet), PBUF_RAM);
  if (pcb != nullptr && p != nullptr) {
    ip_set_option(pcb, SOF_REUSEADDR);
    ip_set_option(pcb, SOF_BROADCAST);
    udp_bind(pcb, IP4_ADDR_ANY, 68);
    pbuf_take(p, packet, sizeof(packet));
    udp_sendto_if_src(pcb, p, IP_ADDR_BROADCAST, 67, n, IP4_ADDR_ANY);
  }
  if (p != nullptr)
    pbuf_free(p);
  if (pcb != nullptr)
    udp_remove(pcb);
  netif_set_addr(n, IP4_ADDR_ANY4, IP4_ADDR_ANY4, IP4_ADDR_ANY4);
}

void IpGuard::get_address_(void *) {
  struct netif *n = netif_default;
  if (n == nullptr || !netif_is_up(n) || !netif_is_link_up(n))
    return;  // the Wi-Fi join that brings the link back runs DHCP itself
  const struct dhcp *dhcp = netif_dhcp_data(n);
  if (dhcp == nullptr || dhcp->state == DHCP_STATE_OFF)
    dhcp_start(n);
}

void IpGuard::publish_status_() {
  this->status_dirty_ = false;
  if (this->status_ == nullptr)
    return;
  char ip_text[16], mac_text[18];
  format_ip(ip_text, this->kept_ip_);
  format_mac(mac_text, this->rival_);
  char text[160];
  size_t len = 0;
  switch (this->last_event_) {
    case core::Action::GIVE_UP:
      len = std::snprintf(text, sizeof(text), "Gave up %s, also used by %s (%u)", ip_text, mac_text,
                          this->guard_.give_ups());
      break;
    case core::Action::WARN_PROXY:
      len = std::snprintf(text, sizeof(text), "Proxy ARP from %s, keeping %s", mac_text, ip_text);
      break;
    case core::Action::WARN_STATIC:
      len = std::snprintf(text, sizeof(text), "Configured address %s also used by %s", ip_text, mac_text);
      break;
    default:
      len = std::snprintf(text, sizeof(text), "No address clash");
      break;
  }
#ifdef USE_MDNS
  std::snprintf(text + len, sizeof(text) - len, "; mDNS %s", this->announce_.pending() ? "announcing" : "announced");
#endif
  if (this->status_->state != text)
    this->status_->publish_state(text);
}

void IpGuard::dump_config() {
  ESP_LOGCONFIG(TAG, "Address clash guard and mDNS keeper");
  LOG_TEXT_SENSOR("  ", "Status", this->status_);
}

}  // namespace librevee_ip_guard
}  // namespace esphome

#endif  // USE_LIBRETINY
