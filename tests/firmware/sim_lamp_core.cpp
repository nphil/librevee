// Host driver for components/librevee_lamp/lamp_core.h, used by tests/test_lamp_core.py.
//
//   sim_lamp_core frames   stdin: one hex string of raw UART bytes (spaces ignored)
//                          stdout: "frame CMD PAYLOADHEX" per valid frame, then "stats ok badlen badsum timeouts junk"
//   sim_lamp_core lan      stdin: one LAN datagram (JSON text)
//                          stdout: "reject NAME" or "frame CMD PAYLOADHEX" lines
//   sim_lamp_core build    argv: CMD PAYLOADHEX  ->  frame hex
//   sim_lamp_core identity stdin: hex of a 0xC0 payload -> "device SKU BLEHW BLESW" or "invalid"
//   sim_lamp_core state    stdin: hex of a 0xC1 payload -> "on BRIGHTNESS R G B K" or "invalid"
#include <cstdio>
#include <iostream>
#include <iterator>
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
    Reject r = translate_write(req, out);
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
  } else {
    return 2;
  }
  return 0;
}
