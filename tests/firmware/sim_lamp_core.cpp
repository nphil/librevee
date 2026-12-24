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
//   sim_lamp_core guard    argv: PROFILE; stdin: boot guard script against a fake flash that ANDs programs,
//                          can lose power mid-operation and reports what changed (flash, fill, image, info,
//                          cfg, snap, cut, boot, confirm, byte, changed, text)
#include <cstdio>
#include <deque>
#include <iostream>
#include <iterator>
#include <memory>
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
    uint8_t razer_override = argc >= 4 ? static_cast<uint8_t>(atoi(argv[3])) : 0;
    Reject r = translate_write(req, out, *profile, razer_override);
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
    std::deque<Outgoing> tx;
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
      } else if (cmd == "pixels") {
        printf("pixels %u\n", static_cast<unsigned>(gate.num_pixels()));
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
        const bool taken = mic.on_reply(gate, now, bytes.data(), bytes.size());
        printf("e2 reply %s confirmed %d\n", taken ? "accepted" : "refused", mic.confirmed());
      } else if (cmd == "e1") {
        MicReport r;
        if (mic.decode_report(gate, now, bytes.data(), bytes.size(), r))
          printf("e1 %u %d %u\n", r.level, r.beat, r.peak);
        else
          printf("e1 refused\n");
      } else if (cmd == "gaveup") {
        printf("gaveup %d\n", mic.gave_up(now));
      } else if (cmd == "music") {
        mic.set_music(arg == "1");
      } else if (cmd == "nudge") {
        mic.nudge(now);
      } else if (cmd == "query") {
        printf("query %s\n", mic.state_due(gate, now) ? "due" : "none");
      } else if (cmd == "lampmode") {
        // A state report: what mode it says, and what the adapter makes of an app-frame command.
        uint8_t lamp_mode = 0;
        if (decode_lamp_mode(bytes.data(), bytes.size(), lamp_mode))
          printf("lampmode %02X %d\n", lamp_mode, is_music_mode(*profile, lamp_mode));
        else
          printf("lampmode none\n");
      } else if (cmd == "startsmusic") {
        printf("startsmusic %d\n", starts_music(*profile, bytes.data(), bytes.size()));
      } else if (cmd == "queue") {
        // The adapter's TX queue: a polled E0 (or any payload for another command) waits in it.
        unsigned command = static_cast<unsigned>(strtoul(arg.c_str(), nullptr, 16));
        std::string hex;
        words >> hex;
        Outgoing item;
        item.cmd = static_cast<uint8_t>(command);
        item.payload = from_hex(hex);
        tx.push_back(item);
      } else if (cmd == "drop") {
        const size_t freed = drop_queued_leases(tx);
        printf("drop %u", static_cast<unsigned>(freed));
        for (const Outgoing &item : tx) {
          printf(" %02X:", item.cmd);
          print_hex(item.payload.data(), item.payload.size());
        }
        printf("\n");
      }
    }
  } else if (mode == "guard") {
    // Fake flash that ANDs programs (like the real chip), counts any 0 -> 1 attempt, can lose power
    // in the middle of an operation, and remembers a snapshot so the test can see what changed.
    struct FakeFlash : FlashIo {
      std::vector<uint8_t> mem, snap;
      long ops{0}, cut_at{-1};
      bool dead{false};
      int violations{0};
      bool read(uint32_t off, uint8_t *buf, size_t len) override {
        if (static_cast<uint64_t>(off) + len > mem.size())
          return false;
        memcpy(buf, mem.data() + off, len);
        return true;
      }
      bool torn() {
        if (dead)
          return true;
        ops++;
        if (cut_at >= 0 && ops == cut_at) {
          dead = true;
          cut_at = -1;
          return true;  // this operation is the one that loses power
        }
        return false;
      }
      bool program(uint32_t off, const uint8_t *data, size_t len) override {
        if (static_cast<uint64_t>(off) + len > mem.size())
          return false;
        bool was_dead = dead;
        bool lose = torn();
        size_t n = lose && !was_dead ? (len + 1) / 2 : (lose ? 0 : len);
        if (lose && !was_dead && len == 1)
          n = 0;
        for (size_t i = 0; i < n; i++) {
          if ((mem[off + i] & data[i]) != data[i])
            violations++;
          mem[off + i] &= data[i];
        }
        return !lose;
      }
      bool erase_sector(uint32_t off) override {
        if (off % 0x1000 != 0 || static_cast<uint64_t>(off) + 0x1000 > mem.size())
          return false;
        bool was_dead = dead;
        bool lose = torn();
        size_t n = lose && !was_dead ? 0x800 : (lose ? 0 : 0x1000);
        memset(mem.data() + off, 0xFF, n);
        return !lose;
      }
    } flash;
    BootInfo info;
    GuardConfig cfg;
    std::unique_ptr<BootGuard> guard;
    static const char *const STATES[] = {"NOT_RUN", "INERT", "ARMED", "CONFIRMED", "ROLLED_BACK", "ERROR"};
    static const char *const WHYS[] = {"NONE", "BAD_CONFIG", "GEOMETRY", "OWN_HEADER", "NO_FALLBACK", "IMAGE_LAYOUT", "FLASH"};
    std::istringstream lines(input);
    std::string line;
    while (std::getline(lines, line)) {
      std::istringstream words(line);
      std::string cmd;
      words >> cmd;
      std::vector<unsigned long> n;
      std::string w;
      while (words >> w)
        n.push_back(strtoul(w.c_str(), nullptr, 0));
      if (cmd == "flash" && n.size() >= 1) {
        flash.mem.assign(n[0], 0xFF);
      } else if (cmd == "fill" && n.size() >= 3) {
        memset(flash.mem.data() + n[0], static_cast<int>(n[1]), n[2]);  // fill OFF BYTE LEN
      } else if (cmd == "image" && n.size() >= 6) {
        // image START SIZE TYPE KEYBYTE SIGBYTE SERIAL: two sub-images, tail of 0x87 like the stock file
        uint8_t *p = flash.mem.data() + n[0];
        size_t size = n[1];
        memset(p, 0xA5, size);
        memset(p, static_cast<int>(n[4]), 0x20);
        memset(p + 0x20, static_cast<int>(n[3]), 0x20);
        uint32_t hdr2 = 0x1000;
        put_le32(p + 0xE0, 0x200);
        put_le32(p + 0xE4, hdr2 - 0xE0);
        p[0xE8] = static_cast<uint8_t>(n[2]);
        put_le32(p + 0xF4, static_cast<uint32_t>(n[5]));
        uint32_t len2 = static_cast<uint32_t>(size - hdr2 - 0x60 - 32 - 36);
        put_le32(p + hdr2, len2);
        put_le32(p + hdr2 + 4, 0xFFFFFFFFu);
        memset(p + size - 36, 0x87, 36);
      } else if (cmd == "info" && n.size() >= 5) {
        info.loaded = static_cast<uint8_t>(n[0]);  // info LOADED START1 START2 VALID1 VALID2
        info.start[1] = static_cast<uint32_t>(n[1]);
        info.start[2] = static_cast<uint32_t>(n[2]);
        info.valid[1] = n[3] != 0;
        info.valid[2] = n[4] != 0;
      } else if (cmd == "cfg" && n.size() >= 4) {
        // cfg K START1 START2 SLOTLEN [WINDOW_END]; the window end comes from the profile unless given
        const Profile *profile = profile_by_name(argv[2]);
        if (profile == nullptr)
          return 2;
        cfg.max_failed = static_cast<uint8_t>(n[0]);
        cfg.start[1] = static_cast<uint32_t>(n[1]);
        cfg.start[2] = static_cast<uint32_t>(n[2]);
        cfg.slot_len = static_cast<uint32_t>(n[3]);
        cfg.window_end = n.size() >= 5 ? static_cast<uint32_t>(n[4]) : profile->flash_window_end;
      } else if (cmd == "snap") {
        flash.snap = flash.mem;
      } else if (cmd == "cut" && n.size() >= 1) {
        flash.cut_at = flash.ops + static_cast<long>(n[0]);
      } else if (cmd == "boot") {
        flash.dead = false;  // power is back
        guard = std::make_unique<BootGuard>(flash, cfg, info);
        GuardState s = guard->run();
        printf("boot %s %s unconfirmed=%u\n", STATES[static_cast<int>(s)], WHYS[static_cast<int>(guard->why())],
               static_cast<unsigned>(guard->unconfirmed_boots()));
      } else if (cmd == "confirm") {
        bool ok = guard != nullptr && guard->confirm();
        printf("confirm %d %s\n", ok, guard ? STATES[static_cast<int>(guard->state())] : "NOT_RUN");
      } else if (cmd == "rollback") {
        bool ok = guard != nullptr && guard->rollback_now();
        printf("rollback %d %s %s\n", ok, guard ? STATES[static_cast<int>(guard->state())] : "NOT_RUN",
               guard ? WHYS[static_cast<int>(guard->why())] : "NONE");
      } else if (cmd == "load" && n.size() >= 1) {
        // load OFFSET PATH: copy a real binary image into fake flash at OFFSET
        std::istringstream lw(line);
        std::string tmp_cmd, tmp_off, path;
        lw >> tmp_cmd >> tmp_off >> path;
        FILE *fp = fopen(path.c_str(), "rb");
        if (!fp)
          return 3;
        fseek(fp, 0, SEEK_END);
        long sz = ftell(fp);
        fseek(fp, 0, SEEK_SET);
        if (sz <= 0 || n[0] + static_cast<size_t>(sz) > flash.mem.size()) {
          fclose(fp);
          return 3;
        }
        size_t got = fread(flash.mem.data() + n[0], 1, static_cast<size_t>(sz), fp);
        fclose(fp);
        if (got != static_cast<size_t>(sz))
          return 3;
      } else if (cmd == "byte" && n.size() >= 1) {
        printf("byte %02X\n", flash.mem[n[0]]);
      } else if (cmd == "changed") {
        // Coalesced ranges that differ from the snapshot: "changed START END" (END exclusive).
        size_t i = 0;
        while (i < flash.mem.size()) {
          if (flash.mem[i] == flash.snap[i]) {
            i++;
            continue;
          }
          size_t j = i;
          while (j < flash.mem.size() && flash.mem[j] != flash.snap[j])
            j++;
          printf("changed 0x%zX 0x%zX\n", i, j);
          i = j;
        }
        printf("violations %d\n", flash.violations);
      } else if (cmd == "preserve" && n.size() >= 2) {
        // preserve LOADED_SLOT SERIAL_SWITCH
        bool ok = BootGuard::should_preserve_fallback(flash, cfg, static_cast<uint8_t>(n[0]), n[1] != 0);
        printf("preserve %d\n", ok ? 1 : 0);
      } else if (cmd == "text") {
        char text[96];
        if (guard)
          guard->describe(text, sizeof(text));
        else
          snprintf(text, sizeof(text), "none");
        printf("text %s\n", text);
      }
    }
  } else if (mode == "gradframe" && argc >= 3) {
    uint8_t out[20];
    build_gradient_frame(atoi(argv[2]) != 0, out);
    print_hex(out, 20);
    printf("\n");
  } else if (mode == "statejson") {
    LightState st;
    st.valid = true;
    st.on = true;
    st.brightness = 75;
    st.r = 12;
    st.g = 34;
    st.b = 56;
    st.kelvin = 2700;
    st.mode = 4;
    bool patched = argc >= 3 && atoi(argv[2]) != 0;
    uint8_t caps = argc >= 4 ? static_cast<uint8_t>(atoi(argv[3])) : 0;
    uint8_t px = argc >= 5 ? static_cast<uint8_t>(atoi(argv[4])) : 0;
    Zones z;
    if (argc >= 6 && atoi(argv[5]) != 0) {
      z.valid = true;
      z.master = true;
      z.ripple = true;
      z.side = false;
      z.bottom = true;
      z.ripple_kelvin = 2700;
      z.ripple_speed = 50;
      z.bottom_kelvin = 4000;
      z.bottom_brightness = 70;
    }
    MotorState m;
    if (argc >= 7 && atoi(argv[6]) != 0) {
      m.valid = true;
      m.mode = 3;
      m.freq_hz = 90;
      m.osc_period_s = 12;
      m.dir = 1;
    }
    uint8_t budget = argc >= 8 ? static_cast<uint8_t>(atoi(argv[7])) : 0;
    char jbuf[640];
    format_state_json(jbuf, sizeof(jbuf), st, "uwEAsgAI", patched, caps, px, &z, &m, budget);
    printf("%s\n", jbuf);
  } else if (mode == "statemax") {
    // The longest state_json each case can produce, with the largest pt blob the firmware keeps.
    const std::vector<uint8_t> blob(128, 0xFF);
    const std::string pt = base64_encode(blob.data(), blob.size());
    LightState st;
    st.valid = true;
    st.on = true;
    st.brightness = 100;
    st.r = st.g = st.b = 255;
    st.kelvin = 9000;
    st.mode = 255;
    Zones z;
    z.valid = z.master = z.ripple = z.side = z.bottom = true;
    z.ripple_kelvin = z.bottom_kelvin = 6500;
    z.ripple_speed = z.bottom_brightness = 100;
    MotorState m;
    m.valid = true;
    m.mode = 3;
    m.freq_hz = 180;
    m.osc_period_s = 60;
    m.dir = 2;
    char jbuf[640];
    format_state_json(jbuf, sizeof(jbuf), st, pt, true, 127, 9, &z, &m, 150);  // Uplighter in use
    printf("%s\n", jbuf);
    st.kelvin = 65535;
    st.brightness = 255;
    z.ripple_kelvin = z.bottom_kelvin = 65535;
    z.ripple_speed = z.bottom_brightness = 255;
    m.mode = m.freq_hz = m.osc_period_s = m.dir = 255;
    format_state_json(jbuf, sizeof(jbuf), st, pt, true, 255, 255, &z, &m, 150);  // every field at its limit
    printf("%s\n", jbuf);
    format_state_json(jbuf, sizeof(jbuf), st, pt, true, 255, 132);  // Lyra
    printf("%s\n", jbuf);
    z = Zones();
    z.valid = true;
    m = MotorState();
    m.valid = true;
    m.osc_period_s = 6;
    format_state_json(jbuf, sizeof(jbuf), st, pt, true, 127, 9, &z, &m, 100);  // everything off
    printf("%s\n", jbuf);
  } else if (mode == "ptburst") {
    // One frame per argument, appended as one burst.
    std::string burst;
    for (int i = 2; i < argc; i++) {
      std::vector<uint8_t> raw = from_hex(argv[i]);
      append_pt_reply(burst, format_pt_reply_b64(raw.data(), raw.size()));
      printf("%s\n", burst.c_str());
    }
  } else if (mode == "ptreply" && argc >= 3) {
    std::vector<uint8_t> raw = from_hex(argv[2]);
    std::string s = format_pt_reply_b64(raw.data(), raw.size());
    printf("%s\n", s.c_str());
  } else if (mode == "h6072patch") {
    // Scripted harness for H6072 Patch 2: 404-byte E0 builder/planner, 1..132-pixel Razer upsampler,
    // E5 RF remote decoder, and E4 BaudManager state machine.
    PatchGate gate;
    H6072StreamPlanner hplan;
    BaudManager baud;
    uint32_t now = 0;
    uint32_t rf_seq = 0;
    bool ready = true;
    static const char *const SUBMIT[] = {"ACCEPTED", "NOT_PATCHED", "NOT_READY"};
    static const char *const BSTATE[] = {"BASE", "SWITCHING_UP", "FAST", "SWITCHING_DOWN"};
    static const char *const BACT[] = {"NONE", "SEND_E4", "SEND_KEEPALIVE", "APPLY_BAUD"};
    std::istringstream lines(input);
    std::string line;
    while (std::getline(lines, line)) {
      std::istringstream words(line);
      std::string cmd;
      words >> cmd;
      if (cmd.empty())
        continue;
      if (cmd == "t") {
        words >> now;
      } else if (cmd == "restart") {
        gate.restart(now);
      } else if (cmd == "probe") {
        gate.probe_due(now);
      } else if (cmd == "e3") {
        std::string hex;
        words >> hex;
        auto b = from_hex(hex);
        printf("e3 %s\n", gate.on_probe_reply(b.data(), b.size()) ? "accepted" : "refused");
      } else if (cmd == "ready") {
        int r = 1;
        words >> r;
        ready = r != 0;
      } else if (cmd == "lease") {
        unsigned l = 300;
        words >> l;
        hplan.set_lease(static_cast<uint16_t>(l));
      } else if (cmd == "baudrate") {
        uint32_t br = 115200;
        words >> br;
        hplan.set_min_interval_ms(H6072StreamPlanner::min_interval_for_baud(br));
      } else if (cmd == "build_solid") {
        unsigned r = 0, g = 0, b = 0, ww = 0, cw = 0, seq = 0, lease = 300;
        words >> r >> g >> b >> ww >> cw >> seq >> lease;
        H6072StreamFrame f;
        for (size_t i = 0; i < H6072_NUM_PIXELS; i++) {
          f.pixels[i * 3] = static_cast<uint8_t>(r);
          f.pixels[i * 3 + 1] = static_cast<uint8_t>(g);
          f.pixels[i * 3 + 2] = static_cast<uint8_t>(b);
        }
        f.ww = static_cast<uint16_t>(ww);
        f.cw = static_cast<uint16_t>(cw);
        std::vector<uint8_t> out;
        if (build_h6072_stream_payload(gate, f, static_cast<uint16_t>(seq), static_cast<uint16_t>(lease), out)) {
          printf("e0 ");
          print_hex(out.data(), out.size());
          printf("\n");
        } else {
          printf("e0 refused\n");
        }
      } else if (cmd == "submit_solid") {
        unsigned r = 0, g = 0, b = 0, ww = 0, cw = 0, lease_ov = 0;
        words >> r >> g >> b >> ww >> cw >> lease_ov;
        H6072StreamFrame f;
        for (size_t i = 0; i < H6072_NUM_PIXELS; i++) {
          f.pixels[i * 3] = static_cast<uint8_t>(r);
          f.pixels[i * 3 + 1] = static_cast<uint8_t>(g);
          f.pixels[i * 3 + 2] = static_cast<uint8_t>(b);
        }
        f.ww = static_cast<uint16_t>(ww);
        f.cw = static_cast<uint16_t>(cw);
        printf("submit %s\n",
               SUBMIT[static_cast<int>(hplan.submit(gate, ready, f, static_cast<uint16_t>(lease_ov)))]);
      } else if (cmd == "razer") {
        std::string hex;
        words >> hex;
        auto pkt = from_hex(hex);
        H6072StreamFrame f;
        if (!razer_to_h6072_stream(pkt.data(), pkt.size(), f)) {
          printf("razer invalid\n");
        } else {
          printf("pixels ");
          print_hex(f.pixels, sizeof(f.pixels));
          printf("\n");
          printf("submit %s\n", SUBMIT[static_cast<int>(hplan.submit(gate, ready, f))]);
        }
      } else if (cmd == "stop") {
        hplan.stop();
      } else if (cmd == "released") {
        hplan.on_controller_released();
      } else if (cmd == "active") {
        hplan.expire(now);
        printf("active %d\n", hplan.active_or_pending() ? 1 : 0);
      } else if (cmd == "poll") {
        std::vector<uint8_t> out;
        if (hplan.poll(gate, now, out)) {
          printf("e0 ");
          print_hex(out.data(), out.size());
          printf("\n");
        } else {
          printf("e0 none\n");
        }
      } else if (cmd == "e5") {
        std::string hex;
        words >> hex;
        auto b = from_hex(hex);
        RfKeyEvent ev;
        if (decode_rf_key(gate, b.data(), b.size(), rf_seq, ev)) {
          char jbuf[96];
          format_rf_event_json(jbuf, sizeof(jbuf), ev);
          printf("rf %s\n", jbuf);
        } else {
          printf("rf refused\n");
        }
      } else if (cmd == "bcfg") {
        uint32_t fb = 0;
        words >> fb;
        baud.configure(fb);
      } else if (cmd == "bpoll") {
        int want = 0;
        words >> want;
        std::vector<uint8_t> tx;
        auto act = baud.poll(gate, now, want != 0, tx);
        printf("bpoll %s %s %u", BACT[static_cast<int>(act)], BSTATE[static_cast<int>(baud.state())],
               baud.current_baud());
        if (!tx.empty()) {
          printf(" ");
          print_hex(tx.data(), tx.size());
        }
        printf("\n");
      } else if (cmd == "bsent") {
        baud.on_e4_tx_sent(now);
      } else if (cmd == "brx") {
        baud.on_rx(now);
      } else if (cmd == "be4") {
        std::string hex;
        words >> hex;
        auto b = from_hex(hex);
        uint32_t apply = 0;
        bool ok = baud.on_reply(gate, b.data(), b.size(), now, apply);
        printf("be4 %s %s apply=%u cur=%u\n", ok ? "handled" : "ignored", BSTATE[static_cast<int>(baud.state())],
               apply, baud.current_baud());
      } else if (cmd == "bforce") {
        bool need = baud.force_base(now);
        printf("bforce apply=%d cur=%u\n", need ? 1 : 0, baud.current_baud());
      }
    }
  } else if (mode == "h60b0patch") {
    // Scripted harness for H60B0 Patch 2: 35-byte E0 V2 builder/planner (with 24 W cap + opt-in
    // E7 100..150% budget), 1..9-point Razer mapping, E6 ripple motor control, and 2-byte E5 buttons.
    PatchGate gate;
    StreamPlanner planner;
    uint32_t now = 0;
    uint32_t btn_seq = 0;
    bool ready = true;
    static const char *const SUBMIT[] = {"ACCEPTED", "NOT_PATCHED", "NOT_READY"};
    std::istringstream lines(input);
    std::string line;
    while (std::getline(lines, line)) {
      std::istringstream words(line);
      std::string cmd;
      words >> cmd;
      if (cmd.empty())
        continue;
      if (cmd == "t") {
        words >> now;
      } else if (cmd == "restart") {
        gate.restart(now);
      } else if (cmd == "reset") {
        gate.reset();
        planner.reset();
      } else if (cmd == "probe") {
        gate.probe_due(now);
      } else if (cmd == "e3") {
        std::string hex;
        words >> hex;
        auto b = from_hex(hex);
        printf("e3 %s\n", gate.on_probe_reply(b.data(), b.size()) ? "accepted" : "refused");
      } else if (cmd == "ready") {
        int r = 1;
        words >> r;
        ready = r != 0;
      } else if (cmd == "lease") {
        unsigned l = 300;
        words >> l;
        planner.set_lease(static_cast<uint16_t>(l));
      } else if (cmd == "budget_set") {
        unsigned pct = 100;
        words >> pct;
        planner.set_power_budget_pct(static_cast<uint8_t>(pct));
      } else if (cmd == "build_v2") {
        unsigned rr = 0, rg = 0, rb = 0, rip_r = 0, rip_g = 0, rip_b = 0, rip_ww = 0, rip_cw = 0;
        unsigned bot_ww = 0, bot_cw = 0, seq = 0, lease = 300, budget = 100;
        words >> rr >> rg >> rb >> rip_r >> rip_g >> rip_b >> rip_ww >> rip_cw >> bot_ww >> bot_cw >> seq >> lease >>
            budget;
        H60B0StreamFrameV2 f;
        for (size_t i = 0; i < H60B0_NUM_PIXELS; i++) {
          f.ring[i * 3] = static_cast<uint8_t>(rr);
          f.ring[i * 3 + 1] = static_cast<uint8_t>(rg);
          f.ring[i * 3 + 2] = static_cast<uint8_t>(rb);
        }
        f.ripple_r = static_cast<uint8_t>(rip_r);
        f.ripple_g = static_cast<uint8_t>(rip_g);
        f.ripple_b = static_cast<uint8_t>(rip_b);
        f.ripple_ww = static_cast<uint8_t>(rip_ww);
        f.ripple_cw = static_cast<uint8_t>(rip_cw);
        f.bottom_ww = static_cast<uint8_t>(bot_ww);
        f.bottom_cw = static_cast<uint8_t>(bot_cw);
        std::vector<uint8_t> out;
        if (build_h60b0_stream_v2_payload(gate, f, static_cast<uint16_t>(seq), static_cast<uint16_t>(lease), out,
                                          static_cast<uint8_t>(budget))) {
          printf("e0 ");
          print_hex(out.data(), out.size());
          printf("\n");
        } else {
          printf("e0 refused\n");
        }
      } else if (cmd == "submit_v2") {
        unsigned rr = 0, rg = 0, rb = 0, rip_r = 0, rip_g = 0, rip_b = 0, rip_ww = 0, rip_cw = 0;
        unsigned bot_ww = 0, bot_cw = 0, lease_ov = 0;
        words >> rr >> rg >> rb >> rip_r >> rip_g >> rip_b >> rip_ww >> rip_cw >> bot_ww >> bot_cw >> lease_ov;
        H60B0StreamFrameV2 f;
        for (size_t i = 0; i < H60B0_NUM_PIXELS; i++) {
          f.ring[i * 3] = static_cast<uint8_t>(rr);
          f.ring[i * 3 + 1] = static_cast<uint8_t>(rg);
          f.ring[i * 3 + 2] = static_cast<uint8_t>(rb);
        }
        f.ripple_r = static_cast<uint8_t>(rip_r);
        f.ripple_g = static_cast<uint8_t>(rip_g);
        f.ripple_b = static_cast<uint8_t>(rip_b);
        f.ripple_ww = static_cast<uint8_t>(rip_ww);
        f.ripple_cw = static_cast<uint8_t>(rip_cw);
        f.bottom_ww = static_cast<uint8_t>(bot_ww);
        f.bottom_cw = static_cast<uint8_t>(bot_cw);
        printf("submit %s\n",
               SUBMIT[static_cast<int>(planner.submit_v2(gate, ready, f, static_cast<uint16_t>(lease_ov)))]);
      } else if (cmd == "submit_legacy") {
        std::string hex;
        words >> hex;
        auto b = from_hex(hex);
        StreamFrame f;
        if (b.size() == 28) {
          memcpy(f.ring, b.data(), 24);
          f.ripple_a = b[24];
          f.ripple_b = b[25];
          f.warm = b[26];
          f.cold = b[27];
          printf("submit %s\n", SUBMIT[static_cast<int>(planner.submit(gate, ready, f))]);
        } else {
          printf("submit invalid\n");
        }
      } else if (cmd == "razer_v2") {
        std::string hex;
        words >> hex;
        auto pkt = from_hex(hex);
        H60B0StreamFrameV2 f;
        if (!razer_to_h60b0_stream_v2(pkt.data(), pkt.size(), PROFILE_H60B0, f)) {
          printf("razer invalid\n");
        } else {
          printf("v2 ");
          print_hex(f.ring, sizeof(f.ring));
          printf(" %02X%02X%02X\n", f.ripple_r, f.ripple_g, f.ripple_b);
          printf("submit %s\n", SUBMIT[static_cast<int>(planner.submit_v2(gate, ready, f))]);
        }
      } else if (cmd == "stop") {
        planner.stop();
      } else if (cmd == "active") {
        planner.expire(now);
        printf("active %d\n", planner.active_or_pending() ? 1 : 0);
      } else if (cmd == "poll") {
        std::vector<uint8_t> out;
        if (planner.poll(gate, now, out)) {
          printf("e0 ");
          print_hex(out.data(), out.size());
          printf("\n");
        } else {
          printf("e0 none\n");
        }
      } else if (cmd == "motor_build") {
        int32_t m = 0, hz = 0, osc = 0;
        words >> m >> hz >> osc;
        std::vector<uint8_t> out;
        if (build_motor_payload(gate, m, hz, osc, out)) {
          printf("e6 ");
          print_hex(out.data(), out.size());
          printf("\n");
        } else {
          printf("e6 refused\n");
        }
      } else if (cmd == "motor_rx") {
        std::string hex;
        words >> hex;
        auto b = from_hex(hex);
        MotorState m;
        if (decode_motor_reply(gate, b.data(), b.size(), m))
          printf("motor %u %u %u %u\n", m.mode, m.freq_hz, m.osc_period_s, m.dir);
        else
          printf("motor refused\n");
      } else if (cmd == "budget_build") {
        int32_t pct = 0;
        words >> pct;
        std::vector<uint8_t> out;
        if (build_power_budget_payload(gate, pct, out)) {
          printf("e7 ");
          print_hex(out.data(), out.size());
          printf("\n");
        } else {
          printf("e7 refused\n");
        }
      } else if (cmd == "budget_rx") {
        std::string hex;
        words >> hex;
        auto b = from_hex(hex);
        uint8_t pct = 0;
        if (decode_power_budget_reply(gate, b.data(), b.size(), pct)) {
          planner.set_power_budget_pct(pct);
          printf("budget %u\n", pct);
        } else {
          printf("budget refused\n");
        }
      } else if (cmd == "btn_e5") {
        std::string hex;
        words >> hex;
        auto b = from_hex(hex);
        ButtonEvent ev;
        if (decode_button_event(gate, b.data(), b.size(), btn_seq, ev)) {
          char jbuf[128];
          format_button_event_json(jbuf, sizeof(jbuf), ev);
          printf("btn %s\n", jbuf);
        } else {
          printf("btn refused\n");
        }
      }
    }
  } else if (mode == "ddp" && argc >= 3) {
    // Scripted harness for DDP v1 receiver and H6072/H60B0/Razer conversion helpers.
    const Profile *profile = profile_by_name(argv[2]);
    if (profile == nullptr)
      return 2;
    DdpReceiver ddp(profile);
    std::istringstream lines(input);
    std::string line;
    while (std::getline(lines, line)) {
      std::istringstream words(line);
      std::string cmd;
      words >> cmd;
      if (cmd.empty())
        continue;
      if (cmd == "pkt") {
        std::string hex;
        words >> hex;
        auto raw = from_hex(hex);
        std::vector<uint8_t> reply;
        auto res = ddp.feed(raw.data(), raw.size(), reply);
        switch (res) {
          case DdpReceiver::Result::INVALID:
            printf("res INVALID\n");
            break;
          case DdpReceiver::Result::NONE:
            printf("res NONE\n");
            break;
          case DdpReceiver::Result::BUFFERED:
            printf("res BUFFERED len=%zu\n", ddp.frame_len());
            break;
          case DdpReceiver::Result::PUSH:
            printf("res PUSH len=%zu ", ddp.frame_len());
            print_hex(ddp.frame_data(), ddp.frame_len());
            printf("\n");
            break;
          case DdpReceiver::Result::QUERY_REPLY:
            printf("res QUERY ");
            print_hex(reply.data(), reply.size());
            printf("\n");
            break;
        }
      } else if (cmd == "h6072") {
        int rev = 1;
        unsigned lease = 300;
        words >> rev >> lease;
        H6072StreamFrame f;
        if (ddp_to_h6072_stream(ddp.frame_data(), ddp.frame_len(), rev != 0, static_cast<uint16_t>(lease), f)) {
          printf("h6072 %u %u ", static_cast<unsigned>(f.ww), static_cast<unsigned>(f.cw));
          print_hex(f.pixels, sizeof(f.pixels));
          printf("\n");
        } else {
          printf("h6072 invalid\n");
        }
      } else if (cmd == "h60b0") {
        unsigned lease = 300;
        words >> lease;
        H60B0StreamFrameV2 f;
        if (ddp_to_h60b0_stream_v2(ddp.frame_data(), ddp.frame_len(), static_cast<uint16_t>(lease), f)) {
          printf("h60b0 ");
          print_hex(f.ring, sizeof(f.ring));
          printf(" %02X%02X%02X %u %u %u %u\n", f.ripple_r, f.ripple_g, f.ripple_b, f.ripple_ww, f.ripple_cw,
                 f.bottom_ww, f.bottom_cw);
        } else {
          printf("h60b0 invalid\n");
        }
      } else if (cmd == "razer") {
        int rev = 0;
        words >> rev;
        std::vector<uint8_t> pkt;
        if (ddp_to_razer_b0(ddp.frame_data(), ddp.frame_len(), *profile, rev != 0, pkt)) {
          bool ok = razer_packet_ok(pkt.data(), pkt.size(), profile->razer_max_points);
          printf("razer ok=%d ", ok ? 1 : 0);
          print_hex(pkt.data(), pkt.size());
          printf("\n");
        } else {
          printf("razer invalid\n");
        }
      } else if (cmd == "stats") {
        printf("stats rx=%u push=%u bad=%u query=%u\n", ddp.rx, ddp.push, ddp.bad, ddp.query);
      } else if (cmd == "reset") {
        ddp.reset();
      }
    }
  } else {
    return 2;
  }
  return 0;
}
