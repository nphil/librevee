"""Host tests for the portable core of the H6072 firmware (components/librevee_lamp/lamp_core.h).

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
