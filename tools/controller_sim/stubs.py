"""Python stand-ins for the mask-ROM functions the application calls."""
from __future__ import annotations

import struct


def _fmt(sim, fmt_addr: int, args: list[int]) -> str:
    fmt = sim.cstr(fmt_addr)
    out = []
    it = iter(args)
    i = 0
    while i < len(fmt):
        c = fmt[i]
        if c != "%":
            out.append(c)
            i += 1
            continue
        j = i + 1
        while j < len(fmt) and fmt[j] in "-+ #0123456789.l":
            j += 1
        conv = fmt[j] if j < len(fmt) else ""
        spec = fmt[i:j + 1].replace("l", "")
        try:
            v = next(it)
        except StopIteration:
            v = 0
        if conv == "s":
            out.append(sim.cstr(v))
        elif conv in "dix" "Xu":
            if conv in "di" and v & 0x80000000:
                v -= 1 << 32
            out.append((spec[:-1] + ("d" if conv in "diu" else conv)) % v)
        elif conv == "c":
            out.append(chr(v & 0xFF))
        elif conv == "%":
            out.append("%")
        else:
            out.append(spec)
        i = j + 1
    return "".join(out)


def install(sim) -> None:
    S = sim.stubs

    def memcpy(sim, d, s, n, _):
        if n:
            sim.write(d, sim.read(s, n))
        return d

    def memset(sim, d, c, n, _):
        if n:
            sim.write(d, bytes([c & 0xFF]) * n)
        return d

    def memset_aeabi(sim, d, n, c, _):          # __aeabi_memset(dest, n, c)
        if n:
            sim.write(d, bytes([c & 0xFF]) * n)
        return d

    def memclr(sim, d, n, _a, _b):
        if n:
            sim.write(d, bytes(n))
        return d

    def memcmp(sim, a, b, n, _):
        x, y = sim.read(a, n), sim.read(b, n)
        return (x > y) - (x < y)

    for nm in ("__aeabi_memcpy", "__aeabi_memcpy4", "__aeabi_memcpy8"):
        S[nm] = lambda sim, d, s, n, _: memcpy(sim, d, s, n, _)
    for nm in ("__aeabi_memset", "__aeabi_memset4", "__aeabi_memset8"):
        S[nm] = memset_aeabi
    for nm in ("__aeabi_memclr", "__aeabi_memclr4", "__aeabi_memclr8"):
        S[nm] = memclr
    S["memcmp"] = memcmp
    S["_memset$wrapper"] = memset          # (dest, value, n)
    for nm in ("memcpy", "memmove"):
        S[nm] = memcpy
    S["memset"] = memset

    def ke_malloc(sim, size, _type, *_):
        return sim.alloc(size)

    S["ke_malloc"] = ke_malloc
    S["ke_free"] = lambda sim, *a: 0
    S["pvPortMalloc"] = lambda sim, size, *a: sim.alloc(size)

    def stack_args(sim, n):
        sp = sim.uc.reg_read(__import__("unicorn.arm_const", fromlist=["UC_ARM_REG_SP"]).UC_ARM_REG_SP)
        return list(struct.unpack(f"<{n}I", sim.read(sp, 4 * n)))

    def co_printf(sim, fmt, a1, a2, a3):
        sim.log_lines.append(_fmt(sim, fmt, [a1, a2, a3] + stack_args(sim, 6)))
        return 0

    S["co_printf"] = co_printf
    S["print"] = co_printf
    S["uart_putc_noint_no_wait"] = lambda sim, *a: 0

    # clock / pin-mux ROM helpers: recorded in sim.rom_calls, no state kept
    S["system_get_pclk"] = lambda sim, *a: 48_000_000
    S["system_get_sysclk"] = lambda sim, *a: 48_000_000
    for nm in ("system_set_port_mux", "system_set_port_pull", "pmu_set_pin_to_PMU", "pmu_port_set_mux"):
        S[nm] = lambda sim, *a: 0

    # interrupt masking and NVIC: single-threaded harness, nothing to do
    for nm in ("CPU_SR_Save", "CPU_SR_Restore", "NVIC_EnableIRQ", "NVIC_DisableIRQ", "NVIC_SetPriority",
               "NVIC_ClearPendingIRQ", "ke_event_set", "ke_event_clear"):
        S[nm] = lambda sim, *a: 0

    # virtual clock: rwip_time_get(&{hs, hus}) with hs in half slots of 312.5 us
    def rwip_time_get(sim, out, *_):
        hs = int(sim.now_us * 16 // 5000)
        sim.write(out, struct.pack("<II", hs & 0xFFFFFFFF, 0))
        return 0

    S["rwip_time_get"] = rwip_time_get

    # GPIO (ROM gpio_set_dir(port, bit, dir) / gpio_set_pin_value(port, bit, value))
    def gpio_dir(sim, port, bit, direction, *_):
        sim.gpio_log.append(("dir", port, bit, direction))
        return 0

    def gpio_val(sim, port, bit, value, *_):
        sim.gpio_log.append(("val", port, bit, value))
        sim.gpio_state[(port, bit)] = value
        return 0

    S["gpio_set_dir"] = gpio_dir
    S["gpio_set_pin_value"] = gpio_val
    S["gpio_get_pin_value"] = lambda sim, port, bit, *_: sim.gpio_state.get((port, bit), 0)
