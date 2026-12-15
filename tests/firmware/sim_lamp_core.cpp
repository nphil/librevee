// Host driver for components/librevee_lamp/lamp_core.h, used by tests/test_lamp_core.py.
//
//   sim_lamp_core frames   stdin: one hex string of raw UART bytes (spaces ignored)
//                          stdout: "frame CMD PAYLOADHEX" per valid frame, then "stats ok badlen badsum timeouts junk"
//   sim_lamp_core lan [PROFILE]
//                          stdin: one LAN datagram (JSON text); PROFILE h6072 (default) or h60b0
//                          stdout: "reject NAME" or "frame CMD PAYLOADHEX" lines
//   sim_lamp_core build    argv: CMD PAYLOADHEX  ->  frame hex
//   sim_lamp_core identity stdin: hex of a 0xC0 payload -> "device SKU BLEHW BLESW" or "invalid"
//   sim_lamp_core state    stdin: hex of a 0xC1 payload -> "on BRIGHTNESS R G B K" or "invalid"
//   sim_lamp_core zones    stdin: hex of a 0xC1 payload -> "zones MASTER RIPPLE SIDE BOTTOM RIPPLE_K SPEED BOTTOM_K BOTTOM_PCT" or "none"
//   sim_lamp_core zonerule argv: RSB ZONE ON (RSB = three 0/1 digits)  ->  RSB after the lamp's two-of-three rule
//   sim_lamp_core zoneframe argv: ZONE ON  ->  hex of the 20-byte app frame, or "invalid"
//   sim_lamp_core handshake argv: PROFILE IDENTITY_AT_MS STATE_AT_MS END_MS  ->  "T ACTION" per request
//                          (a request is answered once the given time has passed; -1 = never)
//   sim_lamp_core script   argv: PROFILE; stdin: commands for the E-command gate, stream and microphone
//                          (t, restart, reset, probe, e3, state, ready, frame, poll, stop, lease,
//                           razer, micwant, micpoll, e2, e1, gaveup)
#include <cstdio>
#include <iostream>
#include <iterator>
#include <sstream>
#include <string>
#include <vector>

#include "lamp_core.h"

using namespace esphome::librevee_lamp::core;

static std::vector<uint8_t> from_hex(const std::string &s) {
  std::vector<uint8_t> out;
  int hi = -1;
  for (char c : s) {
    int v = c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1;
    if (v < 0)
      continue;
    if (hi < 0) {
      hi = v;
    } else {
      out.push_back(static_cast<uint8_t>(hi << 4 | v));
      hi = -1;
    }
  }
  return out;
}

static void print_hex(const uint8_t *p, size_t n) {
  for (size_t i = 0; i < n; i++)
    printf("%02X", p[i]);
}

int main(int argc, char **argv) {
  if (argc < 2)
    return 2;
  std::string mode = argv[1];
  std::string input((std::istreambuf_iterator<char>(std::cin)), std::istreambuf_iterator<char>());
  if (mode == "frames") {
    FrameParser parser;
    uint32_t now = 0;
    for (uint8_t b : from_hex(input)) {
      // A "tick" far in the future is simulated by the byte 0x100 never occurring; timing is tested separately.
      if (parser.feed(b, now)) {
        do {
          printf("frame %02X ", parser.cmd());
          print_hex(parser.payload(), parser.length());
          printf("\n");
        } while (parser.consume());
      }
      now += 1;
    }
    printf("stats %u %u %u %u %u\n", parser.frames_ok, parser.bad_length, parser.bad_checksum, parser.timeouts,
           parser.garbage_bytes);
  } else if (mode == "stall") {
    // A partial frame that never completes must be dropped after 500 ms and the next frame still parsed.
    FrameParser parser;
    std::vector<uint8_t> partial = {0x55, 0x01, 0x05, 0x00, 0x00, 0x00, 0xC1, 0x01};
    for (uint8_t b : partial)
      parser.feed(b, 0);
    parser.tick(501);
    uint8_t buf[16];
    size_t n = build_frame(0xCE, nullptr, 0, buf, sizeof(buf));
    bool got = false;
    for (size_t i = 0; i < n; i++)
      got = parser.feed(buf[i], 600 + i);
    printf("timeouts %u next_frame %d cmd %02X\n", parser.timeouts, got ? 1 : 0, got ? parser.cmd() : 0);
  } else if (mode == "lan") {
    LanRequest req;
    if (!LanParser::parse(input.data(), input.size(), req)) {
      printf("reject MALFORMED\n");
      return 0;
    }
    std::vector<Outgoing> out;
    const Profile *profile = argc >= 3 ? profile_by_name(argv[2]) : &PROFILE_H6072;
    if (profile == nullptr)
      return 2;
    Reject r = translate_write(req, out, *profile);
    if (r != Reject::NONE) {
      printf("reject %d\n", static_cast<int>(r));
      return 0;
    }
    for (auto &o : out) {
      printf("frame %02X ", o.cmd);
      print_hex(o.payload.data(), o.payload.size());
      printf("\n");
    }
  } else if (mode == "build" && argc >= 4) {
    auto payload = from_hex(argv[3]);
    uint8_t cmd = static_cast<uint8_t>(strtoul(argv[2], nullptr, 16));
    uint8_t buf[MAX_FRAME];
    size_t n = build_frame(cmd, payload.data(), payload.size(), buf, sizeof(buf));
    print_hex(buf, n);
    printf("\n");
  } else if (mode == "identity") {
    auto p = from_hex(input);
    Identity id;
    if (decode_identity(p.data(), p.size(), id))
      printf("device %s %s %s %s\n", id.device_id, id.sku, id.ble_hard, id.ble_soft);
    else
      printf("invalid\n");
  } else if (mode == "state") {
    auto p = from_hex(input);
    LightState s;
    if (decode_state(p.data(), p.size(), s))
      printf("%s %u %u %u %u %u\n", s.on ? "on" : "off", s.brightness, s.r, s.g, s.b, s.kelvin);
    else
      printf("invalid\n");
  } else if (mode == "zones") {
    auto p = from_hex(input);
    Zones z;
    if (decode_zones(p.data(), p.size(), z))
      printf("zones %d %d %d %d %u %u %u %u\n", z.master, z.ripple, z.side, z.bottom, z.ripple_kelvin, z.ripple_speed,
             z.bottom_kelvin, z.bottom_brightness);
    else
      printf("none\n");
  } else if (mode == "zonerule" && argc >= 5) {
    Zones z;
    z.ripple = argv[2][0] == '1';
    z.side = argv[2][1] == '1';
    z.bottom = argv[2][2] == '1';
    zones_after_write(z, static_cast<uint8_t>(atoi(argv[3])), atoi(argv[4]) != 0);
    printf("%d%d%d\n", z.ripple, z.side, z.bottom);
  } else if (mode == "zoneframe" && argc >= 4) {
    uint8_t f[APP_FRAME_LEN];
    if (build_zone_frame(static_cast<uint8_t>(atoi(argv[2])), atoi(argv[3]) != 0, f)) {
      print_hex(f, sizeof(f));
      printf("\n");
    } else {
      printf("invalid\n");
    }
  } else if (mode == "handshake" && argc >= 6) {
    const Profile *profile = profile_by_name(argv[2]);
    if (profile == nullptr)
      return 2;
    long identity_at = atol(argv[3]), state_at = atol(argv[4]), end = atol(argv[5]);
    static const char *const NAMES[] = {"NONE", "VERSIONS", "IDENTITY", "STATE", "STATE_QUERY"};
    Handshake h;
    h.start(profile, 0);
    for (long t = 0; t <= end; t += 10) {
      bool id_ok = identity_at >= 0 && t >= identity_at;
      bool st_ok = state_at >= 0 && t >= state_at;
      HsAction a = h.poll(static_cast<uint32_t>(t), id_ok, st_ok, st_ok ? static_cast<uint32_t>(t - state_at) : 0, 0);
      if (a != HsAction::NONE)
        printf("%ld %s\n", t, NAMES[static_cast<int>(a)]);
    }
  } else if (mode == "script" && argc >= 3) {
    const Profile *profile = profile_by_name(argv[2]);
    if (profile == nullptr)
      return 2;
    static const char *const GATE[] = {"unknown", "probing", "stock", "patched"};
    PatchGate gate;
    StreamPlanner planner;
    MicControl mic;
    uint32_t now = 0;
    bool ready = true;
    std::istringstream lines(input);
    std::string line;
    while (std::getline(lines, line)) {
      std::istringstream words(line);
      std::string cmd, arg;
      words >> cmd >> arg;
      std::vector<uint8_t> bytes = from_hex(arg);
      std::vector<uint8_t> out;
      if (cmd == "t") {
        now = static_cast<uint32_t>(atol(arg.c_str()));
      } else if (cmd == "restart") {
        gate.restart(now);
      } else if (cmd == "reset") {
        gate.reset();
        planner.reset();
        mic.reset();
      } else if (cmd == "probe") {
        printf("probe %s\n", gate.probe_due(now) ? "due" : "none");
      } else if (cmd == "e3") {
        printf("e3 %s\n", gate.on_probe_reply(bytes.data(), bytes.size()) ? "accepted" : "refused");
      } else if (cmd == "state") {
        printf("state %s\n", GATE[static_cast<int>(gate.state())]);
      } else if (cmd == "ready") {
        ready = arg == "1";
      } else if (cmd == "lease") {
        planner.set_lease(static_cast<uint16_t>(atoi(arg.c_str())));
      } else if (cmd == "frame" || cmd == "razer") {
        StreamFrame f;
        if (cmd == "razer") {
          if (!razer_to_stream(bytes.data(), bytes.size(), *profile, f)) {
            printf("razer invalid\n");
            continue;
          }
          printf("ring ");
          print_hex(f.ring, sizeof(f.ring));
          printf("\n");
        } else if (bytes.size() == 28) {
          memcpy(f.ring, bytes.data(), 24);
          f.ripple_a = bytes[24];
          f.ripple_b = bytes[25];
          f.warm = bytes[26];
          f.cold = bytes[27];
        } else {
          printf("frame invalid\n");
          continue;
        }
        static const char *const SUBMIT[] = {"ACCEPTED", "NOT_PATCHED", "NOT_READY"};
        printf("submit %s\n", SUBMIT[static_cast<int>(planner.submit(gate, ready, f))]);
      } else if (cmd == "stop") {
        planner.stop();
      } else if (cmd == "poll") {
        if (planner.poll(gate, now, out)) {
          printf("e0 ");
          print_hex(out.data(), out.size());
          printf("\n");
        } else {
          printf("e0 none\n");
        }
      } else if (cmd == "micwant") {
        mic.set_wanted(arg == "1");
      } else if (cmd == "micpoll") {
        if (mic.poll(gate, now, out)) {
          printf("e2 ");
          print_hex(out.data(), out.size());
          printf("\n");
        } else {
          printf("e2 none\n");
        }
      } else if (cmd == "e2") {
        printf("e2 reply %s confirmed %d\n", mic.on_reply(gate, bytes.data(), bytes.size()) ? "accepted" : "refused",
               mic.confirmed());
      } else if (cmd == "e1") {
        MicReport r;
        if (mic.decode_report(gate, bytes.data(), bytes.size(), r))
          printf("e1 %u %d %u\n", r.level, r.beat, r.peak);
        else
          printf("e1 refused\n");
      } else if (cmd == "gaveup") {
        printf("gaveup %d\n", mic.gave_up(now));
      }
    }
  } else {
    return 2;
  }
  return 0;
}
