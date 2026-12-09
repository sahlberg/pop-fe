"""Minimal R3000A interpreter that runs a PS1 guest forward from a RAM dump and
logs what it does: every call (jal/jalr), every hardware-register access
(0x1F801000..0x1F802FFF), every BIOS call (A0/B0/C0), and anything it cannot
emulate (GTE, syscall, break, reads of registers that were never defined).

Purpose (MKT 2026-12-09): the PSP dies in the first fight tick after the
fight-frame flip.  Start from the run-11 trap dump (guest frozen at the
fight frame's DrawOTag) and see, in order, what the game touches next.

    python3 r3ktrace.py ram.bin scratch.bin --pc 0x80041848 --sp 0x801fffe8 \
        --gp 0x800ba4c4 --reg s0=0x80032138 ... [--max 2000000] [--stop 0x8009c254]

Not cycle-accurate; interrupts are not delivered.  Hardware reads return
values from --io (addr=value) or 0, and are logged so the caller can judge.
"""
import argparse, struct, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dd2verify import dis
from collections import Counter

REGN = ['zero', 'at', 'v0', 'v1', 'a0', 'a1', 'a2', 'a3', 't0', 't1', 't2', 't3', 't4', 't5', 't6', 't7',
        's0', 's1', 's2', 's3', 's4', 's5', 's6', 's7', 't8', 't9', 'k0', 'k1', 'gp', 'sp', 'fp', 'ra']
IONAME = {
    0x1F801070: 'I_STAT', 0x1F801074: 'I_MASK', 0x1F8010F0: 'DPCR', 0x1F8010F4: 'DICR',
    0x1F801810: 'GP0/GPUREAD', 0x1F801814: 'GP1/GPUSTAT', 0x1F801820: 'MDEC0', 0x1F801824: 'MDEC1',
    0x1F801800: 'CD0', 0x1F801801: 'CD1', 0x1F801802: 'CD2', 0x1F801803: 'CD3',
    0x1F801040: 'JOY_DATA', 0x1F801044: 'JOY_STAT', 0x1F801048: 'JOY_MODE', 0x1F80104A: 'JOY_CTRL',
}
for ch, nm in enumerate(['MDECin', 'MDECout', 'GPU', 'CDROM', 'SPU', 'PIO', 'OTC']):
    for off, f in ((0, 'MADR'), (4, 'BCR'), (8, 'CHCR')):
        IONAME[0x1F801080 + ch * 16 + off] = f'D{ch}_{f}({nm})'
for t in range(3):
    for off, f in ((0, 'CNT'), (4, 'MODE'), (8, 'TGT')):
        IONAME[0x1F801100 + t * 16 + off] = f'T{t}_{f}'


def ioname(a):
    if a in IONAME: return IONAME[a]
    if 0x1F801C00 <= a < 0x1F802000:
        o = a - 0x1F801C00
        if o < 0x180: return f'SPU_V{o // 16}+{o % 16:x}'
        return f'SPU_{0x1C00 + o:04x}'
    return f'IO_{a:08x}'


class Stop(Exception):
    pass


class CPU:
    def __init__(self, ram, scratch, io_values, log):
        self.ram = bytearray(ram)
        self.scr = bytearray(scratch[:0x400].ljust(0x400, b'\0'))
        self.r = [0] * 32
        self.defined = [False] * 32
        self.defined[0] = True
        self.hi = self.lo = 0
        self.pc = 0
        self.io_values = io_values
        self.log = log
        self.pending = None          # (reg, value) load delay
        self.n = 0
        self.calls = Counter()
        self.io = []
        self.cop0 = {12: 0x40000401, 13: 0, 14: 0}
        self.win = None
        self.gte_nop = False
        self.gte_ops = 0
        self.watch = None            # stop at the first store of this value
        self.watch_addr = None
        self.watch_hits = 0
        self.watch_max = 1 << 30
        self.pokes = {}              # pc -> (addr, value) written when pc is reached

    # ---- memory
    def phys(self, a):
        a &= 0xFFFFFFFF
        seg = a >> 29
        if seg in (4, 5): a &= 0x1FFFFFFF      # kseg0/kseg1
        return a

    def rd(self, a, size, pc):
        v = self._rd(a, size, pc)
        if self.win and self.win[0] <= self.n <= self.win[1] and a != pc:
            self.log(f'{"":9s}          LD{size*8:<2} [{a:08x}] -> {v:0{size*2}x}')
        return v

    def _rd(self, a, size, pc):
        p = self.phys(a)
        if p < 0x800000:
            p &= 0x1FFFFF
            return int.from_bytes(self.ram[p:p + size], 'little')
        if 0x1F800000 <= p < 0x1F800400:
            o = p - 0x1F800000
            return int.from_bytes(self.scr[o:o + size], 'little')
        if 0x1F801000 <= p < 0x1F803000:
            v = self.io_values.get(p, 0)
            self.io.append((self.n, pc, 'R', p, size, v))
            self.log(f'{self.n:9d} {pc:08x} IO RD{size*8:<2} {ioname(p):22s} -> {v:08x}')
            return v & ((1 << (size * 8)) - 1)
        if 0x1FC00000 <= p < 0x1FC80000:
            self.log(f'{self.n:9d} {pc:08x} BIOS ROM read {a:08x}')
            return 0
        raise Stop(f'read from unmapped {a:08x} at {pc:08x}')

    def wr(self, a, size, v, pc):
        p = self.phys(a)
        v &= (1 << (size * 8)) - 1
        if self.win and self.win[0] <= self.n <= self.win[1]:
            self.log(f'{"":9s}          ST{size*8:<2} [{a:08x}] <- {v:0{size*2}x}')
        if self.watch_addr is not None and (a & ~3) <= self.watch_addr < (a & ~3) + 4 + (size == 4) * 0 and \
                (self.phys(a) & ~3) == (self.phys(self.watch_addr) & ~3):
            self.log(f'{self.n:9d} {pc:08x} WATCH ST{size*8} [{a:08x}] <- {v:0{size*2}x}  ra={self.r[31]:08x}')
            self.watch_hits += 1
            if self.watch_hits >= self.watch_max: raise Stop(f'watch address hit {self.watch_hits} times')
        if self.watch is not None and size == 4 and v == self.watch:
            raise Stop(f'watched value {v:08x} stored to {a:08x} at {pc:08x}')
        if self.cop0[12] & 0x10000:            # IsC: cache isolated, writes go nowhere
            return
        if p < 0x800000:
            p &= 0x1FFFFF
            self.ram[p:p + size] = v.to_bytes(size, 'little')
            return
        if 0x1F800000 <= p < 0x1F800400:
            o = p - 0x1F800000
            self.scr[o:o + size] = v.to_bytes(size, 'little')
            return
        if 0x1F801000 <= p < 0x1F803000:
            self.io.append((self.n, pc, 'W', p, size, v))
            self.log(f'{self.n:9d} {pc:08x} IO WR{size*8:<2} {ioname(p):22s} <- {v:08x}')
            return
        if p == 0x1FFE0130:                    # cache control
            self.log(f'{self.n:9d} {pc:08x} CACHECTL <- {v:08x}')
            return
        raise Stop(f'write to unmapped {a:08x} at {pc:08x}')

    # ---- registers
    def g(self, i, pc):
        if not self.defined[i]:
            self.log(f'{self.n:9d} {pc:08x} WARN read of undefined ${REGN[i]}')
            self.defined[i] = True
        return self.r[i]

    def s(self, i, v):
        if i:
            self.r[i] = v & 0xFFFFFFFF
            self.defined[i] = True

    # ---- BIOS HLE (only what a game tick plausibly uses)
    def bios(self, vec, fn, pc_from):
        a = [self.r[4], self.r[5], self.r[6], self.r[7]]
        name = f'{vec:02X}:{fn:02X}h'
        self.calls[name] += 1
        self.log(f'{self.n:9d} {pc_from:08x} BIOS {name} a0={a[0]:08x} a1={a[1]:08x} a2={a[2]:08x} a3={a[3]:08x}')
        ret = 0
        if vec == 0xA0 and fn == 0x2A:          # memcpy
            for k in range(a[2]): self.wr(a[0] + k, 1, self.rd(a[1] + k, 1, pc_from), pc_from)
            ret = a[0]
        elif vec == 0xA0 and fn == 0x2B:        # memset
            for k in range(a[2]): self.wr(a[0] + k, 1, a[1], pc_from)
            ret = a[0]
        elif vec == 0xA0 and fn == 0x28:        # bzero
            for k in range(a[1]): self.wr(a[0] + k, 1, 0, pc_from)
            ret = a[0]
        elif (vec, fn) in ((0xB0, 0x17), (0xB0, 0x18)):   # ReturnFromException etc.
            raise Stop(f'BIOS {name} from {pc_from:08x}')
        elif vec == 0xA0 and fn in (0x3F,):     # printf
            pass
        else:
            self.log(f'           (BIOS {name} not emulated, returns 0)')
        self.s(2, ret)
        return self.r[31]

    # ---- execution
    def exe(self, x, pc):
        op, rs, rt, rd, sa, fn = x >> 26, (x >> 21) & 31, (x >> 16) & 31, (x >> 11) & 31, (x >> 6) & 31, x & 63
        imm = x & 0xFFFF
        simm = imm - 0x10000 if imm & 0x8000 else imm
        g = lambda i: self.g(i, pc)
        u32 = lambda v: v & 0xFFFFFFFF
        sgn = lambda v: v - (1 << 32) if v & 0x80000000 else v
        nxt = pc + 4
        target = None              # branch/jump target (taken)
        load = None
        if op == 0:
            if fn == 0x00: self.s(rd, g(rt) << sa)
            elif fn == 0x02: self.s(rd, g(rt) >> sa)
            elif fn == 0x03: self.s(rd, sgn(g(rt)) >> sa)
            elif fn == 0x04: self.s(rd, g(rt) << (g(rs) & 31))
            elif fn == 0x06: self.s(rd, g(rt) >> (g(rs) & 31))
            elif fn == 0x07: self.s(rd, sgn(g(rt)) >> (g(rs) & 31))
            elif fn == 0x08: target = g(rs)
            elif fn == 0x09:
                target = g(rs); self.s(rd, pc + 8)
                self.calls[target] += 1
                self.log(f'{self.n:9d} {pc:08x} CALLR {target:08x}')
            elif fn == 0x0C: raise Stop(f'syscall at {pc:08x} a0={self.r[4]:x}')
            elif fn == 0x0D: raise Stop(f'break at {pc:08x}')
            elif fn == 0x10: self.s(rd, self.hi)
            elif fn == 0x11: self.hi = g(rs)
            elif fn == 0x12: self.s(rd, self.lo)
            elif fn == 0x13: self.lo = g(rs)
            elif fn == 0x18:
                p = sgn(g(rs)) * sgn(g(rt)); self.lo, self.hi = u32(p), u32(p >> 32)
            elif fn == 0x19:
                p = g(rs) * g(rt); self.lo, self.hi = u32(p), u32(p >> 32)
            elif fn == 0x1A:
                n, d = sgn(g(rs)), sgn(g(rt))
                if d == 0: self.lo, self.hi = (1 if n < 0 else 0xFFFFFFFF), u32(n)
                else:
                    q = abs(n) // abs(d); q = -q if (n < 0) != (d < 0) else q
                    self.lo, self.hi = u32(q), u32(n - q * d)
            elif fn == 0x1B:
                n, d = g(rs), g(rt)
                if d == 0: self.lo, self.hi = 0xFFFFFFFF, n
                else: self.lo, self.hi = n // d, n % d
            elif fn in (0x20, 0x21): self.s(rd, g(rs) + g(rt))
            elif fn in (0x22, 0x23): self.s(rd, g(rs) - g(rt))
            elif fn == 0x24: self.s(rd, g(rs) & g(rt))
            elif fn == 0x25: self.s(rd, g(rs) | g(rt))
            elif fn == 0x26: self.s(rd, g(rs) ^ g(rt))
            elif fn == 0x27: self.s(rd, ~(g(rs) | g(rt)))
            elif fn == 0x2A: self.s(rd, 1 if sgn(g(rs)) < sgn(g(rt)) else 0)
            elif fn == 0x2B: self.s(rd, 1 if g(rs) < g(rt) else 0)
            else: raise Stop(f'unknown SPECIAL {x:08x} at {pc:08x}')
        elif op == 1:
            v = sgn(g(rs)); link = rt & 0x10
            take = (v >= 0) if rt & 1 else (v < 0)
            if link: self.s(31, pc + 8)
            if take: target = pc + 4 + (simm << 2)
        elif op in (2, 3):
            target = (pc & 0xF0000000) | ((x & 0x3FFFFFF) << 2)
            if op == 3:
                self.s(31, pc + 8)
                self.calls[target] += 1
                self.log(f'{self.n:9d} {pc:08x} CALL  {target:08x}')
        elif op == 4:
            if g(rs) == g(rt): target = pc + 4 + (simm << 2)
        elif op == 5:
            if g(rs) != g(rt): target = pc + 4 + (simm << 2)
        elif op == 6:
            if sgn(g(rs)) <= 0: target = pc + 4 + (simm << 2)
        elif op == 7:
            if sgn(g(rs)) > 0: target = pc + 4 + (simm << 2)
        elif op in (8, 9): self.s(rt, g(rs) + simm)
        elif op == 10: self.s(rt, 1 if sgn(g(rs)) < simm else 0)
        elif op == 11: self.s(rt, 1 if g(rs) < u32(simm) else 0)
        elif op == 12: self.s(rt, g(rs) & imm)
        elif op == 13: self.s(rt, g(rs) | imm)
        elif op == 14: self.s(rt, g(rs) ^ imm)
        elif op == 15: self.s(rt, imm << 16)
        elif op == 16:
            if rs == 0: load = (rt, self.cop0.get(rd, 0))
            elif rs == 4:
                self.cop0[rd] = g(rt)
                if rd == 12: self.log(f'{self.n:9d} {pc:08x} SR <- {g(rt):08x}')
            elif rs == 16 and fn == 0x10:
                sr = self.cop0[12]; self.cop0[12] = (sr & ~0xF) | ((sr >> 2) & 0xF)
            else: raise Stop(f'COP0 {x:08x} at {pc:08x}')
        elif op in (18, 50, 58):
            if not self.gte_nop:
                raise Stop(f'GTE {x:08x} at {pc:08x}')
            # --gte-nop: GTE commands do nothing, mfc2/cfc2/lwc2 give 0, swc2 stores 0.
            # Control flow through 3D code mostly survives; geometry results do not.
            self.gte_ops += 1
            if op == 18 and rs in (0, 2): load = (rt, 0)
            elif op == 58: self.wr(u32(g(rs) + simm), 4, 0, pc)
        elif op in (0x20, 0x21, 0x23, 0x24, 0x25):
            a = u32(g(rs) + simm)
            size = {0x20: 1, 0x24: 1, 0x21: 2, 0x25: 2, 0x23: 4}[op]
            if size > 1 and a & (size - 1): raise Stop(f'unaligned load {a:08x} at {pc:08x}')
            v = self.rd(a, size, pc)
            if op == 0x20 and v & 0x80: v -= 0x100
            if op == 0x21 and v & 0x8000: v -= 0x10000
            load = (rt, u32(v))
        elif op in (0x22, 0x26):                       # lwl / lwr
            a = u32(g(rs) + simm); w = self.rd(a & ~3, 4, pc); sh = a & 3
            cur = self.pending[1] if self.pending and self.pending[0] == rt else self.r[rt]
            if op == 0x22:
                mask = 0x00FFFFFF >> (sh * 8); v = (cur & mask) | (w << (24 - sh * 8))
            else:
                mask = 0xFFFFFF00 << ((3 - sh) * 8); v = (cur & mask) | (w >> (sh * 8))
            load = (rt, u32(v))
        elif op in (0x28, 0x29, 0x2B):
            a = u32(g(rs) + simm); size = {0x28: 1, 0x29: 2, 0x2B: 4}[op]
            if size > 1 and a & (size - 1): raise Stop(f'unaligned store {a:08x} at {pc:08x}')
            self.wr(a, size, g(rt), pc)
        elif op in (0x2A, 0x2E):                       # swl / swr
            a = u32(g(rs) + simm); w = self.rd(a & ~3, 4, pc); sh = a & 3; v = g(rt)
            if op == 0x2A:
                mask = 0xFFFFFF00 << (sh * 8); nv = (w & u32(mask)) | (v >> (24 - sh * 8))
            else:
                mask = 0x00FFFFFF >> ((3 - sh) * 8); nv = (w & mask) | u32(v << (sh * 8))
            self.wr(a & ~3, 4, nv, pc)
        else:
            raise Stop(f'unknown op {x:08x} at {pc:08x}')
        return target, load


def run(cpu, pc, maxn, stops):
    cpu.pc = pc
    delay_target = None
    while cpu.n < maxn:
        if cpu.pc in stops:
            raise Stop(f'reached stop {cpu.pc:08x}')
        if cpu.pc in cpu.pokes:                  # stand in for an ISR: force a word when pc is reached
            pa, pv = cpu.pokes[cpu.pc]; cpu.wr(pa, 4, pv, cpu.pc)
        if cpu.pc & 0x1FFFFFFF in (0xA0, 0xB0, 0xC0):
            if cpu.pending:
                r, v = cpu.pending; cpu.pending = None; cpu.s(r, v)
            vec = cpu.pc & 0xFF
            cpu.pc = cpu.bios(vec, cpu.r[9], cpu.r[31] - 8)
            continue
        cur = cpu.pc
        x = cpu.rd(cur, 4, cur)
        cpu.n += 1
        if cpu.win and cpu.win[0] <= cpu.n <= cpu.win[1]:
            cpu.log(f'{cpu.n:9d} {cur:08x} {x:08x}  {dis(x, cur)}')
        target, load = cpu.exe(x, cur)
        # load delay: the previous load becomes visible after this instruction
        if cpu.pending:
            r, v = cpu.pending; cpu.pending = None
            if not (load and load[0] == r):
                cpu.s(r, v)
        if load and load[0]:
            cpu.pending = load
        if delay_target is not None:
            cpu.pc = delay_target; delay_target = None
        else:
            cpu.pc = cur + 4
        if target is not None:
            delay_target = target


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('ram'); ap.add_argument('scratch')
    ap.add_argument('--pc', type=lambda s: int(s, 0), required=True)
    ap.add_argument('--sp', type=lambda s: int(s, 0), required=True)
    ap.add_argument('--gp', type=lambda s: int(s, 0), required=True)
    ap.add_argument('--reg', action='append', default=[])
    ap.add_argument('--io', action='append', default=[])
    ap.add_argument('--max', type=int, default=3_000_000)
    ap.add_argument('--stop', action='append', default=[])
    ap.add_argument('--window', help='from:to instruction indices to trace fully')
    ap.add_argument('--poke-at', action='append', default=[], help='PC=ADDR:VAL, store VAL at ADDR whenever PC is reached (fake an ISR)')
    ap.add_argument('--watch-addr', type=lambda s: int(s, 0), help='log every store into this word')
    ap.add_argument('--watch-max', type=int, default=1 << 30, help='stop after this many --watch-addr hits')
    ap.add_argument('--dump-ram', help='write the final 2 MB of RAM here')
    ap.add_argument('--gte-nop', action='store_true', help='treat GTE ops as no-ops instead of stopping')
    ap.add_argument('--watch-value', type=lambda s: int(s, 0), help='stop at the first 32-bit store of this value')
    a = ap.parse_args()
    ram = open(a.ram, 'rb').read(); scr = open(a.scratch, 'rb').read()
    io = {int(k, 0): int(v, 0) for k, v in (s.split('=') for s in a.io)}
    out = sys.stdout
    cpu = CPU(ram, scr, io, lambda s: print(s, file=out))
    cpu.s(29, a.sp); cpu.s(28, a.gp)
    for s in a.reg:
        k, v = s.split('='); cpu.s(REGN.index(k), int(v, 0))
    stops = {int(s, 0) for s in a.stop}
    if a.window: cpu.win = tuple(int(v) for v in a.window.split(':'))
    cpu.gte_nop = a.gte_nop
    cpu.watch = a.watch_value
    cpu.watch_addr = a.watch_addr; cpu.watch_max = a.watch_max
    for s_ in a.poke_at:
        k, v = s_.split('='); ad, val = v.split(':')
        cpu.pokes[int(k, 0)] = (int(ad, 0), int(val, 0))
    try:
        run(cpu, a.pc, a.max, stops)
        print(f'--- max instructions reached ({cpu.n}) at pc {cpu.pc:08x}')
    except Stop as e:
        print(f'--- STOP after {cpu.n} instructions: {e}')
    if cpu.gte_nop: print(f'--- GTE ops skipped: {cpu.gte_ops}')
    if a.dump_ram: open(a.dump_ram, 'wb').write(cpu.ram)
    print('--- top calls:', ', '.join(f'{k:08x}x{v}' if isinstance(k, int) else f'{k}x{v}' for k, v in cpu.calls.most_common(25)))


if __name__ == '__main__':
    main()
