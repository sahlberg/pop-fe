#!/usr/bin/env python3
"""Eggs of Steel (SLUS-00751): pslog telemetry for the intro-movie hang.

    python3 mkppf_eospslog.py [out.ppf]      # default ../pslog/SLUS-00751-pslog.ppf

WHY (2026-12-09)
----------------
DuckStation (which plays the movie) shows the movie decoding in 24-bit mode and
DMAing each MDEC output slice as HALF a macroblock column: gp+0x188 =
(height/2) * 12 words = 1440 words = 7.5 macroblocks of 192 words (set at
0x8002FE3C).  Hypothesis: POPS only completes MDEC->RAM (DMA1) on whole
macroblocks, so a 7.5-macroblock request never finishes.  Prediction: DMA1
stops with MADR - dest == 7 * 768 = 5376 bytes into a 5760-byte request.
The opposite outcome (any other stopping point, or DMA0 short of its count)
kills it.

WHAT IT LOGS (pslog ring, tags)
-------------------------------
  5  breadcrumb at a call site:      $ra (=site+8), $a0, $a1
       DecDCTin internal  0x80047014 -> 0x800471FC   a0=buf, a1=word count
       every DecDCTout    jal 0x8004702C (7 sites)    a0=dest, a1=words
  6  DMA1 (MDEC out)  MADR, BCR, CHCR
  7  DMA0 (MDEC in)   MADR, BCR, CHCR
  8  MDEC1 status, *(0x80083F70) (b0 dbl-buf, b1 slice idx, h1 busy), VSync count
  9  request status (+0x40), channel mask (+0x24), sectors (+0x14)  (run 2: at freeze only)
 10  DPCR, DICR, I_STAT<<16 | I_MASK                                 (at freeze only)
Tags 6-9 come from a sampler on the movie loop's pad-read call (0x80015B74; run 1
put it on 0x80015870, which the movie never reaches), every
64th call, ONLY when DMA1 MADR, DMA0 MADR, MDEC1 or the slice word changed --
so a stall stops the log and the pslog watchdog can still see a quiet guest.

FREEZE (run 2): when nothing changed and DMA1 CHCR bit 24 (busy) is set for
STALL_LIMIT consecutive checks, log tag 10 (DPCR, DICR, I_STAT<<16|I_MASK) and
tags 6/7/9 once more, mask guest interrupts and spin, so pslog's watchdog sees a
still guest and writes the full hang dumps.

PLACEMENT: caves proven dead on hardware by eosQ freeze probes (EGGSOFSTEEL.md):
  ring + state 0x80023A78 (99 w), emit/mark/stubs 0x8001F038 (96 w),
  freeze 0x8001BFB4 (70 w), sampler 0x80013F44 (73 w).
"""
import os, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import ppf as ppflib

EXE = os.path.join(HERE, '..', 'eos', 'SLUS_007.51')
IMG = open(EXE, 'rb').read()
TADDR, LBA, EXEHDR = 0x80012000, 6278, 0x800

# ---- tiny MIPS assembler -------------------------------------------------
R = {n: i for i, n in enumerate('zero at v0 v1 a0 a1 a2 a3 t0 t1 t2 t3 t4 t5 t6 t7 '
                                 's0 s1 s2 s3 s4 s5 s6 s7 t8 t9 k0 k1 gp sp fp ra'.split())}
def u16(i): return i & 0xFFFF
def I(op, rs, rt, imm): return (op << 26) | (R[rs] << 21) | (R[rt] << 16) | u16(imm)
def Rt(fn, rd, rs, rt, sa=0): return (R[rs] << 21) | (R[rt] << 16) | (R[rd] << 11) | (sa << 6) | fn
def lui(rt, imm): return I(0x0F, 'zero', rt, imm)
def addiu(rt, rs, imm): return I(0x09, rs, rt, imm)
def andi(rt, rs, imm): return I(0x0C, rs, rt, imm)
def lw(rt, off, rs): return I(0x23, rs, rt, off)
def sw(rt, off, rs): return I(0x2B, rs, rt, off)
def addu(rd, rs, rt): return Rt(0x21, rd, rs, rt)
def and_(rd, rs, rt): return Rt(0x24, rd, rs, rt)
def or_(rd, rs, rt): return Rt(0x25, rd, rs, rt)
def xor(rd, rs, rt): return Rt(0x26, rd, rs, rt)
def sll(rd, rt, sa): return Rt(0x00, rd, 'zero', rt, sa)
def jr(rs): return Rt(0x08, 'zero', rs, 'zero')
def mfc0(rt, rd): return 0x40000000 | (R[rt] << 16) | (rd << 11)
def mtc0(rt, rd): return 0x40800000 | (R[rt] << 16) | (rd << 11)
def j(t): return (0x02 << 26) | ((t >> 2) & 0x3FFFFFF)
def jal(t): return (0x03 << 26) | ((t >> 2) & 0x3FFFFFF)
NOP = 0
def hi(a): return (a + 0x8000) >> 16
def lo(a): return a - (hi(a) << 16)


class Asm:
    def __init__(self, base, limit):
        self.base, self.limit, self.w, self.lab, self.fix = base, limit, [], {}, []
    def here(self): return self.base + 4 * len(self.w)
    def label(self, n): self.lab[n] = self.here()
    def emit(self, *ws): self.w.extend(ws)
    def br(self, op, rs, rt, n):              # beq=4 bne=5
        self.fix.append((len(self.w), n)); self.w.append((op << 26) | (R[rs] << 21) | (R[rt] << 16))
    def done(self):
        for i, n in self.fix:
            d = (self.lab[n] - (self.base + 4 * i + 4)) >> 2
            self.w[i] |= u16(d)
        assert len(self.w) <= self.limit, (hex(self.base), len(self.w), self.limit)
        return self.w


# ---- layout --------------------------------------------------------------
RING, NREC = 0x80023A78, 16
STATE = RING + 16 + 16 * NREC            # ctr, last D1 MADR, last D0 MADR, last MDEC1, last slice word
CTR, L0, L1, L2, L3, STALL = (STATE + 4 * k for k in range(6))
assert STATE + 24 <= 0x80023A78 + 99 * 4
STALL_LIMIT = 1024                       # unchanged checks with DMA1 busy before freezing

CAVE_A, CAVE_A_W = 0x8001F038, 96
CAVE_B, CAVE_B_W = 0x8001BFB4, 70
CAVE_C, CAVE_C_W = 0x80013F44, 73

# run 1 showed the main thread never reaches 0x80015870: during the movie it spins in
# 0x80015894's loop (0x80015B74..0x80015D78) on the pad read, waiting for status 5.
PUMP_SITE, PUMP = 0x80015B74, 0x8001FDD8
DCTIN_SITE, DCTIN = 0x80047014, 0x800471FC
DCTOUT = 0x8004702C
DCTOUT_SITES = [0x800172F0, 0x8002FC30, 0x800302BC, 0x80030388, 0x8003049C, 0x800306A4, 0x80030778]

# emit: w1..w3 in t1,t2,t3, t4 = tag<<24.  Clobbers at, t0, t1, t6, t7.  Interrupts masked.
a = Asm(CAVE_A, CAVE_A_W)
a.label('emit')
a.emit(mfc0('at', 12), addiu('t0', 'zero', -2), and_('t0', 'at', 't0'), mtc0('t0', 12),
       lui('t0', hi(RING)), addiu('t0', 't0', lo(RING)),
       lw('t6', 4, 't0'), NOP,
       andi('t7', 't6', NREC - 1), sll('t7', 't7', 4), addu('t7', 't7', 't0'),
       sw('t1', 20, 't7'), sw('t2', 24, 't7'), sw('t3', 28, 't7'),
       or_('t1', 't4', 't6'), sw('t1', 16, 't7'),
       addiu('t6', 't6', 1), sw('t6', 4, 't0'),
       mtc0('at', 12), jr('ra'), NOP)
# mark: reached by `j mark` from a stub with t8 = real target; $ra = site+8.
a.label('mark')
a.emit(addu('t9', 'ra', 'zero'), addu('t1', 'ra', 'zero'), addu('t2', 'a0', 'zero'),
       addu('t3', 'a1', 'zero'))
a.emit(jal(0))   # patched below to jal emit
JAL_EMIT_IDX = len(a.w) - 1
a.emit(lui('t4', 0x0500), jr('t8'), addu('ra', 't9', 'zero'))
a.label('stub_out'); a.emit(lui('t8', hi(DCTOUT)), j(0), addiu('t8', 't8', lo(DCTOUT)))
J_OUT_IDX = len(a.w) - 2
a.label('stub_in'); a.emit(lui('t8', hi(DCTIN)), j(0), addiu('t8', 't8', lo(DCTIN)))
J_IN_IDX = len(a.w) - 2
A = a.done()
EMIT, MARK = a.lab['emit'], a.lab['mark']
A[JAL_EMIT_IDX] = jal(EMIT); A[J_OUT_IDX] = j(MARK); A[J_IN_IDX] = j(MARK)
STUB_OUT, STUB_IN = a.lab['stub_out'], a.lab['stub_in']

# freeze: log the final register picture, mask guest interrupts, spin.  RAM then
# stops changing and pslog's watchdog writes hang_ps1ram.bin etc.  t5 = 0x1F80.
f = Asm(CAVE_B, CAVE_B_W)
f.label('freeze')
f.emit(lw('t1', 0x10F0, 't5'), lw('t2', 0x10F4, 't5'), lw('t3', 0x1070, 't5'), lw('t4', 0x1074, 't5'),
       NOP, sll('t3', 't3', 16), andi('t4', 't4', 0xFFFF), or_('t3', 't3', 't4'),
       jal(EMIT), lui('t4', 0x0A00))
f.emit(lw('t1', 0x1090, 't5'), lw('t2', 0x1094, 't5'), lw('t3', 0x1098, 't5'),
       jal(EMIT), lui('t4', 0x0600))
f.emit(lw('t1', 0x1080, 't5'), lw('t2', 0x1084, 't5'), lw('t3', 0x1088, 't5'),
       jal(EMIT), lui('t4', 0x0700))
f.emit(lui('t3', 0x8008), lw('t1', 0x1620, 't3'), lw('t2', 0x1604, 't3'), lw('t3', 0x15F4, 't3'),
       jal(EMIT), lui('t4', 0x0900))
f.emit(mfc0('at', 12), addiu('t0', 'zero', -2), and_('t0', 'at', 't0'), mtc0('t0', 12))
f.label('spin')
f.br(4, 'zero', 'zero', 'spin'); f.emit(NOP)
F = f.done()
FREEZE = f.lab['freeze']

# sampler: reached by `jal SAMPLER` from PUMP_SITE, tail-jumps to PUMP.
b = Asm(CAVE_C, CAVE_C_W)
b.label('sampler')
b.emit(addu('t9', 'ra', 'zero'),
       lui('t0', hi(STATE)), lw('t1', lo(CTR), 't0'), NOP,
       addiu('t1', 't1', 1), sw('t1', lo(CTR), 't0'), andi('t1', 't1', 63))
b.br(5, 't1', 'zero', 'tail'); b.emit(lui('t5', 0x1F80))
b.emit(lw('t1', 0x1090, 't5'), lw('t2', 0x1080, 't5'), lw('t3', 0x1824, 't5'),
       lui('t6', 0x8008), lw('t6', 0x3F70, 't6'),
       lw('t7', lo(L0), 't0'), lw('t4', lo(L1), 't0'),
       xor('t7', 't7', 't1'), xor('t4', 't4', 't2'), or_('t7', 't7', 't4'),
       lw('t4', lo(L2), 't0'), NOP, xor('t4', 't4', 't3'), or_('t7', 't7', 't4'),
       lw('t4', lo(L3), 't0'), NOP, xor('t4', 't4', 't6'), or_('t7', 't7', 't4'))
b.br(4, 't7', 'zero', 'same'); b.emit(NOP)
b.emit(sw('t1', lo(L0), 't0'), sw('t2', lo(L1), 't0'), sw('t3', lo(L2), 't0'), sw('t6', lo(L3), 't0'),
       sw('zero', lo(STALL), 't0'))
b.emit(lw('t1', 0x1090, 't5'), lw('t2', 0x1094, 't5'), lw('t3', 0x1098, 't5'),
       jal(EMIT), lui('t4', 0x0600))
b.emit(lw('t1', 0x1080, 't5'), lw('t2', 0x1084, 't5'), lw('t3', 0x1088, 't5'),
       jal(EMIT), lui('t4', 0x0700))
b.emit(lw('t1', 0x1824, 't5'), lui('t2', 0x8008), lw('t2', 0x3F70, 't2'),
       lui('t3', 0x8006), lw('t3', -0x3010, 't3'), jal(EMIT), lui('t4', 0x0800))
b.br(4, 'zero', 'zero', 'tail'); b.emit(NOP)
# nothing changed: count only while DMA1 is busy (bit 24), freeze at STALL_LIMIT
b.label('same')
b.emit(lw('t1', 0x1098, 't5'), lui('t2', 0x0100), NOP, and_('t1', 't1', 't2'))
b.br(4, 't1', 'zero', 'tail'); b.emit(lw('t1', lo(STALL), 't0'))
b.emit(NOP, addiu('t1', 't1', 1), sw('t1', lo(STALL), 't0'), I(0x0B, 't1', 't1', STALL_LIMIT))
b.br(5, 't1', 'zero', 'tail'); b.emit(NOP)
b.emit(j(FREEZE), NOP)
b.label('tail')
b.emit(addu('ra', 't9', 'zero'), j(PUMP), NOP)
B = b.done()
SAMPLER = b.lab['sampler']

ring = [0x474C5350, 0, NREC, 1] + [0] * (4 * NREC) + [0] * 6


def word(va): return struct.unpack_from('<I', IMG, va - TADDR + EXEHDR)[0]


def is_dead_code_region(va, n):
    """the caves held code; make sure we are not overwriting zero-filled BSS"""
    return any(word(va + 4 * k) for k in range(n))


PATCH = {RING: ring, CAVE_A: A, CAVE_B: F, CAVE_C: B}
for va, ws in PATCH.items():
    assert is_dead_code_region(va, len(ws)), hex(va)
SITES = {PUMP_SITE: (PUMP, SAMPLER), DCTIN_SITE: (DCTIN, STUB_IN)}
SITES.update({s: (DCTOUT, STUB_OUT) for s in DCTOUT_SITES})
for s, (old, new) in SITES.items():
    assert word(s) == jal(old), (hex(s), hex(word(s)))
    PATCH[s] = [jal(new)]


def va_to_image(va):
    fo = va - TADDR + EXEHDR
    blk, uoff = divmod(fo, 2048)
    return (LBA + blk) * 2352 + 24 + uoff, uoff


def records(table):
    o = []
    for va, words in sorted(table.items()):
        data = b''.join(struct.pack('<I', x) for x in words)
        for k, byte in enumerate(data):
            off, uoff = va_to_image(va + k)
            if o and o[-1][0] + len(o[-1][1]) == off and uoff != 0:
                o[-1] = (o[-1][0], o[-1][1] + bytes([byte]))
            else:
                o.append((off, bytes([byte])))
    return o


def patched_exe():
    img = bytearray(IMG)
    for va, ws in PATCH.items():
        for k, x in enumerate(ws):
            struct.pack_into('<I', img, va - TADDR + EXEHDR + 4 * k, x)
    return bytes(img)


if __name__ == '__main__':
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, '..', 'pslog', 'SLUS-00751-pslog.ppf')
    n = ppflib.encode(out, 'SLUS-00751 pslog MDEC/DMA sampler', records(PATCH))
    print(f'{out}: {n} bytes; ring {RING:#x} state {STATE:#x} emit {EMIT:#x} mark {MARK:#x} '
          f'stub_in {STUB_IN:#x} stub_out {STUB_OUT:#x} sampler {SAMPLER:#x} '
          f'freeze {FREEZE:#x} (A {len(A)}/{CAVE_A_W} w, B {len(F)}/{CAVE_B_W} w, C {len(B)}/{CAVE_C_W} w)')
