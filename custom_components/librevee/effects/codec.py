"""Govee native light-effect codec (H6072 sceneType 2/1, H60B0 sceneType 6).

Pure Python, no dependencies.  Every field is kept as the raw byte(s) read from the
wire plus a named, decoded view, so ``encode(decode(x)) == x`` holds byte-exactly for
every scene of the Govee catalogue (tests/test_effects.py checks the structures it can).

Wire grammar (all derived from the H60B0 firmware 3.05.01, see docs/devices/effect-format.md)::

    EFFECT BLOCK  = count(1)  { len(1) body(len) } * count          count <= 10
    effect body   = hdr[5]  M(1)  entry[6] * M  pre[3]  K(1)  rgb[3] * K  fin[3]  fout[3]  b6(1)  [ext]
    ext           = flag(1) n(1) vals(min(n,2)) final(1)             (H60B0 only; synthesised "00 02 00 01 ff" if absent)

    H6072 sceneType 2 param  = EFFECT BLOCK (no ext)
    H6072 sceneType 1 param  = legacy "layout 0" block (Halloween)
    H60B0 sceneType 6 param  = 51  L1(2,BE)  0a  EFFECT BLOCK (with ext)  L2(2,BE)  RIPPLE BLOCK
                               L1 = 1 + len(EFFECT BLOCK);  L2 = len(RIPPLE BLOCK)
    RIPPLE BLOCK  = count(1) { len(1) rbody(len) } * count          count 1..5, len <= 34
    rbody         = r0 r1 r2 r3 r4 r5 r6  w(2,BE)  K(1)  rgb[3]*K    (len = 10 + 3K)
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

RGB = Tuple[int, int, int]


# --------------------------------------------------------------------------- effects
@dataclass
class Effect:
    hdr: bytes                      # 5 bytes
    entries: List[bytes]            # M x 6 bytes (brightness envelope)
    pre: bytes                      # 3 bytes (colour motion: type/dir, fade, dwell)
    colours: List[RGB]
    f_in: bytes                     # 3 bytes ("area in move")
    f_out: bytes                    # 3 bytes ("area out move")
    b6: int                         # 1 byte after f_out
    ext: Optional[bytes] = None     # H60B0 extension (flag, n, vals..., final) or None (H6072)

    # --- decoded views ------------------------------------------------------
    @property
    def width(self) -> int:         # hdr[0] >> 4 : segments lit at once (0..10)
        return self.hdr[0] >> 4

    @property
    def start(self) -> int:         # hdr[0] & 15 : first segment
        return self.hdr[0] & 15

    @property
    def kind(self) -> int:          # hdr[1] : 0 stepped colour / 1 spread / 2 random / 3 reserved
        return self.hdr[1]

    @property
    def lum_mode(self) -> int:      # hdr[4] & 15 : 0/1/3 time envelope, 2 spatial gradient
        return self.hdr[4] & 15

    @property
    def easing(self) -> int:        # hdr[4] >> 4 : 0 linear 1 quad 2 cubic (gradient mode)
        return self.hdr[4] >> 4

    @property
    def motion(self) -> int:        # pre[0] & 15 : colour motion type 0..3
        return self.pre[0] & 15

    @property
    def direction(self) -> int:     # pre[0] >> 6
        return self.pre[0] >> 6

    @property
    def fade(self) -> int:          # pre[1]
        return self.pre[1]

    @property
    def dwell(self) -> int:         # pre[2] in 20 ms ticks
        return self.pre[2]


def parse_effect(body: bytes, ext: bool) -> Effect:
    if len(body) < 6:
        raise ValueError("effect too short")
    hdr = body[:5]
    m = body[5]
    o = 6
    entries = [body[o + 6 * i:o + 6 * i + 6] for i in range(m)]
    o += 6 * m
    pre = body[o:o + 3]
    k = body[o + 3]
    o += 4
    colours = [tuple(body[o + 3 * i:o + 3 * i + 3]) for i in range(k)]
    o += 3 * k
    f_in = body[o:o + 3]
    f_out = body[o + 3:o + 6]
    b6 = body[o + 6]
    o += 7
    e = None
    if ext:
        n = body[o + 1]
        take = 3 + min(n, 2)
        e = body[o:o + take]
        o += take
    if o != len(body):
        raise ValueError(f"effect has {len(body) - o} unparsed byte(s)")
    return Effect(hdr, entries, pre, colours, f_in, f_out, b6, e)


def encode_effect(e: Effect) -> bytes:
    out = bytearray(e.hdr)
    out.append(len(e.entries))
    for en in e.entries:
        out += en
    out += e.pre
    out.append(len(e.colours))
    for c in e.colours:
        out += bytes(c)
    out += e.f_in + e.f_out
    out.append(e.b6)
    if e.ext is not None:
        out += e.ext
    return bytes(out)


DEFAULT_EXT = bytes([0x00, 0x02, 0x00, 0x01, 0xFF])   # firmware default for sceneType 2 (0x01016738)


def parse_block(buf: bytes, ext: bool, exact: bool = True) -> List[Effect]:
    """`exact=False` ignores bytes after the last effect (the zero padding of a stream)."""
    n = buf[0]
    o = 1
    out = []
    for _ in range(n):
        ln = buf[o]
        out.append(parse_effect(buf[o + 1:o + 1 + ln], ext))
        o += 1 + ln
    if exact and o != len(buf):
        raise ValueError("block length mismatch")
    return out


def encode_block(effects: List[Effect]) -> bytes:
    out = bytearray([len(effects)])
    for e in effects:
        b = encode_effect(e)
        out.append(len(b))
        out += b
    return bytes(out)


# --------------------------------------------------------------------------- ripple
@dataclass
class Ripple:
    r: bytes                        # r0..r6 (7 bytes; r1 is not read by the firmware)
    w: int                          # u16 big-endian (r7,r8)
    colours: List[RGB]
    tail: bytes = b""               # unparsed extra bytes (none in the corpus)


def parse_ripple_block(buf: bytes) -> List[Ripple]:
    n = buf[0]
    o = 1
    out = []
    for _ in range(n):
        ln = buf[o]
        b = buf[o + 1:o + 1 + ln]
        o += 1 + ln
        k = b[9] if ln >= 10 else 0
        cols = [tuple(b[10 + 3 * i:13 + 3 * i]) for i in range(k)]
        used = 10 + 3 * k if ln >= 10 else 9
        out.append(Ripple(bytes(b[:7]), (b[7] << 8) | b[8], cols, bytes(b[used:])))
    if o != len(buf):
        raise ValueError("ripple block length mismatch")
    return out


def encode_ripple_block(rs: List[Ripple]) -> bytes:
    out = bytearray([len(rs)])
    for r in rs:
        b = bytearray(r.r)
        b += bytes([r.w >> 8, r.w & 255, len(r.colours)])
        for c in r.colours:
            b += bytes(c)
        b += r.tail
        out.append(len(b))
        out += b
    return bytes(out)


# --------------------------------------------------------------------------- scenes
@dataclass
class SceneH6072:
    effects: List[Effect]


@dataclass
class SceneH6072Legacy:           # sceneType 1 ("layout 0", Halloween)
    raw: bytes                      # kept verbatim, plus decoded fields below
    flags: int = 0
    rows: List[bytes] = field(default_factory=list)      # N x 5 bytes
    colours: List[RGB] = field(default_factory=list)
    reps: int = 0
    colour_bytes: int = 0


@dataclass
class SceneH60B0:
    effects: List[Effect]
    ripples: List[Ripple]
    marker: int = 0x51
    cmd: int = 0x0A


def decode_h6072(param: bytes, scene_type: int, exact: bool = True):
    if scene_type == 1:
        return decode_legacy(param)
    return SceneH6072(parse_block(param, ext=False, exact=exact))


def encode_h6072(s) -> bytes:
    if isinstance(s, SceneH6072Legacy):
        return encode_legacy(s)
    return encode_block(s.effects)


def decode_legacy(p: bytes) -> SceneH6072Legacy:
    b0 = p[0]
    cb = b0 & 15
    layout = (b0 & 0x7F) >> 4
    if layout != 0:
        raise ValueError("only legacy layout 0 is decoded")
    n = p[1]
    rows = [p[2 + 5 * i:7 + 5 * i] for i in range(n)]
    o = 2 + 5 * n
    reps = p[o]
    o += 1
    cols = []
    # reps groups of n colours, each colour = cb bytes (cb=3 -> RGB)
    cols = [tuple(p[o + cb * i:o + cb * i + 3]) for i in range((len(p) - o) // cb)]
    s = SceneH6072Legacy(p, b0, rows, cols, reps, cb)
    if encode_legacy(s) != p:
        raise ValueError("legacy re-encode mismatch")
    return s


def encode_legacy(s: SceneH6072Legacy) -> bytes:
    out = bytearray([s.flags, len(s.rows)])
    for r in s.rows:
        out += r
    out.append(s.reps)
    for c in s.colours:
        out += bytes(c)
    return bytes(out)


def decode_h60b0(p: bytes, exact: bool = True) -> SceneH60B0:
    if p[0] != 0x51:
        raise ValueError("marker 0x51 expected")
    l1 = int.from_bytes(p[1:3], "big")
    if p[3] != 0x0A:
        raise ValueError("cmd 0x0a expected")
    block = p[4:3 + l1]
    effects = parse_block(block, ext=True)
    o = 3 + l1
    l2 = int.from_bytes(p[o:o + 2], "big")
    rb = p[o + 2:o + 2 + l2]
    if o + 2 + l2 > len(p) or (exact and o + 2 + l2 != len(p)):
        raise ValueError("trailing bytes after ripple block" if exact else "ripple block cut short")
    return SceneH60B0(effects, parse_ripple_block(rb), p[0], p[3])


def encode_h60b0(s: SceneH60B0) -> bytes:
    block = encode_block(s.effects)
    rb = encode_ripple_block(s.ripples)
    return (bytes([s.marker]) + (len(block) + 1).to_bytes(2, "big") + bytes([s.cmd]) + block
            + len(rb).to_bytes(2, "big") + rb)


# --------------------------------------------------------------------------- wire (A3 framing)
def xor(b: bytes) -> int:
    x = 0
    for v in b:
        x ^= v
    return x


def a3_frames(opcode: int, data: bytes) -> List[bytes]:
    """Cut ``01 <n> <opcode> <data>`` into 20-byte a3 multi-packet frames.

    Part size is 17 bytes; ``n`` is the number of parts; part 0 has index 00, the last part ff,
    parts in between count up.  Same layout as the captured Snow stream and
    custom_components/librevee/frames.py.
    """
    total = 3 + len(data)
    n = -(-total // 17)
    if not 2 <= n <= 254:
        raise ValueError("stream needs 2..254 parts")
    stream = bytes([0x01, n, opcode]) + data
    frames = []
    for i in range(n):
        idx = 0xFF if i == n - 1 else i
        fr = bytes([0xA3, idx]) + stream[17 * i:17 * i + 17].ljust(17, b"\0")
        frames.append(fr + bytes([xor(fr)]))
    return frames


def selector(code: int) -> bytes:
    fr = bytes([0x33, 0x05, 0x04, code & 255, code >> 8]) + bytes(14)
    return fr + bytes([xor(fr)])


def b64(s: str) -> bytes:
    return base64.b64decode(s)


# --------------------------------------------------------------------------- builders
STEADY_FULL = bytes.fromhex("ffff00000000")        # corpus: 105x, steady 100 % brightness
CUSTOM_CODE = 0x0192                                # selector label used by the captured Snow DIY


def steady(level: int) -> bytes:
    """Constant brightness entry (hi == lo, no ramp); same shape as the Snow DIY layer 2."""
    return STEADY_FULL if level >= 255 else bytes([level, level, 3, 0xFF, 20, 20])


def breathe(hi: int, lo: int, ramp: int = 0xC9, hold_hi: int = 10, hold_lo: int = 10) -> bytes:
    """Time envelope entry: hold hi, ramp down to lo, hold lo, ramp back up (shape 1)."""
    return bytes([hi, lo, 1, ramp, hold_hi, hold_lo])


def make_effect(colours, *, motion=0, reverse=False, fade=0xFF, dwell=20, width=0, start=0, kind=0,
                span=1, entries=None, lum_mode=0, easing=0, move_in=(0, 0, 0x80), move_out=(0, 0, 0x80),
                priority=0, ext=None) -> Effect:
    """Build one effect layer from named fields.

    motion  0 whole-window colour steps / 1 one colour per LED / 2 blocks of ``span`` LEDs /
            3 blocks of ``span`` LEDs with smooth blends   (firmware 0x01018158 dispatch)
    fade    0xff = hard cut, 0xf6..0xfe = fast fade, <0xf6 = slow fade (see doc)
    dwell   ticks of 20 ms a colour is held (0..255)
    width   0 = whole strip, else number of LEDs lit (<=10);  start = first LED (<=9)
    move_in (mode|enable<<4, B1, B2): moving window; B2 = speed (0xff fastest), 0x80 = still
    """
    hdr = bytes([(width << 4) | start, kind, 0, span, (easing << 4) | lum_mode])
    pre = bytes([motion | (0x40 if reverse else 0), fade, dwell])
    return Effect(hdr, [bytes(e) for e in (entries or [STEADY_FULL])], pre,
                  [tuple(c) for c in colours], bytes(move_in), bytes(move_out), priority, ext)


EXT_BOTH = bytes.fromhex("00020001ff")     # H60B0: effect spans channel 0 + 1 as one strip (default)
EXT_CH0 = bytes.fromhex("010100ff")        # H60B0: channel 0 only
EXT_CH1 = bytes.fromhex("010101ff")        # H60B0: channel 1 only


def make_ripple(r0=1, r2=1, r3=0x32, r4=0x32, r5=1, r6=0x32, colours=()) -> Ripple:
    return Ripple(bytes([r0, 0, r2, r3, r4, r5, r6]), 1, [tuple(c) for c in colours])


def validate_h6072(s: SceneH6072) -> List[str]:
    """Limits taken from firmware FUN_010180e4 / FUN_01016f4c (H60B0 3.05.01); see the doc."""
    errs = []
    if not 1 <= len(s.effects) <= 10:
        errs.append("effect count must be 1..10")
    for i, e in enumerate(s.effects):
        if e.hdr[1] > 3:
            errs.append(f"effect {i}: kind > 3")
        if not e.entries or len(e.entries) > 255:
            errs.append(f"effect {i}: M out of range")
        if len(encode_effect(e)) > 255:
            errs.append(f"effect {i}: body > 255 bytes")
        if e.width > 10 or e.start > 9:
            errs.append(f"effect {i}: width/start out of range")
    if len(encode_h6072(s)) > 513:
        errs.append("scene data > 513 bytes")
    return errs


def validate_h60b0(s: SceneH60B0) -> List[str]:
    errs = []
    if not 1 <= len(s.effects) <= 10:
        errs.append("effect count must be 1..10")
    if not 1 <= len(s.ripples) <= 5:
        errs.append("ripple count must be 1..5")
    if len(s.effects) != len(s.ripples):
        errs.append("corpus always has ripples == effects")
    for i, e in enumerate(s.effects):
        if e.hdr[1] > 3:
            errs.append(f"effect {i}: kind > 3")
        if e.ext is None:
            errs.append(f"effect {i}: ext missing")
    for i, r in enumerate(s.ripples):
        if len(r.colours) > 8:
            errs.append(f"ripple {i}: > 8 colours")
    if len(encode_h60b0(s)) > 513:
        errs.append("scene data > 513 bytes")
    return errs


def h60b0_wire_5a(s: SceneH60B0) -> bytes:
    """Payload of opcode 5a: u16 len(block) | effect block | u16 len(ripple block) | ripple block.

    The catalogue ("cloud") form is 51 | u16 (len(block)+1) | 0a | block | u16 L2 | ripple block.
    """
    block = encode_block(s.effects)
    rb = encode_ripple_block(s.ripples)
    return len(block).to_bytes(2, "big") + block + len(rb).to_bytes(2, "big") + rb


def decode_5a(data: bytes) -> SceneH60B0:
    """Parse an opcode-5a payload (see ``h60b0_wire_5a``)."""
    l1 = int.from_bytes(data[0:2], "big")
    effects = parse_block(data[2:2 + l1], ext=True)
    o = 2 + l1
    l2 = int.from_bytes(data[o:o + 2], "big")
    if o + 2 + l2 > len(data):
        raise ValueError("ripple block cut short")
    return SceneH60B0(effects, parse_ripple_block(data[o + 2:o + 2 + l2]))


def stream_from_frames(frames: List[bytes]) -> Optional[Tuple[int, bytes]]:
    """Reassemble the ``a3`` multi-packet stream in `frames` into ``(opcode, data)``, or None.

    Only the first complete stream is read. The data is cut at the declared number of parts, so
    its end is padded with zeros up to a multiple of 17 (the effect grammar ignores the tail).
    """
    parts = [f for f in frames if len(f) == 20 and f[0] == 0xA3]
    if len(parts) < 2 or parts[0][1] != 0x00:
        return None
    first = parts[0][2:19]
    if first[0] != 0x01 or first[1] != len(parts):
        return None
    data = b"".join(f[2:19] for f in parts)
    return data[2], data[3:]
