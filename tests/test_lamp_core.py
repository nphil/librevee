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

    # Replies that do not prove a patched controller are refused: protocol 1, lease 0, wrong length,
    # and one that was never asked for.
    for reply in ("010201E803", "020200 0000".replace(" ", ""), "0202", "02020700", "0202 07E8 03 00".replace(" ", "")):
        out = script(core, "h60b0", "restart", "t 0", "probe", "e3 " + reply, "state", "frame " + frame, "poll")
        assert out == ["probe due", "e3 refused", "state probing", "submit NOT_PATCHED", "e0 none"], reply
    assert script(core, "h60b0", "e3 " + PATCHED_E3, "state") == ["e3 refused", "state unknown"]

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
