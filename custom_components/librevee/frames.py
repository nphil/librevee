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


# --- music (UNVERIFIED on hardware) ----------------------------------------------------


def music(mode: int, sensitivity: int) -> bytes:
    """Music mode frame `33 05 13 <mode> <sensitivity>`. The only place music bytes are built."""
    return xor_frame(bytes([0x33, 0x05, 0x13, int(mode) & 0xFF, _pct(sensitivity)]))


# --- scenes (stream verified on hardware on both lamps) -------------------------------------


def scene_frames(param_b64: str | None, code: int) -> list[bytes]:
    """Frames that play a catalogue scene: the `a3` data stream, then `33 05 04 <code LE16>`.

    The stream is `01 <parts> 02` followed by the decoded `scenceParam`, cut into 17-byte
    parts. `parts` counts every `a3` frame including the first. Part index: `00` first, `ff`
    last, the part number in between. An empty parameter sends only the activation frame.
    """
    select = xor_frame(bytes([0x33, 0x05, 0x04, code & 0xFF, (code >> 8) & 0xFF]))
    if not param_b64:
        return [select]
    try:
        param = base64.b64decode(param_b64 + "=" * (-len(param_b64) % 4), validate=True)
    except (binascii.Error, ValueError) as err:
        raise ValueError("scene parameter is not valid base64") from err
    if not param:
        return [select]
    parts_total = ceil((3 + len(param)) / SCENE_PART_LEN)
    if parts_total > 254:
        raise ValueError(f"scene needs {parts_total} parts, at most 254")
    data = bytes([0x01, parts_total, 0x02]) + param
    frames: list[bytes] = []
    for i in range(parts_total):
        chunk = data[i * SCENE_PART_LEN : (i + 1) * SCENE_PART_LEN].ljust(SCENE_PART_LEN, b"\x00")
        index = 0x00 if i == 0 else 0xFF if i == parts_total - 1 else i
        frames.append(xor_frame(bytes([0xA3, index]) + chunk))
    frames.append(select)
    return frames


def frames_to_b64(frames: list[bytes]) -> list[str]:
    return [base64.b64encode(f).decode("ascii") for f in frames]
