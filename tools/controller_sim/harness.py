"""High-level lamp harness on top of ControllerSim.

Everything here drives the real firmware functions of the stock image (or of a patched image)
inside the emulator. Nothing talks to a device.

Addresses are for GoveeHomeHard_H60B0_3.05.01_1.00.15 (see docs/devices/custom-controller-firmware.md).
"""

from __future__ import annotations

import struct

from .sim import ControllerSim

# --- LED library (flash addresses) -----------------------------------------------------------
LED_BOARD_INIT = 0x0100E648   # builds the board records and starts the LED library
LED_WAKE = 0x0100220C         # hardware-init callback; clears the "sleeping" flag at 0x20003afa
LED_SET = 0x01002C58          # set(items, count, duration, callback, context)
LED_TICK = 0x010026F4         # engine tick (20 ms period from the board record)
LED_WRITER = 0x0100225C       # drives PWM pairs / SPI from the current-frame buffers
MIXER = 0x01026310            # mixer(out5, cct, zone)
ZONE_SET = 0x0100B9F4         # zone_set(mask, on)
ZONE_GET = 0x0100B9C0         # zone_get(zone) -> on/off
ACTOR_LOOKUP = 0x01011980     # find a registered actor by name (LightRuntime, not emulated)
POST_STATE = 0x010288E0       # post a message to the light actor
UART_REGISTER = 0x0100576C    # register_uart_callback(func, ctx)
UART_DISPATCHER = 0x0102D7C5  # stock dispatcher function (Thumb address)
UART_INIT = 0x0102D3B0        # function containing the stock registration call (bl at 0x0102D3CE)
UART_SEND = 0x0102D570        # send_frame(cmd, payload, len)
UART_SEND_RAW = 0x010057FC    # the framing call underneath UART_SEND
UART_LINK_UP = 0x0102EAC8     # returns non-zero when the link may send
LOOP_RUN = 0x01008700         # runs the registered loop tasks that are due
LOOP_ENABLED = 0x20004578
STATE_COPY = 0x20003286       # device light state (0x60 bytes)
ZONE_BYTE = 0x2000460A
CALLBACK_HEAD = 0x20004338
CUR_FRAME = 0x20003D0C        # current frame, 0x18 bytes per output
ITEM_STRIDE = 0x18
PWM_BASE = 0x500E0000
AUDIO_ENABLED = 0x20004538    # stock flag: the analysis function does work
AUDIO_RUNNING = 0x2000454A    # stock flag: consumers are called with the analysis result
AUDIO_CONFIG = 0x200031F8     # analysis configuration (3 words, copied by value into the analysis call)
AUDIO_FIFO = 0x20004558       # pointer to the PCM ring buffer the analysis reads
AUDIO_FIFO_WRITE = 0x20000DAD  # RAM-resident ring buffer write: (buf, src, len)
AUDIO_FIFO_SIZE = 8192

# LED library output ids (item byte 0xC): ring, ripple pair, bottom pair
OUT_RING, OUT_RIPPLE, OUT_BOTTOM = 0, 2, 4
ZONE_RING, ZONE_RIPPLE, ZONE_BOTTOM = 1, 2, 4
PWM_CEILING = {OUT_RIPPLE: 1700, OUT_BOTTOM: 2399}
PWM_CHANNELS = {OUT_RIPPLE: (2, 3), OUT_BOTTOM: (0, 1)}
PWM_SCALE = 2400


class LampSim(ControllerSim):
    # ------------------------------------------------------------------ start-up
    def boot_led(self) -> None:
        """Run the firmware's own LED/board initialisation and wake the LED engine."""
        self.call(LED_BOARD_INIT)
        self.call(LED_WAKE)

    def stub_light_runtime(self) -> list[tuple[int, int]]:
        """The light actor / message queue layer is not emulated. Pretend the actor exists so the
        stock handlers store the new state, and record every message they post (id, argument)."""
        posts: list[tuple[int, int]] = []
        self.replace(ACTOR_LOOKUP, lambda s, *a: 1)

        def post(s, msg, arg, *rest):
            posts.append((msg, arg))
            return 1

        self.replace(POST_STATE, post)
        return posts

    def register_uart(self, entry: int | None = None) -> None:
        """Register the stock UART dispatcher the way the firmware does at start-up.

        `entry` is the address of the function the registration call site (0x0102D3CE) branches
        to: the stock registrar, or the patch's init wrapper. Default: look at the bl at the site.
        """
        if entry is None:
            entry = self.bl_target(0x0102D3CE)
        self.call(entry, UART_DISPATCHER, 0)

    def bl_target(self, site: int) -> int:
        """Decode the Thumb-2 BL/B.W at `site`."""
        hw1, hw2 = struct.unpack("<HH", self.read(site, 4))
        s = (hw1 >> 10) & 1
        imm10 = hw1 & 0x3FF
        j1 = (hw2 >> 13) & 1
        j2 = (hw2 >> 11) & 1
        imm11 = hw2 & 0x7FF
        i1 = 1 - (j1 ^ s)
        i2 = 1 - (j2 ^ s)
        off = (s << 24) | (i1 << 23) | (i2 << 22) | (imm10 << 12) | (imm11 << 1)
        if s:
            off -= 1 << 25
        return site + 4 + off

    def record_sent_frames(self) -> list[tuple[int, bytes]]:
        """Make the UART send path always ready and capture what it would put on the wire."""
        sent: list[tuple[int, bytes]] = []
        self.replace(UART_LINK_UP, lambda s, *a: 1)

        def raw(s, r0, cmd_word, payload, ln):
            sent.append((cmd_word & 0xFF, s.read(payload, ln) if ln else b""))
            return 0

        self.replace(UART_SEND_RAW, raw)
        return sent

    # ------------------------------------------------------------------ UART
    def uart(self, cmd: int, payload: bytes = b"", channel: int = 0) -> None:
        """Deliver one received frame to every registered UART callback, in list order."""
        buf = self.scratch(payload if payload else b"\0")
        node = self.u32(CALLBACK_HEAD)
        while node:
            func, ctx, nxt = struct.unpack("<III", self.read(node, 12))
            if func:
                self.call(func, channel, cmd, buf, len(payload), ctx)
            node = nxt

    def run_tasks(self, ms: int = 20, steps: int = 1) -> None:
        """Advance the virtual clock and run the due loop tasks (the firmware's own scheduler)."""
        self.set_u8(LOOP_ENABLED, 1)       # the firmware sets this when its scheduler starts
        for _ in range(steps):
            self.now_us += ms * 1000
            self.call(LOOP_RUN)

    def tick(self, ms: int = 20) -> None:
        """Advance the clock and run the LED engine tick once."""
        self.now_us += ms * 1000
        self.call(LED_TICK)

    # ------------------------------------------------------------------ LED library
    @staticmethod
    def item(out_id: int, data: bytes, gains: tuple[int, int] = (255, 255), blend: int = 100,
             immediate: bool = True) -> tuple[bytes, bytes]:
        """One set-API item (stride 0x18) plus its data. The data pointer is filled in by submit()."""
        it = bytearray(ITEM_STRIDE)
        it[0] = 0xFF if immediate else 0
        it[0xC] = out_id
        it[0xD] = blend
        it[0xE], it[0xF] = gains
        struct.pack_into("<I", it, 0x10, len(data))
        return bytes(it), bytes(data)

    def submit(self, items: list[tuple[bytes, bytes]], duration: int = 0, entry: int = LED_SET) -> int:
        """Call the set API; `entry` is the function to call (default the set function itself;
        pass render_entry() to go the way the stock renderer does)."""
        blob = bytearray()
        for it, data in items:
            ptr = self.scratch(data)
            b = bytearray(it)
            struct.pack_into("<I", b, 0x14, ptr)
            blob += b
        return self.call(entry, self.scratch(bytes(blob)), len(items), duration, 0, 0)

    def render_entry(self) -> int:
        """What the stock renderer's first set call (0x01027324) calls in this image: the LED set
        function itself in the stock image, the patch's gate in a patched one."""
        return self.bl_target(0x01027324)

    def frame_item(self, out_id: int) -> tuple[int, int, bytes]:
        """(gain0, gain1, data) of the current frame of output slot `out_id` (record index id//2)."""
        idx = out_id // 2
        rec = self.read(CUR_FRAME + idx * ITEM_STRIDE, ITEM_STRIDE)
        ln, ptr = struct.unpack_from("<II", rec, 0x10)
        return rec[0xE], rec[0xF], self.read(ptr, ln)

    def ring_slots(self) -> list[tuple[int, int, int]]:
        data = self.frame_item(OUT_RING)[2]
        return [tuple(data[i:i + 3]) for i in range(0, 24, 3)]

    def pwm_regs(self, ch: int) -> tuple[int, int]:
        """(total_count, high_count) last written to PWM channel `ch` (active-low output)."""
        base = PWM_BASE + ch * 16
        return self.mmio_regs.get(base + 8, 0), self.mmio_regs.get(base + 4, 0)

    def pwm_duty(self, ch: int) -> int:
        """Duty in 0..2400 counts that the channel was programmed for (rounded)."""
        total, high = self.pwm_regs(ch)
        if not total:
            return 0
        return round(PWM_SCALE * (total - high) / total)

    @staticmethod
    def expected_high(total: int, ceiling: int, gain: int) -> int:
        duty = ceiling * gain // 255
        return total * (PWM_SCALE - duty) // PWM_SCALE

    # ------------------------------------------------------------------ mixer and zones
    def mixer(self, cct: int, zone: int) -> bytes:
        out = self.scratch(bytes(8))
        self.call(MIXER, out, cct, zone)
        return self.read(out, 5)

    def zone_set(self, mask: int, on: bool) -> None:
        self.call(ZONE_SET, mask, 1 if on else 0)

    def zone_state(self) -> int:
        return self.u8(ZONE_BYTE) & 7

    def set_zone_state(self, bits: int) -> None:
        self.set_u8(ZONE_BYTE, (self.u8(ZONE_BYTE) & ~7) | bits)

    # ------------------------------------------------------------------ microphone analysis
    def mic_setup(self) -> None:
        """Give the stock audio analysis a PCM ring buffer and switch it on, as the stock code does
        when a music mode starts (the I2S/DMA side that normally fills the buffer is not emulated)."""
        data = self.scratch(bytes(AUDIO_FIFO_SIZE))
        fifo = self.scratch(bytes(0x20))
        self.write(fifo, struct.pack("<5I", AUDIO_FIFO_SIZE, 0, 0, 0, data))
        self.write(AUDIO_FIFO, struct.pack("<I", fifo))
        self.set_u8(AUDIO_ENABLED, 1)
        self.set_u8(AUDIO_RUNNING, 1)
        # word 0: mode 0; word 1: spectrum + beat analysis on, thresholds 100 / 100
        self.write(AUDIO_CONFIG, bytes([0, 0, 0x20, 0, 3, 100, 100, 0, 0, 0, 0, 0]))
        self.mic_fifo = fifo

    def mic_feed(self, samples: list[int]) -> None:
        """Append signed 16-bit PCM samples to the ring buffer (through the firmware's own writer)."""
        pcm = struct.pack(f"<{len(samples)}h", *samples)
        self.call(AUDIO_FIFO_WRITE, self.mic_fifo, self.scratch(pcm), len(pcm))
