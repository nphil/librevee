// Host scenarios for components/librevee_ip_guard/ip_guard_core.h: a lamp, the other computers on
// its network and a DHCP server, stepped in milliseconds. Frames are the real Ethernet bytes.
#include <cstdio>
#include <cstring>
#include <vector>

#include "ip_guard_core.h"

using namespace esphome::librevee_ip_guard::core;

static int failures = 0;
#define CHECK(cond, ...) \
  do { \
    if (!(cond)) { \
      failures++; \
      std::printf("FAIL %s:%d [%s] ", __FILE__, __LINE__, scenario); \
      std::printf(__VA_ARGS__); \
      std::printf("\n"); \
    } \
  } while (0)

static const char *scenario = "";

static Mac mac(uint8_t last) { return Mac{{0x02, 0, 0, 0, 0, last}}; }
static uint32_t ip(uint8_t last) {
  const uint8_t b[4] = {192, 168, 50, last};
  uint32_t v;
  std::memcpy(&v, b, 4);
  return v;
}

using Bytes = std::vector<uint8_t>;

static Bytes arp(uint16_t op, const Mac &from, uint32_t from_ip, const Mac &to, uint32_t to_ip) {
  Bytes f(ARP_FRAME_LEN, 0);
  std::memcpy(f.data(), to.b, 6);
  std::memcpy(f.data() + 6, from.b, 6);
  const uint8_t head[] = {0x08, 0x06, 0, 1, 8, 0, 6, 4, static_cast<uint8_t>(op >> 8), static_cast<uint8_t>(op)};
  std::memcpy(f.data() + 12, head, sizeof(head));
  std::memcpy(f.data() + 22, from.b, 6);
  std::memcpy(f.data() + 28, &from_ip, 4);
  std::memcpy(f.data() + 32, to.b, 6);
  std::memcpy(f.data() + 38, &to_ip, 4);
  return f;
}

struct Other {
  Mac hw;
  uint32_t addr;
  uint32_t boots_at;  // offset from the start
  bool answers_every_address;
};

// The lamp as the component drives it, plus a DHCP server handing out `leases` in order.
struct Net {
  static constexpr uint32_t STEP = 16;
  ConflictGuard guard;
  Mac own = mac(1);
  Mac gateway = mac(254);
  uint32_t start;
  uint32_t now;
  uint32_t addr{0};
  bool from_dhcp{true};
  std::vector<uint32_t> leases;
  size_t next_lease{0};
  std::vector<Other> others;
  bool dropping{false};  // the interface loses a given-up address one step later, as on the device
  std::vector<uint32_t> give_up_times;  // offsets
  std::vector<uint32_t> gave_up;
  int proxy_warnings{0};
  int static_warnings{0};
  int probes{0};

  explicit Net(uint32_t start_ms = 5000) : start(start_ms), now(start_ms) {}

  uint32_t elapsed() const { return now - start; }

  void take_lease() {
    addr = leases[next_lease < leases.size() ? next_lease : leases.size() - 1];
    next_lease++;
  }

  void receive(const Bytes &frame) {
    Mac who;
    if (inspect_frame(frame.data(), frame.size(), addr, own, &who) == Frame::FOREIGN_CLAIM)
      act(guard.claimed(who, &gateway, now), who);
  }

  void act(Action action, const Mac &who) {
    switch (action) {
      case Action::SEND_PROBE: {
        probes++;
        uint8_t probe[ARP_FRAME_LEN];
        build_arp_probe(probe, own, addr);
        uint32_t sender, target;
        std::memcpy(&sender, probe + 28, 4);
        std::memcpy(&target, probe + 38, 4);
        CHECK(sender == 0, "a probe must not announce our address");
        CHECK(target == addr, "a probe asks for our own address");
        for (const Other &o : others) {
          if (elapsed() < o.boots_at || !(o.answers_every_address || o.addr == target))
            continue;
          receive(arp(2, o.hw, target, own, 0));
        }
        break;
      }
      case Action::GIVE_UP:
        give_up_times.push_back(elapsed());
        gave_up.push_back(guard.last_address());
        CHECK(guard.last_address() == addr, "gives up the address it holds");
        dropping = true;
        break;
      case Action::GET_ADDRESS:
        CHECK(addr == 0, "asks for an address only without one");
        take_lease();
        break;
      case Action::WARN_PROXY:
        proxy_warnings++;
        break;
      case Action::WARN_STATIC:
        static_warnings++;
        break;
      case Action::NONE:
        break;
    }
    (void) who;
  }

  void run(uint32_t ms) {
    for (uint32_t t = 0; t < ms; t += STEP) {
      now += STEP;
      guard.set_address(addr, from_dhcp && addr != 0, now);
      if (dropping) {
        addr = 0;
        dropping = false;
      }
      act(guard.tick(now, true), Mac{});
    }
  }
};

// The reported fault: the lamp takes an address whose owner is still booting; the owner comes up
// 45 s later, never announces itself and only answers our probe by unicast.
static void late_owner(uint32_t start_ms, const char *name) {
  scenario = name;
  Net net(start_ms);
  net.leases = {ip(50), ip(51)};
  net.others = {{mac(9), ip(50), 45000, false}};
  net.take_lease();
  net.run(45000);
  CHECK(net.give_up_times.empty(), "nobody else has the address yet");
  net.run(75000);
  CHECK(net.give_up_times.size() == 1, "gave up %zu times", net.give_up_times.size());
  if (!net.give_up_times.empty())
    CHECK(net.give_up_times[0] <= 110000, "found the owner only after %u ms", (unsigned) net.give_up_times[0]);
  CHECK(net.addr == ip(51), "ends up on the next lease");
  // Nothing the lamp does touches the owner's address again.
  Other &owner = net.others[0];
  for (int i = 0; i < 6 * 60; i++) {
    net.run(10000);
    net.receive(arp(1, owner.hw, owner.addr, Mac{}, ip(254)));  // the owner talking to its router
    CHECK(net.addr != owner.addr, "took the owner's address again");
  }
  CHECK(net.give_up_times.size() == 1, "flapped: %zu give-ups", net.give_up_times.size());
}

static void confirmation() {
  scenario = "confirmation";
  Net net;
  net.leases = {ip(50), ip(51)};
  net.take_lease();
  net.run(20000);
  // A gratuitous ARP pair from a machine that then goes away is one sighting, not two.
  net.receive(arp(1, mac(9), ip(50), Mac{}, ip(50)));
  net.receive(arp(2, mac(9), ip(50), Mac{}, ip(50)));
  net.run(200000);
  CHECK(net.give_up_times.empty(), "one burst must not move the lamp");
  // Our own frames and other addresses are not claims.
  net.receive(arp(1, net.own, ip(50), Mac{}, ip(50)));
  net.receive(arp(1, mac(9), ip(77), Mac{}, ip(50)));
  net.receive(arp(1, mac(9), 0, Mac{}, ip(50)));
  net.run(5000);
  net.receive(arp(1, net.own, ip(50), Mac{}, ip(50)));
  net.receive(arp(1, mac(9), ip(77), Mac{}, ip(50)));
  CHECK(net.give_up_times.empty(), "no claim, no move");
}

static void router_proxy_arp() {
  scenario = "gateway proxy arp";
  Net net;
  net.leases = {ip(50), ip(51)};
  net.others = {{net.gateway, ip(254), 0, true}};
  net.take_lease();
  net.run(3600000);
  CHECK(net.give_up_times.empty(), "gave up to the router's proxy ARP");
  CHECK(net.proxy_warnings == 1, "warned %d times", net.proxy_warnings);
  CHECK(net.addr == ip(50), "keeps its address");

  scenario = "other proxy arp";
  Net ap;
  ap.leases = {ip(50), ip(51), ip(52), ip(53)};
  ap.others = {{mac(33), ip(200), 0, true}};
  ap.take_lease();
  ap.run(3600000);
  CHECK(ap.give_up_times.size() == 3, "gave up %zu times", ap.give_up_times.size());
  CHECK(ap.addr == ip(53), "keeps the fourth address");
  CHECK(ap.proxy_warnings == 1, "warned %d times", ap.proxy_warnings);
}

// Containers on one server share its hardware address. After a power cut the lamp takes container
// A's address, moves on, gets container B's address while B is still booting, and B claims it.
static void shared_hardware_address() {
  scenario = "containers on one server";
  Net net;
  net.leases = {ip(50), ip(51), ip(52)};
  net.others = {{mac(40), ip(50), 0, false}, {mac(40), ip(51), 60000, false}};
  net.take_lease();
  net.run(3600000);
  CHECK(net.give_up_times.size() == 2, "gave up %zu times", net.give_up_times.size());
  CHECK(net.addr == ip(52), "leaves the second container its address");
  CHECK(net.proxy_warnings == 0, "two addresses on one station is not proxy ARP");
}

// The server keeps handing back an address somebody else really uses (a clashing reservation).
static void stubborn_server() {
  scenario = "stubborn server";
  Net net;
  net.leases = {ip(50)};
  net.others = {{mac(9), ip(50), 0, false}};
  net.take_lease();
  net.run(3600000);
  CHECK(net.give_up_times.size() >= 3, "kept using a clashing address");
  CHECK(net.give_up_times.size() <= 12, "flapped %zu times in an hour", net.give_up_times.size());
  for (size_t i = 2; i < net.give_up_times.size(); i++)
    CHECK(net.give_up_times[i] - net.give_up_times[i - 1] + 2000 >= net.give_up_times[i - 1] - net.give_up_times[i - 2],
          "retries must not speed up");
  CHECK(net.proxy_warnings == 0, "the same address again is a real owner");
}

static void configured_address() {
  scenario = "static address";
  Net net;
  net.from_dhcp = false;
  net.addr = ip(50);
  net.others = {{mac(9), ip(50), 0, false}};
  net.run(3600000);
  CHECK(net.give_up_times.empty(), "a configured address is kept");
  CHECK(net.static_warnings >= 1 && net.static_warnings <= 7, "warned %d times", net.static_warnings);
}

static void link_down_during_backoff() {
  scenario = "link down";
  ConflictGuard guard;
  const Mac gateway = mac(254), rival = mac(9);
  uint32_t now = 1000;
  guard.set_address(ip(50), true, now);
  CHECK(guard.claimed(rival, &gateway, now) == Action::NONE, "first sighting");
  now += 1500;
  CHECK(guard.claimed(rival, &gateway, now) == Action::GIVE_UP, "second sighting");
  now += 60000;
  CHECK(guard.tick(now, false) == Action::NONE, "no DHCP while the link is down");
  CHECK(guard.tick(now + 16, true) == Action::GET_ADDRESS, "asks once the link is back");
}

static void frames() {
  scenario = "frames";
  // IPv4 UDP to port 5353: a DNS response is filtered, a query is not.
  Bytes f(ETH_HEADER_LEN + 20 + 8 + 12, 0);
  f[12] = 0x08;
  f[14] = 0x45;
  f[ETH_HEADER_LEN + 9] = 17;
  uint8_t *udp = f.data() + ETH_HEADER_LEN + 20;
  udp[2] = 5353 >> 8;
  udp[3] = 5353 & 0xFF;
  Mac who;
  const Mac own = mac(1);
  CHECK(inspect_frame(f.data(), f.size(), ip(50), own, &who) == Frame::OTHER, "a query passes");
  udp[10] = 0x84;
  CHECK(inspect_frame(f.data(), f.size(), ip(50), own, &who) == Frame::MDNS_RESPONSE, "a response is caught");
  udp[3] = 0;
  CHECK(inspect_frame(f.data(), f.size(), ip(50), own, &who) == Frame::OTHER, "other ports pass");
  udp[3] = 5353 & 0xFF;
  f[ETH_HEADER_LEN + 6] = 0x00, f[ETH_HEADER_LEN + 7] = 0x10;
  CHECK(inspect_frame(f.data(), f.size(), ip(50), own, &who) == Frame::OTHER, "later fragments pass");
  for (size_t len = 0; len < f.size(); len++)
    inspect_frame(f.data(), len, ip(50), own, &who);  // any truncation is accepted
  const Bytes claim = arp(2, mac(9), ip(50), own, ip(50));
  for (size_t len = 0; len < claim.size(); len++) {
    const Bytes cut(claim.begin(), claim.begin() + len);
    CHECK(inspect_frame(cut.data(), len, ip(50), own, &who) == Frame::OTHER, "truncated ARP");
  }

  // The DECLINE names the address and the server, or routers ignore it.
  uint8_t packet[DHCP_PACKET_LEN];
  build_dhcp_decline(packet, own, ip(50), ip(254), 0x11223344);
  CHECK(packet[0] == 1 && packet[2] == 6 && std::memcmp(packet + 28, own.b, 6) == 0, "BOOTREQUEST from us");
  const uint8_t expect[] = {99, 130, 83, 99, 53, 1, 4, 50, 4, 192, 168, 50, 50, 54, 4, 192, 168, 50, 254, 255};
  CHECK(std::memcmp(packet + 236, expect, sizeof(expect)) == 0, "options");
}

static void announcing() {
  scenario = "mdns announce";
  AnnounceKeeper keeper;
  uint32_t now = 0xFFFFF000u;  // across the millis() wrap
  auto run = [&](uint32_t ms) {
    int restarts = 0;
    for (uint32_t t = 0; t < ms; t += 16) {
      now += 16;
      restarts += keeper.tick(now);
    }
    return restarts;
  };
  keeper.set_address(ip(50), now);
  CHECK(run(2000) == 1, "one restart shortly after the address");
  keeper.announced();
  CHECK(run(600000) == 0, "quiet once announced");
  keeper.set_address(0, now);
  CHECK(run(60000) == 0, "nothing to announce without an address");
  keeper.set_address(ip(51), now);
  const int first_hour = run(3600000);
  CHECK(first_hour >= 4 && first_hour <= 20, "never announced: %d restarts in an hour", first_hour);
  CHECK(run(3600000) <= 13, "settles at a slow retry");
}

// The SDK's wait as the joining task runs it: no watchdog feed, lwIP's own give-up after 62 s,
// and a timer that asks the watch every 250 ms.
struct Join {
  bool leased;
  bool stopped;
  uint32_t took;
  int stops;
};
static Join join(JoinWatch &watch, uint32_t start, uint32_t lease_at) {
  Join j{false, false, 0, 0};
  watch.begin(start);
  for (uint32_t t = 0; t <= 62000; t += 10) {
    if (j.stopped || (j.leased = t >= lease_at)) {
      j.took = t;
      break;
    }
    if (t % 250 == 0 && watch.due(start + t, false)) {
      j.stops++;
      j.stopped = true;
    }
  }
  watch.end();
  return j;
}

static void slow_router(uint32_t start, const char *name) {
  scenario = name;
  constexpr uint32_t WATCHDOG_MS = 10000;
  JoinWatch watch;
  // Access points back before the router: every attempt must end before the watchdog does.
  for (int attempt = 0; attempt < 20; attempt++) {
    const Join j = join(watch, start + attempt * 15000u, 62000);
    CHECK(!j.leased && j.stops == 1, "stopped %d times", j.stops);
    CHECK(j.took < WATCHDOG_MS - 1000, "held the main loop for %u ms", (unsigned) j.took);
  }
  const Join late = join(watch, start, 7000);
  CHECK(late.leased && late.stops == 0, "a lease at 7 s must not be cut off");
  // The guard's own DHCP restart after a give-up is no join: nothing is ever stopped.
  CHECK(!watch.due(start + 60000, false), "stopped DHCP outside a join");
  watch.begin(start);
  CHECK(!watch.due(start + 60000, true), "stopped a join that has its address");
  CHECK(watch.due(start + 60000, false), "due");
  watch.retry();
  CHECK(watch.due(start + 60250, false), "an undelivered stop is repeated");
}

static void fallback_address() {
  scenario = "sdk fallback address";
  const uint8_t a[4] = {192, 168, 1, 80};
  uint32_t fallback;
  std::memcpy(&fallback, a, 4);
  const Bytes claim = arp(1, mac(1), fallback, Mac{}, fallback);
  CHECK(is_fallback_arp(claim.data(), claim.size()), "its announcement is held back");
  const Bytes probe = arp(1, mac(1), 0, Mac{}, fallback);
  CHECK(!is_fallback_arp(probe.data(), probe.size()), "asking about that address passes");
  const Bytes other = arp(1, mac(1), ip(50), Mac{}, ip(50));
  CHECK(!is_fallback_arp(other.data(), other.size()), "our own address passes");
  CHECK(!is_fallback_arp(claim.data(), claim.size() - 1), "truncated frame");
}

int main() {
  slow_router(5000, "slow router");
  slow_router(0xFFFFFFFFu - 4000u, "slow router across the millis wrap");
  fallback_address();
  late_owner(5000, "late owner");
  late_owner(0xFFFFFFFFu - 50000u, "late owner across the millis wrap");
  confirmation();
  router_proxy_arp();
  shared_hardware_address();
  stubborn_server();
  configured_address();
  link_down_during_backoff();
  frames();
  announcing();
  if (failures)
    std::printf("%d failure(s)\n", failures);
  return failures ? 1 : 0;
}
