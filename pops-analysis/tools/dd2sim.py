"""Interpret a patched stub and report what it actually writes to GP0.

Disassembly proves the instructions are the ones intended; it does not prove
the loop runs twenty times.  That distinction is exactly what cost a hardware
cycle on 2026-08-16, so this executes the stub -- with correct delay-slot
semantics -- and decodes the GP0 fill-rectangle commands it emits.

    python3 dd2sim.py ../../ppf/SCUS-94350-psp-none.ppf 5

prints the cells that a frame count of 5 would paint.
"""
import os, sys, struct
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import ppf as ppflib
from dd2verify import img_to_va, dis, TADDR, EXEHDR

GP0 = 0x1F801810
VS_ENTRY_SITE = 0x80069504
VS_RET = 0x8006950c
FLUSHCACHE = 0x800688b4
INRACE = 0x80079afc
D_FRM = 0x80010D98
SP0 = 0x801FFF00


class Cpu:
    def __init__(self, img):
        self.img = img
        self.ram = {}
        self.r = [0] * 32
        self.gp0 = []
        self.hi = self.lo = 0
        self.hooks = {}   # addr -> fn(cpu) returning the new pc

    def load(self, a):
        a &= 0xFFFFFFFF
        if a in self.ram:
            return self.ram[a]
        fo = a - TADDR + EXEHDR
        if 0 <= fo < len(self.img) - 3:
            return struct.unpack_from('<I', self.img, fo)[0]
        return 0

    def store(self, a, v):
        a &= 0xFFFFFFFF
        v &= 0xFFFFFFFF
        if a == GP0:
            self.gp0.append(v)
        else:
            self.ram[a] = v

    def step(self, pc):
        """Execute one instruction; return (next_pc, branch_target_or_None)."""
        w = self.load(pc)
        op, rs, rt, rd, sa, fn = (w >> 26, (w >> 21) & 31, (w >> 16) & 31,
                                  (w >> 11) & 31, (w >> 6) & 31, w & 63)
        imm = w & 0xFFFF
        simm = imm - 0x10000 if imm & 0x8000 else imm
        R = self.r
        def setr(i, v):
            if i:
                R[i] = v & 0xFFFFFFFF
        tgt = None
        if op == 0:
            if fn == 0x00: setr(rd, R[rt] << sa)
            elif fn == 0x02: setr(rd, R[rt] >> sa)
            elif fn == 0x03: setr(rd, (R[rt] if R[rt] < 0x80000000 else R[rt] - (1 << 32)) >> sa)
            elif fn == 0x08: tgt = R[rs]
            elif fn == 0x09: setr(rd or 31, pc + 8); tgt = R[rs]
            elif fn == 0x21: setr(rd, R[rs] + R[rt])
            elif fn == 0x23: setr(rd, R[rs] - R[rt])
            elif fn == 0x24: setr(rd, R[rs] & R[rt])
            elif fn == 0x25: setr(rd, R[rs] | R[rt])
            elif fn == 0x27: setr(rd, ~(R[rs] | R[rt]))
            elif fn == 0x2a: setr(rd, int((R[rs] ^ 0x80000000) < (R[rt] ^ 0x80000000)))
            elif fn == 0x2b: setr(rd, int(R[rs] < R[rt]))
            elif fn == 0x10: setr(rd, self.hi)          # mfhi
            elif fn == 0x12: setr(rd, self.lo)          # mflo
            elif fn in (0x18, 0x19):                     # mult / multu
                a, b = R[rs], R[rt]
                if fn == 0x18:
                    a = a - (1 << 32) if a & 0x80000000 else a
                    b = b - (1 << 32) if b & 0x80000000 else b
                p = (a * b) & 0xFFFFFFFFFFFFFFFF
                self.hi, self.lo = (p >> 32) & 0xFFFFFFFF, p & 0xFFFFFFFF
            else: raise NotImplementedError(f'{pc:#x} {dis(w, pc)}')
        elif op in (0x08, 0x09): setr(rt, R[rs] + simm)
        elif op == 0x0a: setr(rt, int((R[rs] ^ 0x80000000) < ((simm & 0xFFFFFFFF) ^ 0x80000000)))
        elif op == 0x0b: setr(rt, int(R[rs] < (simm & 0xFFFFFFFF)))
        elif op == 0x0c: setr(rt, R[rs] & imm)
        elif op == 0x0d: setr(rt, R[rs] | imm)
        elif op == 0x0e: setr(rt, R[rs] ^ imm)
        elif op == 0x0f: setr(rt, imm << 16)
        elif op == 0x23: setr(rt, self.load(R[rs] + simm))
        elif op == 0x24: setr(rt, (self.load((R[rs] + simm) & ~3) >> (((R[rs] + simm) & 3) * 8)) & 0xFF)
        elif op == 0x20:                                   # lb
            a = R[rs] + simm
            b = (self.load(a & ~3) >> ((a & 3) * 8)) & 0xFF
            setr(rt, b - 256 if b & 0x80 else b)
        elif op == 0x21:                                   # lh
            a = R[rs] + simm
            h = (self.load(a & ~3) >> ((a & 2) * 8)) & 0xFFFF
            setr(rt, h - 0x10000 if h & 0x8000 else h)
        elif op == 0x25:                                   # lhu
            a = R[rs] + simm
            setr(rt, (self.load(a & ~3) >> ((a & 2) * 8)) & 0xFFFF)
        elif op == 0x28:                                   # sb
            a = R[rs] + simm; sh = (a & 3) * 8
            old = self.load(a & ~3)
            self.store(a & ~3, (old & ~(0xFF << sh)) | ((R[rt] & 0xFF) << sh))
        elif op == 0x29:                                   # sh
            a = R[rs] + simm; sh = (a & 2) * 8
            old = self.load(a & ~3)
            self.store(a & ~3, (old & ~(0xFFFF << sh)) | ((R[rt] & 0xFFFF) << sh))
        elif op == 0x2b: self.store(R[rs] + simm, R[rt])
        elif op == 0x02: tgt = ((pc + 4) & 0xF0000000) | (w & 0x3FFFFFF) << 2
        elif op == 0x03:
            R[31] = pc + 8
            tgt = ((pc + 4) & 0xF0000000) | (w & 0x3FFFFFF) << 2
        elif op == 0x04: tgt = pc + 4 + simm * 4 if R[rs] == R[rt] else None
        elif op == 0x05: tgt = pc + 4 + simm * 4 if R[rs] != R[rt] else None
        elif op == 0x06: tgt = pc + 4 + simm * 4 if R[rs] == 0 or R[rs] >= 0x80000000 else None
        elif op == 0x07: tgt = pc + 4 + simm * 4 if 0 < R[rs] < 0x80000000 else None
        elif op == 0x01:                          # BCOND: rt picks the flavour
            neg = R[rs] >= 0x80000000
            take = neg if (rt & 1) == 0 else not neg      # bltz : bgez
            if rt & 0x10: R[31] = pc + 8                  # ...al
            tgt = pc + 4 + simm * 4 if take else None
        else: raise NotImplementedError(f'{pc:#x} {dis(w, pc)}')
        return pc + 4, tgt

    def run(self, pc, stop, limit=4000000):
        """Delay slots: on a taken branch/jump the NEXT instruction still runs.
        A branch in a delay slot is reported -- that is the bug this catches."""
        n = 0
        while n < limit:
            if pc == stop:
                return n
            if pc == FLUSHCACHE:                  # stubbed: POPS intercepts it
                pc = self.r[31]
                continue
            if pc in self.hooks:                  # caller-supplied intercept
                pc = self.hooks[pc](self)
                continue
            nxt, tgt = self.step(pc)
            if tgt is not None:
                _, tgt2 = self.step(nxt)          # the delay slot
                if tgt2 is not None:
                    print(f'  !! branch/jump in the delay slot at {nxt:#010x}: '
                          f'{dis(self.load(nxt), nxt)}')
                pc = tgt
            else:
                pc = nxt
            n += 1
        raise RuntimeError(f'no exit after {limit} instructions (pc={pc:#x})')


def main(path, frame):
    img = bytearray(open(os.path.join(HERE, '..', 'DD2_EXE.bin'), 'rb').read())
    for off, data in ppflib.decode(path)['recs']:
        for k, b in enumerate(data):
            va = img_to_va(off + k)
            img[va - TADDR + EXEHDR] = b

    cpu = Cpu(img)
    cpu.r[29] = SP0
    cpu.r[31] = VS_RET
    cpu.ram[INRACE] = 1                       # pretend a race is running
    cpu.ram[D_FRM] = frame - 1                # the stub increments first
    # the hook site: `j stub` with the displaced `lui $v0, 0x8008` in the slot
    entry = ((VS_ENTRY_SITE + 4) & 0xF0000000) | (cpu.load(VS_ENTRY_SITE) & 0x3FFFFFF) << 2
    cpu.r[2] = cpu.load(VS_ENTRY_SITE + 4) & 0xFFFF0000   # what the lui leaves
    print(f'{os.path.basename(path)}  frame={frame}  stub entry {entry:#010x}')
    n = cpu.run(entry, VS_RET)
    print(f'  {n} instructions, {len(cpu.gp0)} GP0 words, '
          f'$v0 on exit = {cpu.r[2]:#010x}')

    # decode the GP0 stream as fill-rectangle triples
    fills, i = [], 0
    g = cpu.gp0
    while i + 2 < len(g):
        if g[i] >> 24 != 0x02:
            print(f'  !! not a fill command at word {i}: {g[i]:#010x}'); break
        y, x = g[i+1] >> 16, g[i+1] & 0xFFFF
        h, wd = g[i+2] >> 16, g[i+2] & 0xFFFF
        fills.append((g[i] & 0xFFFFFF, x, y, wd, h))
        i += 3
    print(f'  {len(fills)} fills')
    strips = [f for f in fills if f[3] > 64]
    cells = [f for f in fills if f[3] <= 64]
    for c, x, y, wd, h in strips:
        print(f'    strip  colour {c:06x}  x={x:<4} y={y:<4} {wd}x{h}')
    buf0 = sorted([f for f in cells if f[2] < 256], key=lambda f: f[1])
    print(f'  {len(cells)} cells ({len(buf0)} in buffer 0)')
    bits = []
    for c, x, y, wd, h in buf0:
        bits.append((x // 16, 1 if y == 152 else 0 if y == 168 else '?'))
    got = 0
    for idx, b in bits:
        if b == 1:
            got |= 1 << idx
    row = ''.join(str(b) for _, b in sorted(bits))
    print(f'  bit0->bit19: {row}')
    print(f'  decodes to {got}   (expected {frame})   '
          f'{"OK" if got == frame and len(buf0) == 20 else "*** WRONG ***"}')
    return 0 if got == frame and len(buf0) == 20 else 1


if __name__ == '__main__':
    p = sys.argv[1] if len(sys.argv) > 1 else \
        os.path.join(HERE, '..', '..', 'ppf', 'SCUS-94350-psp-none.ppf')
    sys.exit(main(p, int(sys.argv[2]) if len(sys.argv) > 2 else 1))
