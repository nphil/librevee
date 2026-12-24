"""Host tests for the portable core of the lamp firmware (components/librevee_lamp/lamp_core.h), H6072 and H60B0.

The same header the lamp firmware compiles is built for the host and driven with frames the
Python integration really produces, so the UART framing and the LAN translation cannot drift
from ``custom_components/librevee``.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from custom_components.librevee import frames, lan

ROOT = Path(__file__).resolve().parent.parent
COMPONENT = ROOT / "components" / "librevee_lamp"
DRIVER = ROOT / "tests" / "firmware" / "sim_lamp_core.cpp"

REJECT_VALUE = 2
REJECT_COLOR = 3
REJECT_FRAMES = 4
REJECT_RAZER = 5


def _compiler() -> list[str] | None:
    for name in ("g++", "clang++"):
        if shutil.which(name):
            return [name]
    if shutil.which("zig"):
        return ["zig", "c++"]
    return None


def uart_frame(cmd: int, payload: bytes = b"") -> bytes:
    body = b"\x55\x01" + len(payload).to_bytes(4, "little") + bytes([cmd]) + payload
    return body + bytes([sum(body) & 0xFF])


@pytest.fixture(scope="module")
def core(tmp_path_factory: pytest.TempPathFactory):
    compiler = _compiler()
    if compiler is None:
        pytest.skip("no C++ compiler (g++, clang++ or zig) available")
    binary = tmp_path_factory.mktemp("lamp_core") / "sim_lamp_core"
    build = subprocess.run(
        [*compiler, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", f"-I{COMPONENT}", str(DRIVER), "-o", str(binary)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert build.returncode == 0, build.stderr

    def run(mode: str, stdin: str = "", *args: str) -> list[str]:
        out = subprocess.run(
            [str(binary), mode, *args], input=stdin, capture_output=True, text=True, check=True, timeout=10
        )
        return out.stdout.splitlines()

    return run


def parse(core, data: bytes) -> tuple[list[tuple[int, bytes]], list[int]]:
    lines = core("frames", data.hex())
    found = []
    for line in lines:
        parts = line.split()
        if parts[0] == "frame":
            found.append((int(parts[1], 16), bytes.fromhex(parts[2]) if len(parts) > 2 else b""))
    stats = [int(x) for x in lines[-1].split()[1:]]
    return found, stats


def lan_write(core, message: dict) -> list[str]:
    return core("lan", json.dumps(message))


def test_build_matches_reference(core) -> None:
    for cmd, payload in ((0x81, b""), (0x86, b"\x01"), (0xA8, bytes(range(36)))):
        assert bytes.fromhex(core("build", "", f"{cmd:02X}", payload.hex())[0]) == uart_frame(cmd, payload)


def test_parser_splits_garbage_and_bad_frames(core) -> None:
    good1 = uart_frame(0xC1, bytes(range(13)))
    good2 = uart_frame(0xCE)
    bad_sum = bytearray(uart_frame(0xC2, b"\x01\x32"))
    bad_sum[-1] ^= 0x01
    huge = b"\x55\x01" + (1016).to_bytes(4, "little") + b"\xC1"  # refused before any payload is read
    stream = b"\x00\xff" + good1 + bytes(bad_sum) + huge + good2
    found, (ok, bad_len, bad_sum_n, _timeouts, junk) = parse(core, stream)
    assert found == [(0xC1, bytes(range(13))), (0xCE, b"")]
    assert (ok, bad_len, bad_sum_n) == (2, 1, 1)
    assert junk >= 2


def test_parser_finds_frame_inside_corrupt_candidate(core) -> None:
    # A start marker whose length field claims 5 bytes, but a real frame begins right inside it.
    inner = uart_frame(0xCE)
    stream = b"\x55\x01\x05\x00\x00\x00\xC1" + inner
    found, _ = parse(core, stream)
    assert found == [(0xCE, b"")]


def test_parser_drops_stalled_partial_frame(core) -> None:
    line = core("stall")[0].split()
    assert line == ["timeouts", "1", "next_frame", "1", "cmd", "CE"]


def test_identity_and_state_decoding(core) -> None:
    ident = b"AABBCCDDEEFF0011" + bytes(4) + b"H6072\0\0\0" + b"2.04.10\0" + b"3.02.00\0"
    assert core("identity", ident.hex())[0] == "device AA:BB:CC:DD:EE:FF:00:11 H6072 3.02.00 2.04.10"
    assert core("identity", ident[:30].hex())[0] == "invalid"
    assert core("identity", (b'AA"BB' + ident[5:]).hex())[0] == "invalid"  # quote would break the JSON reply

    state = bytes([13, 1, 1, 80, 0x00, 0x01, 0x00, 0x02, 255, 10, 20, 0x0B, 0xB8])
    assert core("state", state.hex())[0] == "on 80 255 10 20 3000"
    assert core("state", bytes([13, 1, 1, 101, *state[4:]]).hex())[0] == "invalid"  # brightness out of range
    assert core("state", bytes([20, *state[1:]]).hex())[0] == "invalid"  # header longer than the frame


def test_lan_turn_and_brightness(core) -> None:
    assert lan_write(core, lan.msg_turn(True)) == ["frame 86 01"]
    assert lan_write(core, lan.msg_turn(False)) == ["frame 86 00"]
    assert lan_write(core, lan.msg_brightness(55)) == ["frame 87 37"]
    assert lan_write(core, lan.message("turn", {"value": 2})) == [f"reject {REJECT_VALUE}"]
    assert lan_write(core, lan.message("turn", {"value": "1"})) == [f"reject {REJECT_VALUE}"]
    assert lan_write(core, lan.message("brightness", {"value": 0})) == [f"reject {REJECT_VALUE}"]
    assert lan_write(core, lan.message("brightness", {"value": 101})) == [f"reject {REJECT_VALUE}"]
    assert lan_write(core, lan.message("brightness", {"value": 5.5})) == [f"reject {REJECT_VALUE}"]


def test_lan_colorwc(core) -> None:
    assert lan_write(core, lan.msg_color((255, 128, 0), None)) == ["frame 88 FF80000000"]
    assert lan_write(core, lan.msg_color((0, 0, 0), 4000)) == ["frame 88 0000000FA0"]
    both = lan.message("colorwc", {"color": {"r": 1, "g": 2, "b": 3}, "colorTemInKelvin": 3000})
    assert lan_write(core, both) == [f"reject {REJECT_COLOR}"]
    assert lan_write(core, lan.message("colorwc", {"color": {"r": 0, "g": 0, "b": 0}, "colorTemInKelvin": 0})) == [
        f"reject {REJECT_COLOR}"
    ]
    assert lan_write(core, lan.message("colorwc", {"color": {"r": 256, "g": 0, "b": 0}, "colorTemInKelvin": 0})) == [
        f"reject {REJECT_COLOR}"
    ]
    assert lan_write(core, lan.msg_color((0, 0, 0), 1500)) == [f"reject {REJECT_COLOR}"]


def test_lan_ptreal_uses_the_integrations_own_frames(core) -> None:
    batch = [frames.master_brightness(40), frames.zone_power(2, True), frames.select_scene(5)]
    assert lan_write(core, lan.msg_ptreal(batch)) == ["frame 83 " + b"".join(batch).hex().upper()]

    bad_xor = bytearray(batch[0])
    bad_xor[-1] ^= 0xFF
    assert lan_write(core, lan.msg_ptreal([bytes(bad_xor)])) == [f"reject {REJECT_FRAMES}"]
    # A 20-byte frame of a family the LAN boundary does not forward.
    other = frames.xor_frame(bytes([0x35, 0x01]) + bytes(17))
    assert lan_write(core, lan.msg_ptreal([other])) == [f"reject {REJECT_FRAMES}"]
    short = base64.b64encode(batch[0][:19]).decode()
    assert lan_write(core, lan.message("ptReal", {"command": [short]})) == [f"reject {REJECT_FRAMES}"]
    assert lan_write(core, lan.message("ptReal", {"command": []})) == [f"reject {REJECT_FRAMES}"]


def test_lan_razer_packets(core) -> None:
    def packet(op: int, data: bytes) -> bytes:
        body = b"\xBB" + len(data).to_bytes(2, "big") + bytes([op]) + data
        x = 0
        for b in body:
            x ^= b
        return body + bytes([x])

    exit_packet = packet(0xB1, b"\x00")
    assert exit_packet == bytes.fromhex("BB000 1B1000B".replace(" ", ""))
    ok = lan.message("razer", {"pt": base64.b64encode(exit_packet).decode()})
    assert lan_write(core, ok) == ["frame 30 " + exit_packet.hex().upper()]
    tampered = bytearray(exit_packet)
    tampered[-1] ^= 1
    assert lan_write(core, lan.message("razer", {"pt": base64.b64encode(bytes(tampered)).decode()})) == [
        f"reject {REJECT_RAZER}"
    ]
    unknown_op = packet(0xB7, b"\x00")
    assert lan_write(core, lan.message("razer", {"pt": base64.b64encode(unknown_op).decode()})) == [
        f"reject {REJECT_RAZER}"
    ]


def test_lan_rejects_malformed_documents(core) -> None:
    good = json.dumps(lan.msg_turn(True))
    for text in (
        good[:-1],  # truncated
        good + "x",  # trailing garbage
        '{"msg":{"cmd":"turn","cmd":"turn","data":{"value":1}}}',  # duplicate cmd
        '{"msg":{"cmd":"turn","data":{"value":1,"value":0}}}',  # duplicate value
        '{"msg":{"cmd":"turn","data":5}}',  # data is not an object
        '{"msg":{"cmd":"turn","data":{"value":01}}}',  # leading zero
        '{"msg":{"cmd":"turn","data":{"value":1}}}' + " " * 1100,  # over the datagram limit
        "[" * 20 + "]" * 20,  # too deep
        "",
    ):
        assert core("lan", text) == ["reject MALFORMED"], text
    # Unknown extra keys are ignored.
    assert core("lan", '{"msg":{"cmd":"turn","data":{"value":1,"extra":{"a":[1,2]}}}}') == ["frame 86 01"]


# ---------------------------------------------------------------------------------------------
# H60B0 profile and the patched-controller E-commands
# ---------------------------------------------------------------------------------------------

PATCHED_E3 = "020207E803"  # protocol 2, patch 2, capabilities 7 (stream, microphone, effect gate), lease cap 1000 ms


def razer_b0(colors: list[tuple[int, int, int]], gradient: int = 0) -> bytes:
    return razer_packet(0xB0, bytes([gradient, len(colors)]) + b"".join(bytes(c) for c in colors))


def razer_packet(op: int, data: bytes) -> bytes:
    body = b"\xBB" + len(data).to_bytes(2, "big") + bytes([op]) + data
    x = 0
    for b in body:
        x ^= b
    return body + bytes([x])


def razer_message(packet: bytes) -> dict:
    return lan.message("razer", {"pt": base64.b64encode(packet).decode()})


def script(core, model: str, *lines: str) -> list[str]:
    return core("script", "\n".join(lines) + "\n", model)


def test_h60b0_profile_limits(core) -> None:
    def write(msg, model):
        return core("lan", json.dumps(msg), model)

    # White range: 2000-9000 K on the H6072, 2700-6500 K on the H60B0.
    assert write(lan.msg_color((0, 0, 0), 2700), "h60b0") == ["frame 88 0000000A8C"]
    assert write(lan.msg_color((0, 0, 0), 6500), "h60b0") == ["frame 88 0000001964"]
    assert write(lan.msg_color((0, 0, 0), 2000), "h60b0") == [f"reject {REJECT_COLOR}"]
    assert write(lan.msg_color((0, 0, 0), 9000), "h60b0") == [f"reject {REJECT_COLOR}"]
    assert write(lan.msg_color((0, 0, 0), 2000), "h6072") == ["frame 88 00000007D0"]
    assert write(lan.msg_color((0, 0, 0), 9000), "h6072") == ["frame 88 0000002328"]

    # Razer colour points: at most 9 on the H60B0, 16 on the H6072.
    nine = [(i, i, i) for i in range(9)]
    sixteen = [(i, i, i) for i in range(16)]
    assert write(razer_message(razer_b0(nine)), "h60b0") == ["frame 30 " + razer_b0(nine).hex().upper()]
    assert write(razer_message(razer_b0(nine + [(1, 1, 1)])), "h60b0") == [f"reject {REJECT_RAZER}"]
    assert write(razer_message(razer_b0(sixteen)), "h6072") == ["frame 30 " + razer_b0(sixteen).hex().upper()]
    assert write(razer_message(razer_b0(sixteen + [(1, 1, 1)])), "h6072") == [f"reject {REJECT_RAZER}"]


def test_razer_packets_are_checked_per_operation(core) -> None:
    def write(packet: bytes):
        return core("lan", json.dumps(razer_message(packet)), "h60b0")

    assert write(razer_b0([(1, 2, 3)], gradient=1))[0].startswith("frame 30")
    assert write(razer_b0([(1, 2, 3)], gradient=2)) == [f"reject {REJECT_RAZER}"]  # gradient flag is 0 or 1
    assert write(razer_packet(0xB0, bytes([0, 0]))) == [f"reject {REJECT_RAZER}"]  # no colour point
    assert write(razer_packet(0xB0, bytes([0, 2, 1, 2, 3]))) == [f"reject {REJECT_RAZER}"]  # count > data
    assert write(razer_packet(0xB0, bytes([0, 1, 1, 2, 3, 9]))) == [f"reject {REJECT_RAZER}"]  # data > count
    assert write(razer_packet(0xB1, b"\x01"))[0].startswith("frame 30")
    assert write(razer_packet(0xB1, b"\x02")) == [f"reject {REJECT_RAZER}"]
    assert write(razer_packet(0xB1, b"")) == [f"reject {REJECT_RAZER}"]
    assert write(razer_packet(0xB3, b"\x00"))[0].startswith("frame 30")
    assert write(razer_packet(0xB3, b"\x01")) == [f"reject {REJECT_RAZER}"]


def zone_report(master: bool, ripple: bool, side: bool, bottom: bool, tail_first: bool = False) -> str:
    header = bytes([13, 1, 1, 80, 0, 1, 0, 2, 255, 10, 20, 0x0B, 0xB8])
    flags = (master << 7) | (ripple << 6) | (side << 5) | (bottom << 4)
    zones = frames.xor_frame(bytes([0xAA, 0x42, flags, 0x0A, 0x8C, 50, 0x0F, 0xA0, 70]))
    other = frames.xor_frame(bytes([0xAA, 0x01, 1, 2, 3]))
    return (header + (zones + other if tail_first else other + zones)).hex()


def test_h60b0_zone_report_decoding(core) -> None:
    assert core("zones", zone_report(True, True, False, True)) == ["zones 1 1 0 1 2700 50 4000 70"]
    assert core("zones", zone_report(True, False, True, False, tail_first=True)) == ["zones 1 0 1 0 2700 50 4000 70"]
    # No AA 42 record, a record with a bad XOR, or a header longer than the payload: no zone data.
    header = bytes([13, 1, 1, 80, 0, 1, 0, 2, 255, 10, 20, 0x0B, 0xB8])
    assert core("zones", header.hex()) == ["none"]
    bad = bytearray(bytes.fromhex(zone_report(True, True, True, False)))
    bad[-1] ^= 1
    assert core("zones", bad.hex()) == ["none"]
    assert core("zones", bytes([40]).hex() + zone_report(True, True, True, False)[2:]) == ["none"]


def test_zone_rule_matches_the_integration(core) -> None:
    from custom_components.librevee.models import ZONE_IDS, ZONE_ON_TURNS_OFF, ZONES

    names = list(ZONES)  # ripple, side, bottom
    assert names == ["ripple", "side", "bottom"]
    for start in range(8):
        lit = {name: bool(start >> i & 1) for i, name in enumerate(names)}
        if all(lit.values()):
            continue  # the lamp never reports all three
        for name in names:
            for on in (True, False):
                expect = dict(lit)
                expect[name] = on
                if on and all(expect.values()):
                    expect[ZONE_ON_TURNS_OFF[name]] = False
                rsb = "".join("1" if lit[n] else "0" for n in names)
                got = core("zonerule", "", rsb, str(ZONE_IDS[name]), "1" if on else "0")[0]
                assert got == "".join("1" if expect[n] else "0" for n in names), (rsb, name, on)

    for name in names:
        for on in (True, False):
            assert core("zoneframe", "", str(ZONE_IDS[name]), "1" if on else "0") == [frames.zone_power(ZONE_IDS[name], on).hex().upper()]
    assert core("zoneframe", "", "4", "1") == ["invalid"]
    assert core("zoneframe", "", "0", "1") == ["invalid"]


def handshake(core, model: str, identity_at: int, state_at: int, end: int) -> list[tuple[int, str]]:
    rows = [line.split() for line in core("handshake", "", model, str(identity_at), str(state_at), str(end))]
    return [(int(t), action) for t, action in rows]


def test_boot_order_per_profile(core) -> None:
    # Lyra: versions at 1 s, identity from 2 s every 2 s, state only once the identity is known.
    silent = handshake(core, "h6072", -1, -1, 9000)
    assert silent[:3] == [(1000, "VERSIONS"), (2000, "IDENTITY"), (4000, "IDENTITY")]
    assert {a for _, a in silent} == {"VERSIONS", "IDENTITY"}
    answered = handshake(core, "h6072", 1500, -1, 4000)
    assert answered[:2] == [(1000, "VERSIONS"), (1500, "STATE")]
    assert all(a in ("VERSIONS", "STATE") for _, a in answered)

    # Uplighter: versions at 1 s, state from 2 s, one B3 query after the first state request,
    # identity from 3 s. The first request does not wait for the identity.
    uplighter = handshake(core, "h60b0", -1, -1, 5000)
    assert uplighter[:4] == [(1000, "VERSIONS"), (2000, "STATE"), (2010, "STATE_QUERY"), (3000, "STATE")]
    assert sum(a == "STATE_QUERY" for _, a in handshake(core, "h60b0", -1, -1, 70000)) == 1
    assert (3010, "IDENTITY") in uplighter
    # Once both are answered the lamp is left alone.
    quiet = handshake(core, "h60b0", 100, 300, 70000)
    assert quiet == [(1000, "VERSIONS")]


def test_e3_gates_every_e_command(core) -> None:
    frame = "10" * 24 + "01020304"
    # Nothing is probed until the link-up edge restarts the gate; a stock controller never answers.
    out = script(core, "h60b0", "t 0", "probe", "frame " + frame, "micwant 1", "micpoll", "poll")
    assert out == ["probe none", "submit NOT_PATCHED", "e2 none", "e0 none"]

    out = script(core, "h60b0", "restart", "t 0", "probe", "t 1000", "probe", "t 3000", "probe", "t 4999", "probe", "state")
    assert out == ["probe due", "probe due", "probe due", "probe none", "state probing"]
    out = script(
        core, "h60b0", "restart", "t 0", "probe", "t 1000", "probe", "t 3000", "probe", "t 5000", "probe", "state",
        "frame " + frame, "poll", "micwant 1", "micpoll", "t 9000", "probe",
    )
    assert out == [
        "probe due", "probe due", "probe due", "probe none", "state stock",
        "submit NOT_PATCHED", "e0 none", "e2 none", "probe none",
    ]

    # Replies that do not prove a patched controller are refused: protocol 1, lease 0, wrong length
    # (including 6 bytes with num_pixels == 0 or 7 bytes), and one that was never asked for.
    for reply in (
        "010201E803",
        "020200 0000".replace(" ", ""),
        "0202",
        "02020700",
        "0202 07E8 03 00".replace(" ", ""),
        "02031FE8038400",
    ):
        out = script(core, "h60b0", "restart", "t 0", "probe", "e3 " + reply, "state", "frame " + frame, "poll")
        assert out == ["probe due", "e3 refused", "state probing", "submit NOT_PATCHED", "e0 none"], reply
    assert script(core, "h60b0", "e3 " + PATCHED_E3, "state") == ["e3 refused", "state unknown"]

    # 6-byte H6072 Patch 2 E3 reply (proto=2, patch_id=3, caps=0x1F, lease=1000, num_pixels=132).
    assert script(core, "h6072", "restart", "probe", "e3 02031FE80384", "state", "pixels") == [
        "probe due", "e3 accepted", "state patched", "pixels 132",
    ]
    assert script(core, "h60b0", "restart", "probe", "e3 " + PATCHED_E3, "pixels") == [
        "probe due", "e3 accepted", "pixels 0",
    ]

    # A reset (link lost, identity conflict) forgets the answer and everything it enabled.
    out = script(
        core, "h60b0", "restart", "probe", "e3 " + PATCHED_E3, "frame " + frame, "reset", "frame " + frame, "state"
    )
    assert out == ["probe due", "e3 accepted", "submit ACCEPTED", "submit NOT_PATCHED", "state unknown"]


def test_stream_frames_pacing_lease_and_stop(core) -> None:
    frame = "10" * 24 + "01020304"
    up = ["restart", "probe", "e3 " + PATCHED_E3, "t 1000"]

    # Payload: seq u16 LE, lease u16 LE (300 ms), ring 24 bytes, ripple A/B, warm, cold.
    out = script(core, "h60b0", *up, "frame " + frame, "poll")
    assert out[-1] == "e0 0000" + "2C01" + "10" * 24 + "01020304"

    # Max 50 frames/s: nothing inside 20 ms, the latest frame wins, the sequence counts frames sent.
    newer = "20" * 24 + "05060708"
    out = script(
        core, "h60b0", *up, "frame " + frame, "poll", "t 1010", "frame " + newer, "poll", "t 1020", "poll", "poll"
    )
    first = "e0 0000" + "2C01" + "10" * 24 + "01020304"
    second = "e0 0100" + "2C01" + "20" * 24 + "05060708"
    assert out[2:] == ["submit ACCEPTED", first, "submit ACCEPTED", "e0 none", second, "e0 none"]

    # A stream that stops leaves exactly one lease-0 frame so the lamp returns to its own effect.
    out = script(core, "h60b0", *up, "frame " + frame, "poll", "t 1100", "stop", "poll", "t 1200", "poll", "poll")
    assert out[2:] == ["submit ACCEPTED", first, "e0 0100" + "0000" + "00" * 28, "e0 none", "e0 none"]
    # No frame at all was sent after a stop with nothing streamed.
    assert script(core, "h60b0", *up, "stop", "poll")[2:] == ["e0 none"]

    # The lamp being off or not yet read (not ready) refuses frames; the planner holds nothing.
    out = script(core, "h60b0", *up, "ready 0", "frame " + frame, "poll")
    assert out[2:] == ["submit NOT_READY", "e0 none"]

    # A short lease from the config, never above the controller's cap (1000 ms in the E3 reply).
    out = script(core, "h60b0", *up, "lease 50", "frame " + frame, "poll")
    assert out[-1].startswith("e0 00003200")
    out = script(core, "h60b0", *up, "lease 5000", "frame " + frame, "poll")
    assert out[-1].startswith("e0 0000E803")


def test_razer_packets_become_ring_frames(core) -> None:
    def ring(packet: bytes, model: str = "h60b0") -> str:
        out = script(core, model, "restart", "probe", "e3 " + PATCHED_E3, "razer " + packet.hex())
        return out[-2].removeprefix("ring ") if out[-1].startswith("submit") else out[-1]

    colors = [(10 * i + 1, 10 * i + 2, 10 * i + 3) for i in range(9)]
    eight = "".join(f"{r:02X}{g:02X}{b:02X}" for r, g, b in colors[:8])
    assert ring(razer_b0(colors[:8])) == eight
    assert ring(razer_b0(colors)) == eight  # a 9th point has no pixel
    # Fewer points are stepped, or blended with the gradient flag; ripple and white stay off.
    assert ring(razer_b0(colors[:2])) == "".join(f"{r:02X}{g:02X}{b:02X}" for r, g, b in [colors[0]] * 4 + [colors[1]] * 4)
    assert ring(razer_b0([(1, 2, 3)])) == "010203" * 8
    blended = ring(razer_b0(colors[:2], gradient=1))
    assert blended.startswith("010203") and blended.endswith("0B0C0D") and len(blended) == 48
    assert blended != ring(razer_b0(colors[:2]))
    # Exit and the other operations do not make ring frames.
    assert ring(razer_packet(0xB1, b"\x00")) == "razer invalid"
    assert ring(razer_b0(colors + colors)) == "razer invalid"
    # A controller that never answered E3 still refuses the converted frame.
    out = script(core, "h60b0", "razer " + razer_b0(colors[:8]).hex())
    assert out[-1] == "submit NOT_PATCHED"


def test_microphone_is_gated_and_switch_driven(core) -> None:
    up = ["restart", "probe", "e3 " + PATCHED_E3]
    # Nothing is asked until the switch wants it; then E2 {1}, retried every 2 s until answered.
    assert script(core, "h60b0", *up, "t 100", "micpoll") == ["probe due", "e3 accepted", "e2 none"]
    out = script(core, "h60b0", *up, "micwant 1", "t 100", "micpoll", "t 600", "micpoll", "t 2200", "micpoll")
    assert out[2:] == ["e2 01", "e2 none", "e2 01"]
    # Reports are taken only from a patched controller while the switch wants them; level, beat and
    # peak parse, a beat above 1 or a short report is refused.
    out = script(core, "h60b0", *up, "micwant 1", "micpoll", "e1 0A0105", "e2 0105", "e1 FF0000", "e1 0A0205", "e1 0A01")
    assert out[2:] == ["e2 01", "e1 10 1 5", "e2 reply accepted confirmed 1", "e1 255 0 0", "e1 refused", "e1 refused"]
    assert script(core, "h60b0", *up, "e1 0A0105")[-1] == "e1 refused"  # nobody asked for reports
    # The switch off again: stop asking and drop reports.
    out = script(core, "h60b0", *up, "micwant 1", "micpoll", "e2 0105", "micwant 0", "micpoll", "e2 0005", "e1 0A0105")
    assert out[-1] == "e1 refused"
    # A stock controller: no E2 ever, no E1 ever.
    out = script(
        core, "h60b0", "restart", "t 0", "probe", "t 1000", "probe", "t 3000", "probe", "t 5000", "probe", "state",
        "micwant 1", "micpoll", "e1 0A0105", "e2 0105",
    )
    assert out[3:] == ["probe none", "state stock", "e2 none", "e1 refused", "e2 reply refused confirmed 0"]
    # Gives up after five unanswered tries rather than asking forever.
    asks = ["t %d\nmicpoll" % (t * 2100) for t in range(1, 12)]
    out = script(core, "h60b0", *up, "micwant 1", *"\n".join(asks).split("\n"))
    assert out[2:].count("e2 01") == 5
    assert script(core, "h60b0", *up, "micwant 1", "t 100000", "gaveup")[-1].startswith("gaveup")


def mic_run(core, model: str, *steps: tuple[int, str]) -> list[str]:
    """Each step is (ms, command); the output is what the steps after the handshake printed."""
    lines = ["restart", "probe", "e3 " + PATCHED_E3]
    for at, command in steps:
        lines += [f"t {at}", command]
    return script(core, model, *lines)[2:]


def test_microphone_rearms_when_reports_stop(core) -> None:
    on = [(1000, "micwant 1"), (1000, "micpoll"), (1010, "e2 0105"), (1100, "e1 0A0105")]
    # Reports arrive: nothing is sent. Silence of 2.5 s: off, then on again as soon as off is answered.
    out = mic_run(core, "h60b0", *on, (3500, "micpoll"), (3700, "micpoll"), (3720, "e2 0005"), (3720, "micpoll"),
                  (3740, "e2 0105"), (3800, "e1 0A0105"), (5000, "micpoll"))
    assert out[3:] == ["e2 none", "e2 00", "e2 reply accepted confirmed 0", "e2 01", "e2 reply accepted confirmed 1",
                       "e1 10 1 5", "e2 none"]
    # A controller that stays silent is asked less and less often: after the first re-arm at 3.6 s the
    # next ones come 5, 10 and 20 s apart, never a steady stream.
    steps = list(on)
    for at in range(1200, 60000, 100):
        steps += [(at, "micpoll"), (at, "gaveup")]
    out = mic_run(core, "h60b0", *steps)
    polls = [line for line in out[3:] if line.startswith("e2 ")]
    assert polls == ["e2 00" if at in (3600, 8600, 18600, 38600) else "e2 none" for at in range(1200, 60000, 100)]
    assert "gaveup 1" not in out  # silence alone never switches the user's choice off


def test_microphone_yields_to_built_in_music_modes(core) -> None:
    # `AA 05 <mode>` after the 13-byte header of a state report; 0x13/0x16 are music on the H60B0,
    # 0x0F/0x16 on the H6072.
    header = bytes([13, 1, 1, 80, 0, 0, 0, 0, 255, 10, 20, 0x0B, 0xB8])
    report = lambda mode: (header + bytes([0xAA, 0x42]) + bytes(18) + bytes([0xAA, 0x05, mode]) + bytes(17)).hex()
    for model, music, other in (("h60b0", 0x13, 0x0F), ("h6072", 0x0F, 0x13)):
        out = script(core, model, "lampmode " + report(music), "lampmode " + report(0x16), "lampmode " + report(other),
                     "lampmode " + header.hex())
        assert out == [f"lampmode {music:02X} 1", "lampmode 16 1", f"lampmode {other:02X} 0", "lampmode none"]
        command = frames.xor_frame(bytes([0x33, 0x05, music, 0x01, 0x32]).ljust(19, b"\x00"))
        scene = frames.xor_frame(bytes([0x33, 0x05, 0x04, 0x01]).ljust(19, b"\x00"))
        assert script(core, model, "startsmusic " + (scene + command).hex(), "startsmusic " + scene.hex()) == [
            "startsmusic 1", "startsmusic 0"
        ]

    on = [(1000, "micwant 1"), (1000, "micpoll"), (1010, "e2 0105"), (1100, "e1 0A0105")]
    # Music starts: off once. No re-arming and no giving up while it runs; on again when it ends.
    out = mic_run(core, "h6072", *on, (2000, "music 1"), (2000, "micpoll"), (2010, "e2 0005"), (30000, "micpoll"),
                  (30000, "gaveup"), (31000, "music 0"), (31000, "micpoll"), (31010, "e2 0105"))
    assert out[3:] == ["e2 00", "e2 reply accepted confirmed 0", "e2 none", "gaveup 0", "e2 01",
                       "e2 reply accepted confirmed 1"]
    # The switch turned on while music already runs stays quiet until the music ends.
    out = mic_run(core, "h6072", (1000, "music 1"), (1000, "micwant 1"), (1000, "micpoll"), (9000, "music 0"),
                  (9000, "micpoll"))
    assert out == ["e2 none", "e2 01"]


def test_microphone_asks_for_the_state_it_is_not_told(core) -> None:
    # Only while the switch is on: every 2.5 s, and half a second after a mode command.
    out = mic_run(core, "h60b0", (10000, "query"), (10000, "micwant 1"), (10000, "query"), (11000, "query"),
                  (12500, "query"), (13000, "nudge"), (13200, "query"), (13500, "query"), (15000, "query"))
    assert out == ["query none", "query due", "query none", "query due", "query none", "query due", "query none"]


def test_a_queued_stream_frame_never_follows_the_off_report(core) -> None:
    leased = "01002C01" + "00" * 8
    release = "02000000" + "00" * 8
    out = script(core, "h60b0", "queue E0 " + leased, "queue 82 ", "queue E0 " + release, "drop")
    assert out == [f"drop {len(leased) // 2} 82: E0:{release}"]


# ---------------------------------------------------------------------------------------------
# Boot guard (components/librevee_lamp/lamp_core.h, class BootGuard) against a fake flash
# ---------------------------------------------------------------------------------------------

SECTOR = 0x1000
TYPE_OFFSET = 0xE8
LAYOUTS = {
    # flash size, slot 1, slot 2, slot length, end of the stock updater's write window (user data starts there)
    "h6072": dict(flash=0x200000, s=(0xC000, 0xEC000), slot=0xE0000, window=0x1CC000),
    "h60b0": dict(flash=0x400000, s=(0xC000, 0x1DC000), slot=0x1AC000, window=0x3AC000),
}


def guard_script(model: str, running: int = 2, k: int = 3, own_size: int = 0x8D000, other_valid: bool = True, other_key: int = 0x68) -> list[str]:
    """Flash with sentinel bytes in everything the guard must never touch, ESPHome in `running`, stock in the other slot."""
    lay = LAYOUTS[model]
    s1, s2 = lay["s"]
    own, other = lay["s"][running - 1], lay["s"][2 - running]
    lines = [f"flash {lay['flash']:#x}", f"fill 0 0x77 {s1:#x}", f"fill {lay['window']:#x} 0x5A {lay['flash'] - lay['window']:#x}"]
    gap = s2 - (s1 + lay["slot"])
    if gap > 0:
        lines.append(f"fill {s1 + lay['slot']:#x} 0x33 {gap:#x}")
    lines += [
        f"image {own:#x} {own_size:#x} 2 0x68 0x11 20700",
        f"image {other:#x} 0xBC000 {2 if other_valid else 0} {other_key:#x} 0x22 20602",
        f"info {running} {s1:#x} {s2:#x} 1 {1 if other_valid else 0}" if running == 1 else f"info {running} {s1:#x} {s2:#x} {1 if other_valid else 0} 1",
        f"cfg {k} {s1:#x} {s2:#x} {lay['slot']:#x}",
        "snap",
    ]
    return lines


def guard(core, model: str, lines: list[str]) -> list[str]:
    return core("guard", "\n".join(lines) + "\n", model)


def changed_ranges(out: list[str]) -> list[tuple[int, int]]:
    return [(int(a, 16), int(b, 16)) for tag, a, b in (line.split() for line in out if line.startswith("changed"))]


def allowed_ranges(model: str, running: int) -> list[tuple[int, int]]:
    lay = LAYOUTS[model]
    own = lay["s"][running - 1]
    end = own + lay["slot"]
    return [(end - SECTOR, end), (own + TYPE_OFFSET, own + TYPE_OFFSET + 1)]


def only_in(changed: list[tuple[int, int]], allowed: list[tuple[int, int]]) -> bool:
    return all(any(lo <= a and b <= hi for lo, hi in allowed) for a, b in changed)


def boots(out: list[str]) -> list[tuple[str, str, int]]:
    rows = [line.split() for line in out if line.startswith("boot")]
    return [(state, why, int(unconfirmed.split("=")[1])) for _, state, why, unconfirmed in rows]


@pytest.mark.parametrize("model,running", [("h6072", 2), ("h6072", 1), ("h60b0", 2), ("h60b0", 1)])
def test_guard_crash_loop_invalidates_only_its_own_header(core, model: str, running: int) -> None:
    lay = LAYOUTS[model]
    own = lay["s"][running - 1]
    other = lay["s"][2 - running]
    out = guard(core, model, guard_script(model, running, k=3) + ["boot", "text", "boot", "boot", "byte %#x" % (own + TYPE_OFFSET), "byte %#x" % (other + TYPE_OFFSET), "changed"])
    assert boots(out) == [("ARMED", "NONE", 1), ("ARMED", "NONE", 2), ("ROLLED_BACK", "NONE", 3)]
    assert "text armed: unconfirmed boot 1 of 3" in out
    assert [line for line in out if line.startswith("byte")] == ["byte 00", "byte 02"]  # ours cleared, stock untouched
    changed = changed_ranges(out)
    assert changed and only_in(changed, allowed_ranges(model, running))  # nothing else in the 2 or 4 MiB moved
    assert "violations 0" in out  # every write only cleared bits


def test_guard_confirm_restarts_the_count(core) -> None:
    out = guard(core, "h6072", guard_script("h6072", k=3) + ["boot", "boot", "confirm", "boot", "boot", "confirm", "boot", "text"])
    assert [b[2] for b in boots(out)] == [1, 2, 1, 2, 1]
    assert all(b[0] == "ARMED" for b in boots(out))
    assert [line for line in out if line.startswith("confirm")] == ["confirm 1 CONFIRMED"] * 2
    assert out[-1] == "text armed: unconfirmed boot 1 of 3"


def test_guard_new_image_starts_a_fresh_count(core) -> None:
    # Two unconfirmed boots, then a new image lands in the same slot (new signature, serial): its first boot counts 1.
    own = LAYOUTS["h6072"]["s"][1]
    out = guard(core, "h6072", guard_script("h6072", k=3) + ["boot", "boot", f"image {own:#x} 0x8D000 2 0x68 0x99 20701", "boot"])
    assert [b[2] for b in boots(out)] == [1, 2, 1]


def test_guard_ignores_stale_data_in_the_counter_sector(core) -> None:
    own = LAYOUTS["h6072"]["s"][1]
    counter = own + LAYOUTS["h6072"]["slot"] - SECTOR
    out = guard(core, "h6072", guard_script("h6072") + [f"fill {counter:#x} 0x11 {SECTOR:#x}", "boot", "boot"])
    assert [b[2] for b in boots(out)] == [1, 2]


@pytest.mark.parametrize("model", ["h6072", "h60b0"])
@pytest.mark.parametrize("stale", [False, True])
def test_guard_survives_power_loss_at_every_write(core, model: str, stale: bool) -> None:
    """Power fails during operation N of the first boot, for every N: no stray writes, and the loop still ends in a rollback."""
    k = 3
    own = LAYOUTS[model]["s"][1]
    counter = own + LAYOUTS[model]["slot"] - SECTOR
    for cut in range(1, 7):
        pre = [f"fill {counter:#x} 0x11 {SECTOR:#x}"] if stale else []
        out = guard(core, model, guard_script(model, k=k) + pre + [f"cut {cut}"] + ["boot"] * (k + 3) + ["changed"])
        rows = boots(out)
        rolled = [i for i, r in enumerate(rows) if r[0] == "ROLLED_BACK"]
        assert rolled, (cut, rows)
        assert k <= rolled[0] + 1 <= k + 2, (cut, rows)  # a torn boot may lose a count, never gain a rollback
        assert only_in(changed_ranges(out), allowed_ranges(model, 2)), cut
        assert "violations 0" in out, cut


def test_guard_header_write_cut_is_retried(core) -> None:
    # Power dies during the type-byte write itself: the byte is untouched and the next boot finishes the job.
    own = LAYOUTS["h6072"]["s"][1]
    out = guard(core, "h6072", guard_script("h6072", k=2) + ["boot", "cut 1", "boot", "byte %#x" % (own + TYPE_OFFSET), "boot", "byte %#x" % (own + TYPE_OFFSET)])
    rows = boots(out)
    assert rows[0][0] == "ARMED" and rows[1][0] == "ERROR"
    assert rows[2][0] == "ROLLED_BACK"
    assert [line for line in out if line.startswith("byte")] == ["byte 02", "byte 00"]


def test_guard_refuses_when_there_is_nothing_to_fall_back_to(core) -> None:
    # A LibreTiny OTA invalidated the old slot (type 0): another OTA would overwrite stock, so rolling back is impossible.
    out = guard(core, "h6072", guard_script("h6072", other_valid=False) + ["boot", "boot", "boot", "boot", "changed"])
    assert boots(out) == [("INERT", "NO_FALLBACK", 0)] * 4
    assert changed_ranges(out) == []
    # ROM says valid but the header carries a different key block: not the stock image we pair with.
    out = guard(core, "h6072", guard_script("h6072", other_key=0x01) + ["boot", "boot", "boot", "changed"])
    assert boots(out) == [("INERT", "NO_FALLBACK", 0)] * 3
    assert changed_ranges(out) == []


def test_guard_leaves_an_already_invalid_header_alone(core) -> None:
    own = LAYOUTS["h6072"]["s"][1]
    # The header byte is already 0 (for example after an earlier rollback) while the ROM table still says valid.
    out = guard(core, "h6072", guard_script("h6072") + [f"fill {own + TYPE_OFFSET:#x} 0 1", "snap", "boot", "boot", "changed"])
    assert boots(out) == [("INERT", "OWN_HEADER", 0)] * 2
    assert changed_ranges(out) == []
    # The ROM table itself says the running slot is invalid.
    lines = guard_script("h6072")
    out = guard(core, "h6072", lines[:-1] + ["info 2 0xC000 0xEC000 1 0", "snap", "boot", "changed"])
    assert boots(out) == [("INERT", "OWN_HEADER", 0)]
    assert changed_ranges(out) == []


@pytest.mark.parametrize(
    "model,extra,why",
    [
        # The ROM boot table disagrees with the configured offsets: our map of the flash is wrong.
        ("h60b0", ["info 2 0xC000 0x1E0000 1 1"], "GEOMETRY"),
        # A slot that runs past the stock updater's window would reach the Matter factory data at 0x3F8000.
        ("h60b0", ["cfg 3 0xC000 0x1DC000 0x1D4000"], "GEOMETRY"),
        # A slot that starts below the first application slot would reach the boot area and calibration.
        ("h60b0", ["info 2 0x8000 0x1DC000 1 1", "cfg 3 0x8000 0x1DC000 0x1AC000"], "GEOMETRY"),
        # Overlapping slots.
        ("h6072", ["info 2 0xC000 0x10C000 1 1", "cfg 3 0xC000 0x10C000 0xE0000"], "GEOMETRY"),
        # The running image fills its slot, so the last sector is image data, not free space.
        ("h6072", ["image 0xEC000 0xE0000 2 0x68 0x11 20700"], "IMAGE_LAYOUT"),
        # The running image ends inside the last sector of its slot: the counter would overwrite image data.
        ("h6072", ["image 0xEC000 0xDF800 2 0x68 0x11 20700"], "IMAGE_LAYOUT"),
        ("h60b0", ["image 0x1DC000 0x1AB800 2 0x68 0x11 20700"], "IMAGE_LAYOUT"),
        # A header chain that points outside the slot.
        ("h6072", ["fill 0xEC0E4 0xEE 4"], "IMAGE_LAYOUT"),
        # Bad option.
        ("h6072", ["cfg 1 0xC000 0xEC000 0xE0000"], "BAD_CONFIG"),
    ],
)
def test_guard_refuses_regions_it_does_not_own(core, model: str, extra: list[str], why: str) -> None:
    lines = guard_script(model, running=2)
    out = guard(core, model, lines[:-1] + extra + ["snap", "boot", "boot", "boot", "boot", "changed"])
    assert [b[:2] for b in boots(out)] == [("INERT", why)] * 4
    assert changed_ranges(out) == []  # not one byte written or erased


def test_guard_never_touches_h60b0_protected_flash(core) -> None:
    # Factory data, user records and low flash hold sentinels; a full crash loop to rollback leaves them intact.
    out = guard(core, "h60b0", guard_script("h60b0", running=2, k=4) + ["boot"] * 4 + ["changed"])
    assert boots(out)[-1][0] == "ROLLED_BACK"
    for a, b in changed_ranges(out):
        assert 0x1DC000 <= a and b <= 0x1DC000 + 0x1AC000  # inside the running slot, so below 0x3AC000 and clear of Matter data at 0x3F8000


def test_guard_log_wraps_without_forgetting_an_open_crash_loop(core) -> None:
    # 1020 healthy boots fill the log to the brink, then a crash loop straddles the erase: still 5 boots to rollback.
    healthy = ["boot", "confirm"] * 1020
    out = guard(core, "h6072", guard_script("h6072", k=5) + healthy + ["boot"] * 5)
    tail = boots(out)[-5:]
    assert [t[2] for t in tail] == [1, 2, 3, 4, 5]
    assert [t[0] for t in tail] == ["ARMED"] * 4 + ["ROLLED_BACK"]
    assert all(t[0] == "ARMED" for t in boots(out)[:-1])


def test_guard_explicit_rollback_now_clears_only_own_type_byte(core) -> None:
    own = LAYOUTS["h6072"]["s"][1]
    other = LAYOUTS["h6072"]["s"][0]
    # Works from both ARMED and CONFIRMED states, touching only own +0xE8 (after the boot log snapshot).
    for extra in (["boot", "snap", "rollback"], ["boot", "confirm", "snap", "rollback"]):
        out = guard(core, "h6072", guard_script("h6072", running=2, k=12) + extra + [f"byte {own + TYPE_OFFSET:#x}", "changed"])
        assert "rollback 1 ROLLED_BACK NONE" in out
        assert "byte 00" in out
        assert changed_ranges(out) == [(own + TYPE_OFFSET, own + TYPE_OFFSET + 1)]
    # Refuses if the guard was INERT (no fallback at boot).
    out = guard(core, "h6072", guard_script("h6072", running=2, k=12)[:-1] + ["info 2 0xC000 0xEC000 0 1", "snap", "boot", "rollback", "changed"])
    assert "rollback 0 INERT NO_FALLBACK" in out
    assert changed_ranges(out) == []
    # Re-verifies the fallback right before rollback: if the other slot was invalidated after boot, refuse!
    out = guard(
        core,
        "h6072",
        guard_script("h6072", running=2, k=12)
        + ["boot", "confirm", f"fill {other + TYPE_OFFSET:#x} 0 1", "snap", "rollback", f"byte {own + TYPE_OFFSET:#x}", "changed"],
    )
    assert "rollback 0 ERROR NO_FALLBACK" in out
    assert "byte 02" in out
    assert changed_ranges(out) == []


def test_guard_should_preserve_fallback_after_ota(core) -> None:
    s1, s2 = LAYOUTS["h6072"]["s"]
    # Simulate running slot 1 (serial 20700), OTA wrote slot 2 (serial 61690000), and lt_ota_switch(false)
    # just cleared slot 1's +0xE8 byte to 0x00.
    base = [
        "flash 0x200000",
        f"image {s1:#x} 0x80000 0x00 0x68 0x11 20700",
        f"image {s2:#x} 0x80000 0x02 0x68 0x22 61690000",
        f"cfg 12 {s1:#x} {s2:#x} 0xE0000",
    ]
    # Serial-selecting bootloader + strictly higher target serial + valid target -> allowed (1)
    assert "preserve 1" in guard(core, "h6072", base + ["preserve 1 1"])
    # Bit-flag bootloader -> refused (0)
    assert "preserve 0" in guard(core, "h6072", base + ["preserve 1 0"])
    # Equal or lower target serial -> refused (0)
    lower = [
        "flash 0x200000",
        f"image {s1:#x} 0x80000 0x00 0x68 0x11 61690000",
        f"image {s2:#x} 0x80000 0x02 0x68 0x22 61690000",
        f"cfg 12 {s1:#x} {s2:#x} 0xE0000",
        "preserve 1 1",
    ]
    assert "preserve 0" in guard(core, "h6072", lower)
    # Key mismatch -> refused (0)
    badkey = [
        "flash 0x200000",
        f"image {s1:#x} 0x80000 0x00 0x68 0x11 20700",
        f"image {s2:#x} 0x80000 0x02 0x99 0x22 61690000",
        f"cfg 12 {s1:#x} {s2:#x} 0xE0000",
        "preserve 1 1",
    ]
    assert "preserve 0" in guard(core, "h6072", badkey)
    # Target not valid (type != 0x02) -> refused (0)
    assert "preserve 0" in guard(core, "h6072", base + [f"fill {s2 + TYPE_OFFSET:#x} 0 1", "preserve 1 1"])
    # Current slot already valid (0x02) -> refused (0)
    assert "preserve 0" in guard(core, "h6072", base + [f"fill {s1 + TYPE_OFFSET:#x} 2 1", "preserve 1 1"])


def test_gradient_frame_state_json_and_pt_reply(core) -> None:
    import base64
    import json

    # Gradient frame matches custom_components/librevee/frames.py
    assert core("gradframe", "", "1") == [frames.gradient(True).hex().upper()]
    assert core("gradframe", "", "0") == [frames.gradient(False).hex().upper()]

    # Compact state JSON round-trips cleanly
    st = json.loads(core("statejson", "")[0])
    assert st == {"onOff": 1, "brightness": 75, "r": 12, "g": 34, "b": 56, "kelvin": 2700, "mode": 4, "pt": "uwEAsgAI"}

    # 0x63/0x64 multi-frame base64 reply encoder
    f1 = frames.gradient(True)
    f2 = frames.gradient(False)
    out = core("ptreply", "", (f1 + f2).hex())[0]
    assert out == base64.b64encode(f1).decode() + "," + base64.b64encode(f2).decode()
    # Non-multiple of 20 returns empty
    assert core("ptreply", "", "010203") == [""]

    # ESPHome sends only the newest of the replies that arrive together: each burst keeps them all.
    queries = [frames.gradient(bool(i % 2)) for i in range(10)]
    bursts = core("ptburst", "", *[frame.hex() for frame in queries])
    assert bursts[6].split(",") == [base64.b64encode(f).decode() for f in queries[:7]]
    assert bursts[9].split(",") == [base64.b64encode(f).decode() for f in queries[2:]]
    assert max(map(len, bursts)) <= 255

    # Patched state_json metadata (for EsphomeLampTransport immediate discovery)
    st_patched = json.loads(core("statejson", "", "1", "31", "132")[0])
    assert st_patched == {
        "onOff": 1,
        "brightness": 75,
        "r": 12,
        "g": 34,
        "b": 56,
        "kelvin": 2700,
        "mode": 4,
        "pt": "uwEAsgAI",
        "patched": 1,
        "patch_caps": 31,
        "num_pixels": 132,
    }


def test_state_json_fits_a_home_assistant_state(core) -> None:
    """Home Assistant rejects states over 255 characters; what is cut must not be what it reads."""
    import json

    out = core("statemax", "")
    assert all(len(line) <= 255 for line in out), [len(line) for line in out]
    busy, limit, lyra, idle = map(json.loads, out)
    zones = {
        "ripple": 1, "side": 1, "bottom": 1, "ripple_kelvin": 6500, "ripple_speed": 100,
        "bottom_kelvin": 6500, "bottom_brightness": 100,
    }
    assert busy == {
        "onOff": 1,
        "brightness": 100,
        "patched": 1,
        "patch_caps": 127,
        "zones": zones,
        "motor": {"mode": 3, "freq_hz": 180, "osc_period_s": 60},
        "power_budget": 150,
    }
    # Fields at their type limits: the patch keys (also in "Controller Patch") go, state stays.
    assert limit["zones"]["bottom_kelvin"] == 65535
    assert limit["motor"] == {"mode": 255, "freq_hz": 255, "osc_period_s": 255}
    assert limit["power_budget"] == 150
    # A lamp without zones keeps its colour and loses only the opaque blob.
    assert lyra == {
        "onOff": 1, "brightness": 255, "r": 255, "g": 255, "b": 255, "kelvin": 65535, "mode": 255,
        "patched": 1, "patch_caps": 255, "num_pixels": 132,
    }
    # All off and at rest: absent keys mean exactly these values to the integration.
    assert idle["zones"] == {} and idle["motor"] == {} and "power_budget" not in idle


# ---------------------------------------------------------------------------------------------
# H6072 Patch 2: 132-LED + dual-white E0, 1..132-pixel Razer upsampling, E5 RF push, E4 baud
# ---------------------------------------------------------------------------------------------

H6072_PATCHED_E3 = "02031FE80384"  # proto=2, patch_id=3, caps=0x1F, max_lease=1000, num_pixels=132


def h6072_script(core, *lines: str) -> list[str]:
    return core("h6072patch", "\n".join(lines) + "\n")


def test_h6072_e0_payload_layout_gating_and_psu_caps(core) -> None:
    import struct

    # Refused on unprobed / stock controller and on H60B0 (num_pixels == 0 != 132).
    assert h6072_script(core, "build_solid 10 20 30 100 200 7 300") == ["e0 refused"]
    assert h6072_script(core, "restart", "probe", "e3 " + PATCHED_E3, "build_solid 10 20 30 100 200 7 300")[-1] == "e0 refused"

    # Accepted on H6072 Patch 2: exact 404-byte layout [seq:u16LE, lease:u16LE, ww:u16LE, cw:u16LE, rgb[396]].
    out = h6072_script(core, "restart", "probe", "e3 " + H6072_PATCHED_E3, "build_solid 10 20 30 400 500 42 5000")
    assert out[0] == "e3 accepted"
    raw = bytes.fromhex(out[1].removeprefix("e0 "))
    assert len(raw) == 404
    seq, lease, ww, cw = struct.unpack_from("<HHHH", raw, 0)
    assert (seq, lease, ww, cw) == (42, 1000, 400, 500)  # lease clamped to max_lease_ms=1000
    assert raw[8:] == bytes([10, 20, 30]) * 132

    # Lease 0 produces a 404-byte stop frame with zeroed white & pixels.
    stop_raw = bytes.fromhex(
        h6072_script(core, "restart", "probe", "e3 " + H6072_PATCHED_E3, "build_solid 255 0 0 1000 1000 9 0")[-1].removeprefix("e0 ")
    )
    assert len(stop_raw) == 404
    assert struct.unpack_from("<HHHH", stop_raw, 0) == (9, 0, 0, 0)
    assert stop_raw[8:] == bytes(396)

    # Per-pixel RGB cap (<= 490): (255,255,255) sum 765 scales down to <= 490 per pixel.
    rgb_cap = bytes.fromhex(
        h6072_script(core, "restart", "probe", "e3 " + H6072_PATCHED_E3, "build_solid 255 255 255 0 0 1 300")[-1].removeprefix("e0 ")
    )
    assert rgb_cap[8] + rgb_cap[9] + rgb_cap[10] <= 490
    assert rgb_cap[8] == rgb_cap[9] == rgb_cap[10] == (255 * 490) // 765

    # White channel cap (<= 2399 each) and sum cap (<= 3118).
    w_cap = bytes.fromhex(
        h6072_script(core, "restart", "probe", "e3 " + H6072_PATCHED_E3, "build_solid 0 0 0 4000 4000 2 300")[-1].removeprefix("e0 ")
    )
    _, _, ww, cw = struct.unpack_from("<HHHH", w_cap, 0)
    assert ww <= 2399 and cw <= 2399 and ww + cw <= 3118 and ww == cw

    # Combined PSU cap (load_rgb + load_w <= 1024): full RGB + full dual-white scales both down proportionally.
    psu_cap = bytes.fromhex(
        h6072_script(core, "restart", "probe", "e3 " + H6072_PATCHED_E3, "build_solid 255 255 255 2399 2399 3 300")[-1].removeprefix("e0 ")
    )
    _, _, ww_p, cw_p = struct.unpack_from("<HHHH", psu_cap, 0)
    rgb_sum = sum(psu_cap[8:])
    load_rgb = (rgb_sum << 10) // (132 * 490)
    load_w = ((ww_p + cw_p) << 10) // 3118
    assert load_rgb + load_w <= 1024
    assert ww_p > 0 and rgb_sum > 0


def test_h6072_planner_pacing_and_stop(core) -> None:
    import struct

    up = ["restart", "probe", "e3 " + H6072_PATCHED_E3, "t 1000"]

    # Default 115200 baud pacing: 40 ms minimum interval (25 fps).
    out = h6072_script(
        core, *up,
        "submit_solid 10 0 0 0 0 0", "poll",
        "t 1020", "submit_solid 20 0 0 0 0 0", "poll",  # blocked (< 40 ms)
        "t 1039", "poll",                                # still blocked
        "t 1040", "poll",                                # emitted at 40 ms
    )
    assert out[1:] == [
        "submit ACCEPTED",
        out[2],
        "submit ACCEPTED",
        "e0 none",
        "e0 none",
        out[6],
    ]
    assert struct.unpack_from("<H", bytes.fromhex(out[2].removeprefix("e0 ")), 0)[0] == 0
    assert struct.unpack_from("<H", bytes.fromhex(out[6].removeprefix("e0 ")), 0)[0] == 1

    # Fast 460800 baud pacing: 20 ms minimum interval (50 fps).
    out_fast = h6072_script(
        core, *up, "baudrate 460800",
        "submit_solid 10 0 0 0 0 500", "poll",
        "t 1019", "submit_solid 30 0 0 0 0 500", "poll",
        "t 1020", "poll",
    )
    assert out_fast[4] == "e0 none"
    f2 = bytes.fromhex(out_fast[5].removeprefix("e0 "))
    assert struct.unpack_from("<HH", f2, 0) == (1, 500)

    # Stop emits one lease-0 frame, then nothing; on_controller_released skips spurious stop.
    out_stop = h6072_script(core, *up, "submit_solid 10 0 0 0 0 0", "poll", "t 1050", "stop", "poll", "t 1100", "poll")
    stop_frame = bytes.fromhex(out_stop[3].removeprefix("e0 "))
    assert struct.unpack_from("<HH", stop_frame, 0) == (1, 0)
    assert out_stop[4] == "e0 none"

    out_rel = h6072_script(core, *up, "submit_solid 10 0 0 0 0 0", "poll", "released", "t 1050", "stop", "poll")
    assert out_rel[-1] == "e0 none"


def test_stream_planners_forget_an_expired_lease(core) -> None:
    # A producer that vanishes without stop() (Home Assistant crash, Wi-Fi loss) must not keep the
    # stream "active": that would hold the UART at fast baud with keepalives forever. Once the last
    # frame's lease has run out the controller has dropped the stream, so the planner forgets it.
    h_up = ["restart", "probe", "e3 " + H6072_PATCHED_E3, "t 1000"]
    out = h6072_script(
        core, *h_up,
        "submit_solid 10 0 0 0 0 0", "poll", "active",  # default 300 ms lease just opened
        "t 1299", "active",                              # 1 ms before the lease runs out
        "t 1300", "active",                              # lease over
        "stop", "poll",                                  # nothing left to release
    )
    assert out[3:6] == ["active 1", "active 1", "active 0"]
    assert out[-1] == "e0 none"

    # A frame that is still waiting is never forgotten, however old the last lease is.
    out = h6072_script(
        core, *h_up,
        "submit_solid 10 0 0 0 0 0", "poll",
        "t 1010", "submit_solid 20 0 0 0 0 0",
        "t 1500", "active",
    )
    assert out[-1] == "active 1"

    b_up = ["restart", "probe", "e3 " + H60B0_PATCH2_E3, "t 1000"]
    out = h60b0_script(
        core, *b_up,
        "submit_v2 10 20 30 40 50 60 1 2 3 4 400", "poll", "active",  # per-frame 400 ms lease
        "t 1399", "active",
        "t 1400", "active",
    )
    assert out[-3:] == ["active 1", "active 1", "active 0"]


def test_h6072_razer_upsampling_and_lan_override(core) -> None:
    up = ["restart", "probe", "e3 " + H6072_PATCHED_E3]

    # 1 point fills all 132 pixels.
    out1 = h6072_script(core, *up, "razer " + razer_b0([(11, 22, 33)], gradient=0).hex())
    px1 = bytes.fromhex(out1[1].removeprefix("pixels "))
    assert len(px1) == 396 and px1 == bytes([11, 22, 33]) * 132

    # 2 points stepped (gradient=0): first 66 pixels color 0, last 66 pixels color 1.
    out2s = h6072_script(core, *up, "razer " + razer_b0([(0, 0, 0), (131, 200, 100)], gradient=0).hex())
    px2s = bytes.fromhex(out2s[1].removeprefix("pixels "))
    assert px2s[: 66 * 3] == bytes([0, 0, 0]) * 66
    assert px2s[66 * 3 :] == bytes([131, 200, 100]) * 66

    # 2 points blended (gradient=1): exact endpoints + monotonic smooth ramp across all 132 pixels.
    out2g = h6072_script(core, *up, "razer " + razer_b0([(0, 0, 0), (131, 0, 255)], gradient=1).hex())
    px2g = bytes.fromhex(out2g[1].removeprefix("pixels "))
    assert px2g[:3] == bytes([0, 0, 0])
    assert px2g[-3:] == bytes([131, 0, 255])
    # Red channel ramps 0..131 in exact 1-per-pixel steps.
    assert [px2g[i * 3] for i in range(132)] == list(range(132))

    # Full 132-point packet copies 1:1.
    pts132 = [(i, (i * 2) & 0xFF, 255 - i) for i in range(132)]
    pkt132 = razer_b0(pts132, gradient=1)
    out132 = h6072_script(core, *up, "razer " + pkt132.hex())
    px132 = bytes.fromhex(out132[1].removeprefix("pixels "))
    assert px132 == b"".join(bytes(c) for c in pts132)

    # LAN translate_write accepts 132-point B0 with razer_max_override=132 (patched), refuses without (stock).
    msg132 = json.dumps(razer_message(pkt132))
    assert core("lan", msg132, "h6072") == [f"reject {REJECT_RAZER}"]
    assert core("lan", msg132, "h6072", "132") == ["frame 30 " + pkt132.hex().upper()]

    # Non-B0 packets are rejected by razer_to_h6072_stream.
    assert h6072_script(core, *up, "razer " + razer_packet(0xB1, b"\x00").hex())[-1] == "razer invalid"


def test_h6072_e5_rf_key_decoding(core) -> None:
    # Refused on stock and on H60B0 (caps=0x07 lacks RF_PUSH bit 0x10).
    assert h6072_script(core, "e5 07") == ["rf refused"]
    assert h6072_script(core, "restart", "probe", "e3 " + PATCHED_E3, "e5 07")[-1] == "rf refused"

    # All 7 known keys + unknown hex + repeated presses increment seq monotonically.
    keys = [
        ("07", "power", 0x07),
        ("01", "brightness_up", 0x01),
        ("01", "brightness_up", 0x01),
        ("19", "brightness_down", 0x19),
        ("0F", "cooler", 0x0F),
        ("1A", "warmer", 0x1A),
        ("0C", "color_cycle", 0x0C),
        ("09", "music_cycle", 0x09),
        ("2A", "0x2A", 0x2A),
    ]
    cmds = ["restart", "probe", "e3 " + H6072_PATCHED_E3] + [f"e5 {hx}" for hx, _, _ in keys] + ["e5 00", "e5 0701"]
    out = h6072_script(core, *cmds)
    assert out[0] == "e3 accepted"
    for idx, (_, name, code) in enumerate(keys, start=1):
        ev = json.loads(out[idx].removeprefix("rf "))
        assert ev == {"key": name, "code": code, "seq": idx}
    assert out[-2:] == ["rf refused", "rf refused"]


def test_h6072_e4_baud_manager_state_machine(core) -> None:
    # Disabled (fast_baud=0) or stock/H60B0 (no BAUD_SWITCH cap) never sends E4.
    assert h6072_script(core, "restart", "probe", "e3 " + H6072_PATCHED_E3, "bcfg 0", "bpoll 1")[-1] == "bpoll NONE BASE 115200"
    assert h6072_script(core, "restart", "probe", "e3 " + PATCHED_E3, "bcfg 460800", "bpoll 1")[-1] == "bpoll NONE BASE 115200"

    # Happy path: switch up to 460800 (idx 0x0A), keepalive at +500 ms, idle drop back to 115200 (idx 0x08).
    up = ["restart", "probe", "e3 " + H6072_PATCHED_E3, "bcfg 460800", "t 1000"]
    out = h6072_script(
        core, *up,
        "bpoll 0",                  # idle -> stay BASE
        "bpoll 1",                  # stream starts -> SEND_E4 0A
        "bsent",
        "t 1010", "be4 0A",         # controller ACK -> FAST 460800
        "t 1400", "bpoll 1",        # active streaming, < 500 ms -> NONE
        "t 1510", "bpoll 1",        # +500 ms -> SEND_KEEPALIVE (E3)
        "t 1515", "brx",            # controller replied -> RX fresh
        "t 1700", "bpoll 0",        # stream stopped -> start idle timer
        "t 2199", "bpoll 0",        # < 500 ms idle -> stay FAST (and +500 ms keepalive fires)
        "t 2200", "bpoll 0",        # 500 ms idle -> SEND_E4 08
        "bsent",
        "t 2205", "be4 08",         # controller ACK -> BASE 115200
    )
    assert out[1:] == [
        "bpoll NONE BASE 115200",
        "bpoll SEND_E4 SWITCHING_UP 115200 0A",
        "be4 handled FAST apply=460800 cur=460800",
        "bpoll NONE FAST 460800",
        "bpoll SEND_KEEPALIVE FAST 460800",
        "bpoll NONE FAST 460800",
        "bpoll SEND_KEEPALIVE FAST 460800",
        "bpoll SEND_E4 SWITCHING_DOWN 460800 08",
        "be4 handled BASE apply=115200 cur=115200",
    ]

    # One missed keepalive reply survives cleanly: 500 ms keepalive interval fits 2 round-trips inside 1500 ms silence cap.
    out_drop1 = h6072_script(
        core, *up,
        "bpoll 1", "bsent", "t 1010", "be4 0A",
        "t 1510", "bpoll 1",        # 1st keepalive sent (imagine lost: no brx)
        "t 2010", "bpoll 1",        # 2nd keepalive sent at +1000 ms (still < 1500 ms silence)
        "t 2020", "brx",            # 2nd keepalive reply arrives -> RX liveness refreshed
        "t 2510", "bpoll 1",        # stays FAST (would have reverted at 2510 without 2nd keepalive!)
    )
    assert out_drop1[3:] == [
        "bpoll SEND_KEEPALIVE FAST 460800",
        "bpoll SEND_KEEPALIVE FAST 460800",
        "bpoll SEND_KEEPALIVE FAST 460800",
    ]

    # Silence fail-safe: in FAST with no RX for 1500 ms -> reverts locally to 115200 BEFORE controller's 2000 ms timeout.
    out_sil = h6072_script(
        core, *up,
        "bpoll 1", "bsent", "t 1010", "be4 0A",
        "t 2509", "bpoll 1",
        "t 2510", "bpoll 1",        # 1500 ms since last RX -> APPLY_BAUD 115200
        "t 3000", "bpoll 1",        # inside 5000 ms cooldown -> stays BASE
        "t 7510", "bpoll 1",        # after 5000 ms cooldown -> retries SEND_E4 0A
    )
    assert out_sil[3:] == [
        "bpoll SEND_KEEPALIVE FAST 460800",
        "bpoll APPLY_BAUD BASE 115200",
        "bpoll NONE BASE 115200",
        "bpoll SEND_E4 SWITCHING_UP 115200 0A",
    ]

    # E4 NACK (0xFF) or timeout (300 ms after tx) falls back to BASE with cooldown.
    out_nack = h6072_script(core, *up, "bpoll 1", "bsent", "t 1010", "be4 FF", "t 1100", "bpoll 1")
    assert out_nack[2:] == ["be4 handled BASE apply=0 cur=115200", "bpoll NONE BASE 115200"]

    out_tmo = h6072_script(core, *up, "bpoll 1", "bsent", "t 1300", "bpoll 1", "t 1400", "bpoll 1")
    assert out_tmo[2:] == ["bpoll NONE BASE 115200", "bpoll NONE BASE 115200"]

    # SWITCHING_DOWN ACK lost -> local revert after 200 ms.
    out_down_tmo = h6072_script(
        core, *up,
        "bpoll 1", "bsent", "t 1010", "be4 0A",
        "t 1100", "bpoll 0", "t 1600", "bpoll 0", "bsent",
        "t 1799", "bpoll 0",
        "t 1800", "bpoll 0",
    )
    assert out_down_tmo[-2:] == ["bpoll NONE SWITCHING_DOWN 460800", "bpoll APPLY_BAUD BASE 115200"]

    # Unsent E4 (!e4_sent_) queue-stall fallback timeout (500 ms) in SWITCHING_UP and SWITCHING_DOWN:
    # prevents any deadlock if E4 is ever dropped or delayed in the TX queue.
    out_up_unsent = h6072_script(
        core, *up,
        "bpoll 1",                  # SEND_E4 0A, no bsent!
        "t 1499", "bpoll 1",        # < 500 ms -> still SWITCHING_UP
        "t 1500", "bpoll 1",        # >= 500 ms -> aborts cleanly to BASE 115200 with cooldown
        "t 2000", "bpoll 1",        # still in cooldown -> stays BASE
    )
    assert out_up_unsent[1:] == [
        "bpoll SEND_E4 SWITCHING_UP 115200 0A",
        "bpoll NONE SWITCHING_UP 115200",
        "bpoll NONE BASE 115200",
        "bpoll NONE BASE 115200",
    ]

    out_down_unsent = h6072_script(
        core, *up,
        "bpoll 1", "bsent", "t 1010", "be4 0A",
        "t 1100", "bpoll 0",        # idle starts
        "t 1600", "bpoll 0",        # SEND_E4 08 (SWITCHING_DOWN), no bsent!
        "t 2099", "bpoll 0",        # < 500 ms -> still SWITCHING_DOWN at 460800
        "t 2100", "bpoll 0",        # >= 500 ms -> APPLY_BAUD reverts locally to BASE 115200!
    )
    assert out_down_unsent[-3:] == [
        "bpoll SEND_E4 SWITCHING_DOWN 460800 08",
        "bpoll NONE SWITCHING_DOWN 460800",
        "bpoll APPLY_BAUD BASE 115200",
    ]


# ---------------------------------------------------------------------------------------------
# H60B0 Patch 2: state_json zones/motor/power_budget, 35-byte E0 V2 + 24 W cap + E7 100..150%,
# 1..9-point Razer mapping, E6 ripple motor control, 2-byte E5 physical button events
# ---------------------------------------------------------------------------------------------

H60B0_PATCH2_E3 = "02047FE80308"  # proto=2, patch_id=4, caps=0x7F, max_lease=1000, num_pixels=8
H60B0_PATCH2_NO_E7_E3 = "02043FE80308"  # proto=2, patch_id=4, caps=0x3F (no E7 power_budget cap)


def h60b0_script(core, *lines: str) -> list[str]:
    return core("h60b0patch", "\n".join(lines) + "\n")


def test_h60b0_state_json_zones_motor_and_power_budget(core) -> None:
    # Stock H60B0 with live AA 42 zones (no patched/motor/power_budget keys).
    st_zones = json.loads(core("statejson", "", "0", "0", "0", "1", "0", "0")[0])
    assert st_zones == {
        "onOff": 1,
        "brightness": 75,
        "r": 12,
        "g": 34,
        "b": 56,
        "kelvin": 2700,
        "mode": 4,
        "pt": "uwEAsgAI",
        "zones": {
            "ripple": 1,
            "side": 0,
            "bottom": 1,
            "ripple_kelvin": 2700,
            "ripple_speed": 50,
            "bottom_kelvin": 4000,
            "bottom_brightness": 70,
        },
    }

    # Patched H60B0 with zones + E6 motor + E7 power_budget.
    st_full = json.loads(core("statejson", "", "1", "127", "8", "1", "1", "130")[0])
    # Too long for one state in full: what goes is what the integration never reads.
    assert st_full == {
        "onOff": 1,
        "brightness": 75,
        "patched": 1,
        "patch_caps": 127,
        "num_pixels": 8,
        "zones": {
            "ripple": 1,
            "bottom": 1,
            "ripple_kelvin": 2700,
            "ripple_speed": 50,
            "bottom_kelvin": 4000,
            "bottom_brightness": 70,
        },
        "motor": {"mode": 3, "freq_hz": 90, "osc_period_s": 12},
        "power_budget": 130,
    }


def test_h60b0_e0_v2_layout_24w_cap_and_legacy_compat(core) -> None:
    import struct

    # Refused on unprobed/stock, legacy patch_id=2, and H6072 (num_pixels=132).
    assert h60b0_script(core, "build_v2 10 20 30 40 50 60 70 80 90 100 1 300 100") == ["e0 refused"]
    assert h60b0_script(core, "restart", "probe", "e3 " + PATCHED_E3, "build_v2 10 20 30 40 50 60 70 80 90 100 1 300 100")[-1] == "e0 refused"
    assert h60b0_script(core, "restart", "probe", "e3 " + H6072_PATCHED_E3, "build_v2 10 20 30 40 50 60 70 80 90 100 1 300 100")[-1] == "e0 refused"

    # Accepted on H60B0 Patch 2: exact 35-byte layout
    # [seq:u16LE, lease:u16LE, ring[24], ripple_rgb[3], ripple_ww, ripple_cw, bottom_ww, bottom_cw].
    out = h60b0_script(
        core, "restart", "probe", "e3 " + H60B0_PATCH2_E3,
        "build_v2 10 20 30 15 25 35 40 45 50 60 42 5000 100",
    )
    assert out[0] == "e3 accepted"
    raw = bytes.fromhex(out[1].removeprefix("e0 "))
    assert len(raw) == 35
    seq, lease = struct.unpack_from("<HH", raw, 0)
    assert (seq, lease) == (42, 1000)  # lease clamped to max_lease_ms=1000
    assert raw[4:28] == bytes([10, 20, 30]) * 8
    assert tuple(raw[28:35]) == (15, 25, 35, 40, 45, 50, 60)

    # Lease 0 produces a 35-byte zeroed stop frame.
    stop_raw = bytes.fromhex(
        h60b0_script(
            core, "restart", "probe", "e3 " + H60B0_PATCH2_E3,
            "build_v2 255 255 255 255 255 255 200 200 200 200 9 0 100",
        )[-1].removeprefix("e0 ")
    )
    assert len(stop_raw) == 35
    assert struct.unpack_from("<HH", stop_raw, 0) == (9, 0)
    assert stop_raw[4:] == bytes(31)

    # White pair caps: ripple_ww+cw <= 255 and bottom_ww+cw <= 255 (ratio preserved).
    pair_raw = bytes.fromhex(
        h60b0_script(
            core, "restart", "probe", "e3 " + H60B0_PATCH2_E3,
            "build_v2 0 0 0 0 0 0 200 200 200 200 1 300 100",
        )[-1].removeprefix("e0 ")
    )
    assert pair_raw[31] + pair_raw[32] <= 255 and pair_raw[31] == pair_raw[32]
    assert pair_raw[33] + pair_raw[34] <= 255 and pair_raw[33] == pair_raw[34]

    # Per-zone hardware caps mirroring tools/controller_patch.py:
    # (a) ring pixel sum <= 150, (b) ripple RGB sum <= 204, (c) hybrid ripple RGB+W <= 512 units.
    ring_cap = bytes.fromhex(
        h60b0_script(
            core, "restart", "probe", "e3 " + H60B0_PATCH2_E3,
            "build_v2 255 255 255 0 0 0 0 0 0 0 1 300 100",
        )[-1].removeprefix("e0 ")
    )
    assert ring_cap[4] + ring_cap[5] + ring_cap[6] <= 150
    assert ring_cap[4:28] == bytes([50, 50, 50]) * 8  # (255*150)//765 == 50

    rip_cap = bytes.fromhex(
        h60b0_script(
            core, "restart", "probe", "e3 " + H60B0_PATCH2_E3,
            "build_v2 0 0 0 255 255 255 0 0 0 0 1 300 100",
        )[-1].removeprefix("e0 ")
    )
    assert sum(rip_cap[28:31]) <= 204 and tuple(rip_cap[28:31]) == (68, 68, 68)  # (255*204)//765 == 68

    rip_hyb = bytes.fromhex(
        h60b0_script(
            core, "restart", "probe", "e3 " + H60B0_PATCH2_E3,
            "build_v2 0 0 0 255 255 255 255 0 0 0 1 300 100",
        )[-1].removeprefix("e0 ")
    )
    w_rip_rgb = (sum(rip_hyb[28:31]) << 9) // 204
    w_rip_w = ((rip_hyb[31] + rip_hyb[32]) << 9) // 255
    assert w_rip_rgb + w_rip_w <= 512 and sum(rip_hyb[28:31]) > 0 and rip_hyb[31] > 0

    # Any 2 zones at 100% (512 + 512 = 1024 units) pass without whole-lamp PSU throttling at 100%:
    # (a) Ring 100% (50,50,50 x 8 = 512 units) + Bottom white 100% (255 = 512 units)
    p_rb = bytes.fromhex(
        h60b0_script(
            core, "restart", "probe", "e3 " + H60B0_PATCH2_E3,
            "build_v2 50 50 50 0 0 0 0 0 255 0 1 300 100",
        )[-1].removeprefix("e0 ")
    )
    assert p_rb[4:28] == bytes([50, 50, 50]) * 8 and p_rb[33] == 255

    # (b) Ripple RGB 100% (68,68,68 = 512 units) + Bottom white 100% (255 = 512 units)
    p_ripb = bytes.fromhex(
        h60b0_script(
            core, "restart", "probe", "e3 " + H60B0_PATCH2_E3,
            "build_v2 0 0 0 68 68 68 0 0 255 0 1 300 100",
        )[-1].removeprefix("e0 ")
    )
    assert tuple(p_ripb[28:31]) == (68, 68, 68) and p_ripb[33] == 255

    # Simultaneous 3-zone at 100% (512+512+512 = 1536 units) exceeds 100% (1024 units) -> scales to <= 1024.
    over3 = bytes.fromhex(
        h60b0_script(
            core, "restart", "probe", "e3 " + H60B0_PATCH2_E3,
            "build_v2 255 255 255 255 255 255 0 0 255 0 1 300 100",
        )[-1].removeprefix("e0 ")
    )
    assert 0 < over3[4] < 50 and 0 < over3[28] < 68 and 0 < over3[33] < 255
    load_100 = (
        (sum(over3[4:28]) << 9) // 1200
        + (sum(over3[28:31]) << 9) // 204
        + ((over3[31] + over3[32]) << 9) // 255
        + ((over3[33] + over3[34]) << 9) // 255
    )
    assert load_100 <= 1024

    # With opt-in E7 budget = 150% (caps=0x7F, psu_cap = (150<<10)//100 = 1536): 3-zone at 100%
    # passes at full per-zone ceilings (50, 68, 255), while per-zone caps STILL stay <= 100%!
    opt150 = bytes.fromhex(
        h60b0_script(
            core, "restart", "probe", "e3 " + H60B0_PATCH2_E3,
            "build_v2 255 255 255 255 255 255 0 0 200 200 1 300 150",
        )[-1].removeprefix("e0 ")
    )
    assert opt150[4:28] == bytes([50, 50, 50]) * 8
    assert tuple(opt150[28:31]) == (68, 68, 68)
    assert opt150[33] + opt150[34] <= 255

    # Without PATCH_CAP_POWER_BUDGET (caps=0x3F): passing budget=150 stays strictly capped at 100%.
    no_e7 = bytes.fromhex(
        h60b0_script(
            core, "restart", "probe", "e3 " + H60B0_PATCH2_NO_E7_E3,
            "build_v2 255 255 255 255 255 255 0 0 255 0 1 300 150",
        )[-1].removeprefix("e0 ")
    )
    assert no_e7 == over3

    # Planner emits 35-byte V2 frames + 35-byte stop on patch_id=4, and promotes legacy submit too.
    plan = h60b0_script(
        core, "restart", "probe", "e3 " + H60B0_PATCH2_E3, "t 1000",
        "submit_v2 10 20 30 40 50 60 1 2 3 4 500", "poll",
        "t 1020", "submit_legacy " + "30" * 24 + "05060708", "poll",
        "t 1040", "stop", "poll",
    )
    f1 = bytes.fromhex(plan[2].removeprefix("e0 "))
    f2 = bytes.fromhex(plan[4].removeprefix("e0 "))
    f_stop = bytes.fromhex(plan[5].removeprefix("e0 "))
    assert len(f1) == 35 and struct.unpack_from("<HH", f1, 0) == (0, 500)
    assert len(f2) == 35 and tuple(f2[28:35]) == (0, 0, 0, 5, 6, 7, 8)
    assert len(f_stop) == 35 and struct.unpack_from("<HH", f_stop, 0) == (2, 0) and f_stop[4:] == bytes(31)


def test_h60b0_razer_v2_maps_ninth_point_to_ripple_rgb(core) -> None:
    up = ["restart", "probe", "e3 " + H60B0_PATCH2_E3]
    colors = [(10 * i + 1, 10 * i + 2, 10 * i + 3) for i in range(9)]
    ring_hex = "".join(f"{r:02X}{g:02X}{b:02X}" for r, g, b in colors[:8])
    rip_hex = f"{colors[8][0]:02X}{colors[8][1]:02X}{colors[8][2]:02X}"

    # 9 points: 0..7 -> ring, 8 -> PC6 ripple RGB.
    # Use colors with r+g+b <= 150 per ring pixel and <= 204 for ripple so E0 passes unscaled.
    colors_small = [(i * 5 + 1, i * 5 + 2, i * 5 + 3) for i in range(9)]
    ring_hex_s = "".join(f"{r:02X}{g:02X}{b:02X}" for r, g, b in colors_small[:8])
    rip_hex_s = f"{colors_small[8][0]:02X}{colors_small[8][1]:02X}{colors_small[8][2]:02X}"
    out9 = h60b0_script(core, *up, "razer_v2 " + razer_b0(colors_small).hex(), "poll")
    assert out9[1] == f"v2 {ring_hex_s} {rip_hex_s}"
    assert out9[2] == "submit ACCEPTED"
    e0 = bytes.fromhex(out9[3].removeprefix("e0 "))
    assert len(e0) == 35 and e0[4:28].hex().upper() == ring_hex_s and e0[28:31].hex().upper() == rip_hex_s

    # 8 points: 0..7 -> ring, ripple RGB stays 000000.
    out8 = h60b0_script(core, *up, "razer_v2 " + razer_b0(colors[:8]).hex())
    assert out8[1] == f"v2 {ring_hex} 000000"

    # 1 point: fills ring, ripple RGB stays 000000.
    out1 = h60b0_script(core, *up, "razer_v2 " + razer_b0([(1, 2, 3)]).hex())
    assert out1[1] == "v2 " + ("010203" * 8) + " 000000"

    # 10 points or non-B0 rejected.
    assert h60b0_script(core, *up, "razer_v2 " + razer_b0(colors + [(1, 1, 1)]).hex())[-1] == "razer invalid"
    assert h60b0_script(core, *up, "razer_v2 " + razer_packet(0xB1, b"\x00").hex())[-1] == "razer invalid"


def test_h60b0_e6_motor_control_gating_clamping_and_decode(core) -> None:
    # Refused on stock, legacy H60B0 (caps=0x07), and H6072 (caps=0x1F).
    assert h60b0_script(core, "motor_build 1 60 10", "motor_rx 013C0A00") == ["e6 refused", "motor refused"]
    assert h60b0_script(core, "restart", "probe", "e3 " + PATCHED_E3, "motor_build 1 60 10", "motor_rx 013C0A00")[1:] == [
        "e6 refused", "motor refused",
    ]
    assert h60b0_script(core, "restart", "probe", "e3 " + H6072_PATCHED_E3, "motor_build 1 60 10", "motor_rx 013C0A00")[1:] == [
        "e6 refused", "motor refused",
    ]

    # Accepted on H60B0 Patch 2 (caps=0x7F, bit 0x20 set): validates mode 0..3, clamps freq (0 or 15..180)
    # and osc_period_s (0 -> default 6 s, otherwise clamped 3..60 s).
    out = h60b0_script(
        core, "restart", "probe", "e3 " + H60B0_PATCH2_E3,
        "motor_build 0 0 0",      # stock + stop + osc 0 -> default 6
        "motor_build 1 5 2",      # fwd + freq clamped 5 -> 15, osc clamped 2 -> 3
        "motor_build 2 250 120",  # rev + freq clamped 250 -> 180, osc clamped 120 -> 60
        "motor_build 3 90 15",    # oscillate + in-range values preserved
        "motor_build 4 90 15",    # invalid mode 4 -> refused
        "motor_build -1 90 15",   # negative mode -> refused
        "motor_build 1 -5 10",    # negative freq -> refused
        "motor_rx 035A0F01",      # valid 4-byte reply: mode=3, freq=90, osc=15, dir=1
        "motor_rx 045A0F01",      # invalid mode 4 -> refused
        "motor_rx 035A0F",        # short reply -> refused
    )
    assert out[1:] == [
        "e6 000006",
        "e6 010F03",
        "e6 02B43C",
        "e6 035A0F",
        "e6 refused",
        "e6 refused",
        "e6 refused",
        "motor 3 90 15 1",
        "motor refused",
        "motor refused",
    ]


def test_h60b0_e7_power_budget_gating_and_decode(core) -> None:
    # Refused without PATCH_CAP_POWER_BUDGET (0x40).
    assert h60b0_script(core, "budget_build 120", "budget_rx 78") == ["e7 refused", "budget refused"]
    assert h60b0_script(core, "restart", "probe", "e3 " + H60B0_PATCH2_NO_E7_E3, "budget_build 120", "budget_rx 78")[1:] == [
        "e7 refused", "budget refused",
    ]

    # Accepted with caps=0x7F: clamped 100..150, rejects <0 or >255, decodes 100..150 reply.
    out = h60b0_script(
        core, "restart", "probe", "e3 " + H60B0_PATCH2_E3,
        "budget_build 50",   # clamped -> 100 (0x64)
        "budget_build 125",  # preserved -> 125 (0x7D)
        "budget_build 200",  # clamped -> 150 (0x96)
        "budget_build -1",   # refused
        "budget_build 300",  # refused
        "budget_rx 64",      # 100 -> ok
        "budget_rx 96",      # 150 -> ok
        "budget_rx 63",      # 99 -> refused
        "budget_rx 97",      # 151 -> refused
        "budget_rx 6400",    # 2 bytes -> refused
    )
    assert out[1:] == [
        "e7 64",
        "e7 7D",
        "e7 96",
        "e7 refused",
        "e7 refused",
        "budget 100",
        "budget 150",
        "budget refused",
        "budget refused",
        "budget refused",
    ]


def test_h60b0_e5_physical_button_event_decoding(core) -> None:
    # Refused on stock and legacy H60B0 (caps=0x07 lacks RF_PUSH 0x10).
    assert h60b0_script(core, "btn_e5 0101") == ["btn refused"]
    assert h60b0_script(core, "restart", "probe", "e3 " + PATCHED_E3, "btn_e5 0101")[-1] == "btn refused"

    cases = [
        ("0100", "power", "press", 1, 0),
        ("0101", "power", "short", 1, 1),
        ("0202", "mode", "double", 2, 2),
        ("0203", "mode", "triple", 2, 3),
        ("0104", "power", "long", 1, 4),
        ("0205", "mode", "hold", 2, 5),
        ("0106", "power", "release", 1, 6),
        ("020D", "mode", "event_13", 2, 13),
        ("0301", "btn_3", "short", 3, 1),
    ]
    cmds = (
        ["restart", "probe", "e3 " + H60B0_PATCH2_E3]
        + [f"btn_e5 {hx}" for hx, *_ in cases]
        + ["btn_e5 07", "btn_e5 0001", "btn_e5 010E", "btn_e5 010100"]
    )
    out = h60b0_script(core, *cmds)
    assert out[0] == "e3 accepted"
    for seq, (_, button, event, btn_id, event_id) in enumerate(cases, start=1):
        ev = json.loads(out[seq].removeprefix("btn "))
        assert ev == {"button": button, "event": event, "btn_id": btn_id, "event_id": event_id, "seq": seq}
    assert out[-4:] == ["btn refused", "btn refused", "btn refused", "btn refused"]


# ---------------------------------------------------------------------------------------------
# DDP (Distributed Display Protocol, UDP 4048) receiver & conversion helpers
# ---------------------------------------------------------------------------------------------


def ddp_packet(
    payload: bytes = b"",
    *,
    flags1: int = 0x41,  # v1 | PUSH
    flags2: int = 0x00,
    data_type: int = 0x01,
    pkt_id: int = 0x01,
    offset: int = 0,
    length: int | None = None,
    timecode: bytes | None = None,
) -> bytes:
    plen = len(payload) if length is None else length
    hdr = bytes([flags1, flags2, data_type, pkt_id]) + offset.to_bytes(4, "big") + plen.to_bytes(2, "big")
    if timecode is not None:
        hdr += timecode
    return hdr + payload


def ddp_script(core, model: str, *lines: str) -> list[str]:
    return core("ddp", "\n".join(lines) + "\n", model)


def test_ddp_single_packet_and_h6072_mapping(core) -> None:
    import struct

    # Distinct 132 RGB pixels (pixel i = (i, (i*2)&0xFF, 255-i))
    rgb = b"".join(bytes([i, (i * 2) & 0xFF, 255 - i]) for i in range(132))
    assert len(rgb) == 396

    # Single-packet PUSH without white channels -> ww=0, cw=0; test both reverse=1 and reverse=0.
    out = ddp_script(
        core,
        "h6072",
        "pkt " + ddp_packet(rgb, flags1=0x41, data_type=0x01).hex(),
        "h6072 1 300",
        "h6072 0 300",
        "stats",
    )
    assert out[0].startswith("res PUSH len=396 ")
    parts_rev = out[1].split()
    assert parts_rev[0] == "h6072" and parts_rev[1:3] == ["0", "0"]
    px_rev = bytes.fromhex(parts_rev[3])
    assert len(px_rev) == 396
    # DDP pixel 0 maps to hardware index 131 when reverse=1, pixel 131 maps to index 0.
    assert px_rev[131 * 3 : 132 * 3] == rgb[0:3]
    assert px_rev[0:3] == rgb[131 * 3 : 132 * 3]
    for i in range(132):
        assert px_rev[(131 - i) * 3 : (132 - i) * 3] == rgb[i * 3 : (i + 1) * 3]

    parts_norm = out[2].split()
    assert parts_norm[0] == "h6072" and parts_norm[1:3] == ["0", "0"]
    assert bytes.fromhex(parts_norm[3]) == rgb
    assert out[3] == "stats rx=1 push=1 bad=0 query=0"

    # Optional 4-byte u16le ww/cw at bytes 396..399 (ww=1200, cw=3500 -> clamped to 2399),
    # followed by a 396-byte RGB-only frame which must reset ww/cw cleanly back to 0.
    with_white = rgb + struct.pack("<HH", 1200, 3500)
    out_w = ddp_script(
        core,
        "h6072",
        "pkt " + ddp_packet(with_white, flags1=0x41, data_type=0x0B).hex(),
        "h6072 1 300",
        "pkt " + ddp_packet(rgb, flags1=0x41, data_type=0x00).hex(),
        "h6072 1 300",
        "stats",
    )
    assert out_w[0].startswith("res PUSH len=400 ")
    assert out_w[1].split()[:3] == ["h6072", "1200", "2399"]
    assert out_w[2].startswith("res PUSH len=396 ")
    assert out_w[3].split()[:3] == ["h6072", "0", "0"]
    assert out_w[4] == "stats rx=2 push=2 bad=0 query=0"


def test_ddp_multipacket_offset_assembly_and_timecode(core) -> None:
    rgb = b"".join(bytes([i, 255 - i, (i * 3) & 0xFF]) for i in range(132))
    p1 = ddp_packet(rgb[0:180], flags1=0x40, offset=0)  # no PUSH
    p2 = ddp_packet(rgb[180:300], flags1=0x50, offset=180, timecode=b"\x01\x02\x03\x04")  # TIMECODE, no PUSH
    p3 = ddp_packet(rgb[300:396], flags1=0x51, offset=300, timecode=b"\x05\x06\x07\x08")  # TIMECODE + PUSH

    out = ddp_script(
        core,
        "h6072",
        "pkt " + p1.hex(),
        "pkt " + p2.hex(),
        "pkt " + p3.hex(),
        "h6072 0 300",
        "stats",
    )
    assert out[0] == "res BUFFERED len=180"
    assert out[1] == "res BUFFERED len=300"
    assert out[2] == "res PUSH len=396 " + rgb.hex().upper()
    assert bytes.fromhex(out[3].split()[3]) == rgb
    assert out[4] == "stats rx=3 push=1 bad=0 query=0"

    # Separate empty PUSH packet after non-PUSH chunks commits the assembled frame.
    p_sync = ddp_packet(b"", flags1=0x41, offset=0)
    out_sync = ddp_script(
        core,
        "h6072",
        "pkt " + ddp_packet(rgb[0:200], flags1=0x40, offset=0).hex(),
        "pkt " + ddp_packet(rgb[200:396], flags1=0x40, offset=200).hex(),
        "pkt " + p_sync.hex(),
    )
    assert out_sync == [
        "res BUFFERED len=200",
        "res BUFFERED len=396",
        "res PUSH len=396 " + rgb.hex().upper(),
    ]


def test_ddp_query_status_and_config_replies(core) -> None:
    for model, sku, expected_px in (("h6072", "H6072", 132), ("h60b0", "H60B0", 9)):
        q_status = ddp_packet(b"", flags1=0x42, data_type=0x00, pkt_id=0xFA)
        q_config = ddp_packet(b"", flags1=0x42, data_type=0x00, pkt_id=0xFB)
        out = ddp_script(core, model, "pkt " + q_status.hex(), "pkt " + q_config.hex(), "stats")

        # Status reply (0xFA)
        raw_s = bytes.fromhex(out[0].removeprefix("res QUERY "))
        assert raw_s[0] == 0x45 and raw_s[3] == 0xFA
        assert int.from_bytes(raw_s[4:8], "big") == 0
        jlen_s = int.from_bytes(raw_s[8:10], "big")
        assert len(raw_s) == 10 + jlen_s
        doc_s = json.loads(raw_s[10:].decode())
        assert doc_s["status"]["man"] == "Librevee"
        assert doc_s["status"]["mod"] == sku
        assert doc_s["status"]["pixels"] == expected_px

        # Config reply (0xFB)
        raw_c = bytes.fromhex(out[1].removeprefix("res QUERY "))
        assert raw_c[0] == 0x45 and raw_c[3] == 0xFB
        assert int.from_bytes(raw_c[4:8], "big") == 0
        jlen_c = int.from_bytes(raw_c[8:10], "big")
        assert len(raw_c) == 10 + jlen_c
        doc_c = json.loads(raw_c[10:].decode())
        assert doc_c["config"]["ports"] == [{"port": 0, "ts": 0, "l": expected_px, "ss": 0}]
        assert doc_c["config"]["man"] == "Librevee"
        assert doc_c["config"]["mod"] == sku

        assert out[2] == "stats rx=2 push=0 bad=0 query=2"


def test_ddp_h60b0_9pixel_rgb_and_31byte_hybrid_mapping(core) -> None:
    ring = bytes(range(10, 34))  # 24 bytes (8 x RGB)
    ripple = bytes([0xAA, 0xBB, 0xCC])
    whites = bytes([111, 122, 133, 144])

    # 9 RGB pixels (27 bytes): ring + ripple RGB, all 4 white channels default to 0.
    out27 = ddp_script(
        core,
        "h60b0",
        "pkt " + ddp_packet(ring + ripple, flags1=0x41).hex(),
        "h60b0 300",
    )
    assert out27[0] == "res PUSH len=27 " + (ring + ripple).hex().upper()
    assert out27[1] == f"h60b0 {ring.hex().upper()} AABBCC 0 0 0 0"

    # 31-byte hybrid frame: ring + ripple RGB + ripple_ww, ripple_cw, bottom_ww, bottom_cw.
    out31 = ddp_script(
        core,
        "h60b0",
        "pkt " + ddp_packet(ring + ripple + whites, flags1=0x41).hex(),
        "h60b0 300",
    )
    assert out31[0] == "res PUSH len=31 " + (ring + ripple + whites).hex().upper()
    assert out31[1] == f"h60b0 {ring.hex().upper()} AABBCC 111 122 133 144"


def test_ddp_stock_razer_b0_fallback_downsampling(core) -> None:
    # H6072: 132 pixels (first 66 red, last 66 blue) + 4 trailing white bytes -> 16-pt Razer B0.
    half = bytes([255, 0, 0]) * 66 + bytes([0, 0, 255]) * 66 + bytes([0xE8, 0x03, 0xE8, 0x03])
    out = ddp_script(
        core,
        "h6072",
        "pkt " + ddp_packet(half, flags1=0x41).hex(),
        "razer 0",
        "razer 1",
    )
    for line, expect_first, expect_last in (
        (out[1], (255, 0, 0), (0, 0, 255)),
        (out[2], (0, 0, 255), (255, 0, 0)),
    ):
        assert line.startswith("razer ok=1 ")
        pkt = bytes.fromhex(line.removeprefix("razer ok=1 "))
        assert pkt[0] == 0xBB and pkt[3] == 0xB0 and pkt[4] == 1 and pkt[5] == 16
        assert tuple(pkt[6:9]) == expect_first
        assert tuple(pkt[6 + 15 * 3 : 6 + 16 * 3]) == expect_last

    # H60B0: 9 pixels + 4 trailing white bytes -> exact 9-pt Razer B0 (gradient=0, whites ignored).
    px9 = b"".join(bytes([i * 10 + 1, i * 10 + 2, i * 10 + 3]) for i in range(9))
    out_b0 = ddp_script(
        core,
        "h60b0",
        "pkt " + ddp_packet(px9 + bytes([50, 60, 70, 80]), flags1=0x41).hex(),
        "razer 0",
    )
    assert out_b0[1].startswith("razer ok=1 ")
    pkt_b0 = bytes.fromhex(out_b0[1].removeprefix("razer ok=1 "))
    assert pkt_b0[0] == 0xBB and pkt_b0[3] == 0xB0 and pkt_b0[4] == 0 and pkt_b0[5] == 9
    assert pkt_b0[6 : 6 + 27] == px9


def test_ddp_malformed_truncated_and_oversized_handling(core) -> None:
    short_hdr = b"\x41\x00\x01\x01\x00\x00\x00"  # 7 B < 10 B
    bad_ver0 = ddp_packet(b"\x01\x02\x03", flags1=0x01)  # version 0
    bad_ver2 = ddp_packet(b"\x01\x02\x03", flags1=0x81)  # version 2
    short_tc = b"\x51\x00\x01\x01\x00\x00\x00\x00\x00\x00\xAA\xBB"  # TIMECODE flag but only 12 B < 14 B
    truncated = ddp_packet(b"\x01\x02\x03", flags1=0x41, length=10)  # claims 10 B, only 3 B present
    bad_dtype = ddp_packet(b"\x01\x02\x03", flags1=0x41, data_type=0x13)  # unsupported data type

    # Oversized payload (> 400 B on H6072, > 31 B on H60B0) and out-of-range offset are clamped safely.
    oversized_h6072 = ddp_packet(bytes([0x55] * 400 + [0xEE] * 100), flags1=0x41, offset=0)
    past_end_h6072 = ddp_packet(bytes([0x99] * 30), flags1=0x41, offset=500)
    out = ddp_script(
        core,
        "h6072",
        "pkt " + short_hdr.hex(),
        "pkt " + bad_ver0.hex(),
        "pkt " + bad_ver2.hex(),
        "pkt " + short_tc.hex(),
        "pkt " + truncated.hex(),
        "pkt " + bad_dtype.hex(),
        "pkt " + oversized_h6072.hex(),
        "pkt " + past_end_h6072.hex(),
        "stats",
    )
    assert out[:6] == ["res INVALID"] * 6
    assert out[6] == "res PUSH len=400 " + ("55" * 400)
    assert out[7] == "res PUSH len=0 "
    assert out[8] == "stats rx=8 push=2 bad=6 query=0"

    # H60B0 clamps safely at 31 bytes (never overflows into bytes 31..399).
    oversized_h60b0 = ddp_packet(bytes([0x22] * 31 + [0xFF] * 50), flags1=0x41, offset=0)
    out_b0 = ddp_script(core, "h60b0", "pkt " + oversized_h60b0.hex(), "stats")
    assert out_b0[0] == "res PUSH len=31 " + ("22" * 31)
    assert out_b0[1] == "stats rx=1 push=1 bad=0 query=0"
