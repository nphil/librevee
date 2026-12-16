"""Govee 20-byte lamp frames (the `ptReal` payloads) and their builders.

Every frame is 20 bytes: bytes 0..18 carry the command (zero padded) and byte 19 is the
XOR of bytes 0..18. Set frames start with `33`. Everything that builds bytes for a lamp
lives in this file, so a wrong guess can be corrected in one place. Frames marked
UNVERIFIED have not been seen working on hardware yet.
"""

from __future__ import annotations

import base64
import binascii
from math import ceil

FRAME_LEN = 20
SCENE_PART_LEN = 17

ZONE_RIPPLE = 1
ZONE_SIDE = 2
ZONE_BOTTOM = 3


def xor_frame(data: bytes) -> bytes:
    """Pad to 19 bytes and append the XOR checksum."""
    if len(data) > FRAME_LEN - 1:
        raise ValueError(f"frame body is {len(data)} bytes, at most {FRAME_LEN - 1}")
    body = bytes(data).ljust(FRAME_LEN - 1, b"\x00")
    checksum = 0
    for byte in body:
        checksum ^= byte
    return body + bytes([checksum])


def _pct(value: int, low: int = 0) -> int:
    return max(low, min(100, int(value)))


def _rgb(rgb: tuple[int, int, int]) -> bytes:
    return bytes(max(0, min(255, int(c))) for c in rgb)


def _kelvin_be(kelvin: int | None) -> bytes:
    return int(kelvin or 0).to_bytes(2, "big")


def _mask(mask: int, width: int) -> bytes:
    return (mask & ((1 << (8 * width)) - 1)).to_bytes(width, "little")


# Segment numbering used everywhere in Librevee: index 0 is the TOP segment, then clockwise
# (H60B0 side ring) or downwards (H6072). Only these two functions know the bit layout.


def side_segment_mask(indices: list[int]) -> int:
    """H60B0 side ring: bit i = slot i, bit 0 = top, clockwise (observed on hardware)."""
    mask = 0
    for i in indices:
        mask |= 1 << i
    return mask


def lyra_segment_mask(indices: list[int]) -> int:
    """H6072: bit 7 = top segment, counting down (verified on hardware)."""
    mask = 0
    for i in indices:
        mask |= 1 << (7 - i)
    return mask


def side_mask_indices(mask: int, count: int = 8) -> list[int]:
    """Inverse of `side_segment_mask`."""
    return [i for i in range(count) if mask >> i & 1]


def lyra_mask_indices(mask: int, count: int = 8) -> list[int]:
    """Inverse of `lyra_segment_mask`."""
    return [i for i in range(count) if mask >> (7 - i) & 1]


def parse_frame(text: str) -> bytes:
    """Parse a hex string into a valid 20-byte frame.

    Up to 19 bytes are zero padded and get the XOR appended; 20 bytes must already carry the
    right one.
    """
    cleaned = "".join(ch for ch in text if ch not in " :-_,\t\r\n")
    try:
        raw = bytes.fromhex(cleaned)
    except ValueError as err:
        raise ValueError(f"not a hex frame: {text!r}") from err
    if 0 < len(raw) < FRAME_LEN:
        return xor_frame(raw)
    if len(raw) != FRAME_LEN:
        raise ValueError(f"a frame is 20 bytes (or up to 19 without checksum), got {len(raw)}")
    if xor_frame(raw[:-1]) != raw:
        raise ValueError(f"wrong XOR checksum in frame {text!r}")
    return raw


def master_brightness(pct: int) -> bytes:
    """Whole-lamp brightness `33 04 <1-100>` (seen in the app's H60B0 snapshot)."""
    return xor_frame(bytes([0x33, 0x04, _pct(pct, 1)]))


# --- H60B0 zones (verified by third parties) -------------------------------------------


def zone_power(zone: int, on: bool) -> bytes:
    return xor_frame(bytes([0x33, 0x30, zone, 1 if on else 0]))


def ripple_color(rgb: tuple[int, int, int], kelvin: int | None) -> bytes:
    """Ripple colour; `kelvin` is None for plain RGB."""
    return xor_frame(bytes([0x33, 0x05, 0x2C, 0x01, 0x01]) + _rgb(rgb) + _kelvin_be(kelvin))


def ripple_brightness(pct: int) -> bytes:
    return xor_frame(bytes([0x33, 0x05, 0x2C, 0x01, 0x02, _pct(pct, 1)]))


def ripple_speed(speed: int) -> bytes:
    return xor_frame(bytes([0x33, 0x05, 0x2C, 0x01, 0x03, _pct(speed)]))


def side_color(rgb: tuple[int, int, int], kelvin: int | None, mask: int) -> bytes:
    return xor_frame(
        bytes([0x33, 0x05, 0x2C, 0x02, 0x01]) + _rgb(rgb) + _kelvin_be(kelvin) + _mask(mask, 1)
    )


def side_brightness(pct: int, mask: int) -> bytes:
    return xor_frame(bytes([0x33, 0x05, 0x2C, 0x02, 0x02, _pct(pct, 1)]) + _mask(mask, 1))


def bottom_color_temp(kelvin: int) -> bytes:
    """Bottom light: white only. Outside 2700-6500 K (or with RGB bytes) the lamp blacks out."""
    kelvin = max(2700, min(6500, int(kelvin)))
    return xor_frame(bytes([0x33, 0x05, 0x2C, 0x03, 0x01]) + _kelvin_be(kelvin))


def bottom_brightness(pct: int) -> bytes:
    return xor_frame(bytes([0x33, 0x05, 0x2C, 0x03, 0x02, _pct(pct, 1)]))


# --- H6072 segments (verified on hardware) -------------------------------------------


def segments_color(
    rgb: tuple[int, int, int] | None,
    kelvin: int | None,
    white_rgb: tuple[int, int, int],
    mask: int,
) -> bytes:
    """Colour (or white) for the segments in `mask`: `33 05 15 01 RGB KK KK WWW mask`."""
    if kelvin:
        head = bytes(3) + _kelvin_be(kelvin) + _rgb(white_rgb)
    else:
        head = _rgb(rgb or (0, 0, 0)) + bytes(2) + bytes(3)
    return xor_frame(bytes([0x33, 0x05, 0x15, 0x01]) + head + _mask(mask, 1))


def segments_brightness(pct: int, mask: int) -> bytes:
    return xor_frame(bytes([0x33, 0x05, 0x15, 0x02, _pct(pct, 1)]) + _mask(mask, 1))


def gradient(on: bool) -> bytes:
    """Colour-gradient (segment blend) toggle `33 A3 <0|1>` (H6072 0x010035B3, H60B0 0x0102BCA8)."""
    return xor_frame(bytes([0x33, 0xA3, 1 if on else 0]))


# --- music (opcodes confirmed in controller firmware; untested on live hardware) -------


def music(mode: int, sensitivity: int) -> bytes:
    """H60B0 music mode frame `33 05 13 <mode> <sensitivity>` (H60B0 0x0102C324)."""
    return xor_frame(bytes([0x33, 0x05, 0x13, int(mode) & 0xFF, _pct(sensitivity)]))


def music_h6072(mode: int, sensitivity: int, extra: bytes = b"") -> bytes:
    """H6072 classic music mode frame `33 05 0F <mode> <sensitivity> [extra]` (H6072 0x010041C2)."""
    return xor_frame(bytes([0x33, 0x05, 0x0F, int(mode) & 0xFF, _pct(sensitivity)]) + bytes(extra))


# --- scenes (stream verified on hardware on both lamps) -------------------------------------


CUSTOM_CODE = 0x0192  # label for a stream we built ourselves; the lamp stores it without lookup
OP_SCENE = 0x02  # H6072 effect block (no zone section)
OP_SCENE_ZONES = 0x5A  # H60B0 effect block + ripple block (ack `a3 5a 00`)


def select_scene(code: int) -> bytes:
    """Activation frame `33 05 04 <code LE16>`: plays the stream just sent (or a built-in scene)."""
    return xor_frame(bytes([0x33, 0x05, 0x04, code & 0xFF, (code >> 8) & 0xFF]))


def stream_frames(opcode: int, data: bytes) -> list[bytes]:
    """The `a3` data stream `01 <parts> <opcode> <data>`, cut into 17-byte parts.

    `parts` counts every `a3` frame including the first. Part index: `00` first, `ff` last,
    the part number in between. The lamp answers `a3 <opcode> 00` when it accepts it.
    """
    parts_total = ceil((3 + len(data)) / SCENE_PART_LEN)
    if not 2 <= parts_total <= 254:
        raise ValueError(f"stream needs {parts_total} parts, expected 2 to 254")
    stream = bytes([0x01, parts_total, opcode]) + data
    frames: list[bytes] = []
    for i in range(parts_total):
        chunk = stream[i * SCENE_PART_LEN : (i + 1) * SCENE_PART_LEN].ljust(SCENE_PART_LEN, b"\x00")
        index = 0x00 if i == 0 else 0xFF if i == parts_total - 1 else i
        frames.append(xor_frame(bytes([0xA3, index]) + chunk))
    return frames


def native_frames(opcode: int, data: bytes, code: int = CUSTOM_CODE) -> list[bytes]:
    """Frames that play an effect we built: the stream, then the selector."""
    return [*stream_frames(opcode, data), select_scene(code)]


def repack_h60b0(param: bytes) -> bytes:
    """Catalogue H60B0 parameter to the `5a` payload.

    Catalogue: `51 | u16 L1 | 0a | effect block | u16 L2 | ripple block` (L1 counts the `0a`).
    Wire: `u16 len(effect block) | effect block | u16 L2 | ripple block`: drop `51` and `0a`.
    """
    if len(param) < 8 or param[0] != 0x51 or param[3] != 0x0A:
        raise ValueError("not an H60B0 catalogue parameter")
    l1 = int.from_bytes(param[1:3], "big")
    l2 = int.from_bytes(param[3 + l1 : 5 + l1], "big")
    if 5 + l1 + l2 != len(param):
        raise ValueError("H60B0 scene parameter has an inconsistent length")
    return (l1 - 1).to_bytes(2, "big") + param[4:]


def _stream_data(frames: list[bytes]) -> tuple[int, bytes] | None:
    """`(opcode, data)` of the `a3` stream in `frames`, else None (a partial stream is None)."""
    parts = [f for f in frames if f[0] == 0xA3]
    if not parts or parts[0][1] != 0x00 or parts[0][2] != 0x01 or len(parts) != parts[0][3]:
        return None
    stream = b"".join(f[2:19] for f in parts)
    return stream[2], stream[3:]


def upgrade_stream(frames: list[bytes]) -> list[bytes]:
    """Rewrite an old H60B0 look (opcode 02 + catalogue parameter) as the `5a` upload.

    Looks saved before the lamp was known to want `5a` hold the catalogue parameter streamed
    as `02`. Anything else comes back unchanged.
    """
    stream = _stream_data(frames)
    if stream is None or stream[0] != OP_SCENE or stream[1][:1] != b"\x51":
        return frames
    try:
        data = repack_h60b0(stream[1][: _catalogue_len(stream[1])])
    except ValueError:
        return frames
    rest = [f for f in frames if f[0] != 0xA3]
    return [*stream_frames(OP_SCENE_ZONES, data), *rest]


def _catalogue_len(data: bytes) -> int:
    """Length of a `51 …` parameter inside zero-padded stream data."""
    if len(data) < 5:
        return len(data)
    l1 = int.from_bytes(data[1:3], "big")
    if len(data) < 5 + l1:
        return len(data)
    return 5 + l1 + int.from_bytes(data[3 + l1 : 5 + l1], "big")


def scene_frames(param_b64: str | None, code: int) -> list[bytes]:
    """Frames that play a catalogue scene: the `a3` data stream, then `33 05 04 <code LE16>`.

    H6072 scenes stream the decoded `scenceParam` as opcode `02`. H60B0 scenes (parameter
    starting `51`) are re-packed and streamed as opcode `5a` (hardware-verified 2026-12-14).
    An empty parameter sends only the activation frame.
    """
    select = select_scene(code)
    if not param_b64:
        return [select]
    try:
        param = base64.b64decode(param_b64 + "=" * (-len(param_b64) % 4), validate=True)
    except (binascii.Error, ValueError) as err:
        raise ValueError("scene parameter is not valid base64") from err
    if not param:
        return [select]
    if param[0] == 0x51:
        return native_frames(OP_SCENE_ZONES, repack_h60b0(param), code)
    return native_frames(OP_SCENE, param, code)


def frames_to_b64(frames: list[bytes]) -> list[str]:
    return [base64.b64encode(f).decode("ascii") for f in frames]


def decode_pt_reply_frames(raw_b64: str) -> list[bytes]:
    """Decode one or more 20-byte controller reply frames from base64 (comma-separated or concatenated)."""
    if not raw_b64 or not isinstance(raw_b64, str):
        return []
    out: list[bytes] = []
    for part in raw_b64.split(","):
        token = part.strip()
        if not token:
            continue
        try:
            raw = base64.b64decode(token, validate=True)
        except (binascii.Error, ValueError):
            continue
        if not raw or len(raw) % FRAME_LEN != 0:
            continue
        for off in range(0, len(raw), FRAME_LEN):
            chunk = raw[off : off + FRAME_LEN]
            if xor_frame(chunk[:-1]) == chunk:
                out.append(chunk)
    return out


# --- Hardware read-back (`AA`), Eye Protection (`33 BA 01`), Wake (`33 12`), Sleep (`33 11`) ---


def query_gradient() -> bytes:
    """Read gradient toggle state (`AA A3`)."""
    return xor_frame(bytes([0xAA, 0xA3]))


def query_segments(group: int) -> bytes:
    """Read H6072 segment group (`AA A5 <group>`, 1-based: 1..3; verified @ 0x010034C4)."""
    if group not in (1, 2, 3):
        raise ValueError("H6072 segment group must be 1, 2 or 3")
    return xor_frame(bytes([0xAA, 0xA5, group]))


def query_eye_protection() -> bytes:
    """Read H6072 Eye Protection state (`AA BA 01`; verified @ 0x0100335C)."""
    return xor_frame(bytes([0xAA, 0xBA, 0x01]))


def query_sleep() -> bytes:
    """Read on-lamp Sleep Fade state (`AA 11`)."""
    return xor_frame(bytes([0xAA, 0x11]))


def query_wake() -> bytes:
    """Read on-lamp Sunrise Wake state (`AA 12`)."""
    return xor_frame(bytes([0xAA, 0x12]))


def eye_protection(enabled: bool, r: int = 100, g: int = 100, b: int = 100) -> bytes:
    """H6072 hardware Eye Protection / RGB gain (`33 BA 01 <en> <r> <g> <b>`; verified @ 0x0100335C).

    Each channel raw value `0..100` scales hardware RGB gain by `50 + raw/2` percent.
    """
    return xor_frame(
        bytes([0x33, 0xBA, 0x01, 1 if enabled else 0, _pct(r), _pct(g), _pct(b)])
    )


def sleep_fade_h6072(
    enabled: bool,
    start_brightness: int,
    duration_min: int,
    remaining_min: int | None = None,
) -> bytes:
    """H6072 Sleep Fade (`33 11 <en> <start_bri>=10> <dur<=240> <rem<=240>`; verified @ 0x0100394C)."""
    bri = max(10, min(100, int(start_brightness)))
    dur = max(1, min(240, int(duration_min)))
    rem = dur if remaining_min is None else max(1, min(240, int(remaining_min)))
    return xor_frame(bytes([0x33, 0x11, 1 if enabled else 0, bri, dur, rem]))


def wake_alarm_h6072(
    enabled: bool,
    final_brightness: int,
    hour: int,
    minute: int,
    repeat_mask: int,
    ramp_min: int,
) -> bytes:
    """H6072 Sunrise Wake (`33 12 <en> <bri>=10> <hr> <min> <repeat_mask> <ramp>=10>`; verified @ 0x010033FC)."""
    bri = max(10, min(100, int(final_brightness)))
    hr = max(0, min(23, int(hour)))
    mn = max(0, min(59, int(minute)))
    mask = int(repeat_mask) & 0x7F
    ramp = max(10, min(60, int(ramp_min)))
    return xor_frame(bytes([0x33, 0x12, 1 if enabled else 0, bri, hr, mn, mask, ramp]))


def sleep_fade_h60b0(
    enabled: bool,
    start_brightness: int,
    duration_min: int,
    *,
    rgb: tuple[int, int, int] = (0, 0, 0),
    kelvin: int | None = 2700,
) -> bytes:
    """H60B0 Sleep Fade (`33 11 <en> <bri> <dur> 00 00 <R G B> <K_hi K_lo>`; verified @ 0x0102C060)."""
    bri = max(1, min(100, int(start_brightness)))
    dur = max(1, min(240, int(duration_min)))
    r, g, b = (0, 0, 0) if kelvin else rgb
    return xor_frame(
        bytes([0x33, 0x11, 1 if enabled else 0, bri, dur, 0, 0]) + _rgb((r, g, b)) + _kelvin_be(kelvin)
    )


def wake_alarm_h60b0(
    enabled: bool,
    final_brightness: int,
    hour: int,
    minute: int,
    repeat_mask: int,
    ramp_min: int,
    *,
    rgb: tuple[int, int, int] = (0, 0, 0),
    kelvin: int | None = 2700,
) -> bytes:
    """H60B0 Sunrise Wake (`33 12 <en> <bri> <hr> <min> <mask> <ramp> 00 <R G B> <K_hi K_lo>`; verified @ 0x0102BF28)."""
    bri = max(1, min(100, int(final_brightness)))
    hr = max(0, min(23, int(hour)))
    mn = max(0, min(59, int(minute)))
    mask = int(repeat_mask) & 0x7F
    ramp = max(10, min(60, int(ramp_min)))
    r, g, b = (0, 0, 0) if kelvin else rgb
    return xor_frame(
        bytes([0x33, 0x12, 1 if enabled else 0, bri, hr, mn, mask, ramp, 0])
        + _rgb((r, g, b))
        + _kelvin_be(kelvin)
    )


# --- H6095 scenes: PREPARED, NOT USED (model is `verified=False`; see docs/devices/h6095.md) ---

OP_SCENE_H6095 = 0x58  # stream opcode of the H6095 catalogue scenes (from the app's packet config)
H6095_MARKER = 0x50  # first byte of every H6095 `scenceParam`; the app strips it before streaming
H6095_SELECT_EXTRA = b"\x00\xff"  # extra bytes the app appends to the selector for these scenes


def select_scene_h6095(code: int) -> bytes:
    """Selector `33 05 04 <code LE16> 00 ff` for an H6095 scene (extras from the app, unverified)."""
    return xor_frame(bytes([0x33, 0x05, 0x04, code & 0xFF, (code >> 8) & 0xFF]) + H6095_SELECT_EXTRA)


def h6095_scene_frames(param: bytes, code: int) -> list[bytes]:
    """Frames the Govee app builds for an H6095 catalogue scene. NOT hardware-tested.

    `param` is the decoded `scenceParam`: `50 | LL | 00 00 <layers> 00 | layers…`. The app drops
    the `50`, streams the rest as opcode `58` (`stream_frames`), then sends the selector.
    """
    if len(param) < 3 or param[0] != H6095_MARKER or param[1] != len(param) - 3:
        raise ValueError("not an H6095 catalogue parameter")
    return [*stream_frames(OP_SCENE_H6095, param[1:]), select_scene_h6095(code)]
