"""SLUS-00330 MKT: guest interrupt log over USB (pslog ring), for the fight-load lockup.

WHY
---
Measured 2026-12-09 on a PSP Slim with pslog.prx v4: ~7 s after the fight-load
"Loading" text the WHOLE PSP stops -- a kernel timer-interrupt beacon froze, a
priority-0x0A kernel thread never ran again -- and the PSP powers off ~20 s
later.  A dead CPU cannot report, so the only way to see what happened is to
stream the guest's activity continuously and read the LAST records that made
it out.

WHAT IT LOGS
------------
Every guest INTERRUPT (Cause.ExcCode == 0), from a hook on the general
exception vector 0x80000080 (POPS honours it: v14/v17, hardware-proven).
Syscalls and other exceptions are passed through unlogged.  One 16-byte record:

    w0 = 2 << 24 | seq           (tag 2 = interrupt)
    w1 = Cause << 16 | I_STAT    (low 16 bits of each; I_STAT = 0x1F801070)
    w2 = EPC                     (guest PC the interrupt landed on)
    w3 = $ra                     (guest return address at that moment)

The ring is the pslog layout ({'PSLG', head, 16, 1} + 16 records) preset by the
PPF, placed in the dead libcd debug strings (see MKT.md "Memory that is safe to
patch").  pslog.prx v5 drains it every ~1 ms and stamps each batch with PSP time.

The vector is installed on the first call of VSync (0x800A47D0), exactly as
probe v14 did on hardware.  The handler parks $t0/$t1 in the counter slots at
0x80099B00 and otherwise touches only $k0/$k1.

The gamedb "countdown" NOP (0x8009B038) is included, because pop-fe only applies
that PPF to the pristine image.

    python3 mkppf_mktpslog.py      # -> pops-analysis/pslog/SLUS-00330-pslog.ppf
"""
import os, sys

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import ppf as ppflib
import mkppf_mktprobe as v1
import mkppf_mktprobe14 as v14
from mkppf_mktprobe14 import Asm, finish, records, is_branch, insn
SLTIU = v1.SLTIU

LUI, ORI, ANDI, ADDIU, LW, SW, SLL, J, JR = (
    v1.LUI, v1.ORI, v1.ANDI, v1.ADDIU, v1.LW, v1.SW, v1.SLL, v1.J, v1.JR)
NOP = v1.NOP
def OR(rd, rs, rt): return (rs << 21) | (rt << 16) | (rd << 11) | 0x25
def ADDU(rd, rs, rt): return (rs << 21) | (rt << 16) | (rd << 11) | 0x21
def MFC0(rt, rd): return 0x40000000 | (rt << 16) | (rd << 11)
def MTC0(rt, rd): return 0x40800000 | (rt << 16) | (rd << 11)
def AND(rd, rs, rt): return (rs << 21) | (rt << 16) | (rd << 11) | 0x24
def LWL(rt, o, rs): return 0x88000000 | (rs << 21) | (rt << 16) | (o & 0xFFFF)
def LWR(rt, o, rs): return 0x98000000 | (rs << 21) | (rt << 16) | (o & 0xFFFF)
def LH(rt, o, rs): return 0x84000000 | (rs << 21) | (rt << 16) | (o & 0xFFFF)
def LHU(rt, o, rs): return 0x94000000 | (rs << 21) | (rt << 16) | (o & 0xFFFF)
t5, t7 = 13, 15

zero, AT, a0, a1, t0, t1, t2, t3, s2, s3, s4, k0, k1, sp, ra = 0, 1, 4, 5, 8, 9, 10, 11, 18, 19, 20, 26, 27, 29, 31

MAGIC, VERSION = 0x474C5350, 1
RING = 0x80099628                       # start of the 91-word dead region
NREC = 8                                # v2: 8 is plenty at a ~1 ms drain; frees room for the CdControl hook
RING_WORDS = 4 + NREC * 4               # 68 of the 91 words
RHI = (RING + 0x8000) >> 16
RLO = RING - (RHI << 16)
TAG_IRQ = 2
TAG_CDCTL = 3
TAG_LOADDONE = 4
LOADDONE = 0x8009B510                # loader epilogue: after lw $ra, before $s2..$s6 restore
CDCONTROL = 0x800A4B70               # Sony libcd CdControl(com, param, result)

CTR_BASE, CTR_HI = v14.CTR_BASE, v14.CTR_HI
def off(slot): return (CTR_BASE + slot * 4) - (CTR_HI << 16)
S_T0, S_T1, S_INST = 0, 1, 2

SITE, VECTOR = v14.SITE, v14.VECTOR
RC2_TARGET = 4234                       # 33.8688 MHz / 8 / 4234 = 1000 Hz
RC2_MODE = 0x0008 | 0x0010 | 0x0040 | 0x0200   # reset@target, IRQ@target, repeat, sysclk/8
COUNTDOWN = 0x8009B038                  # gamedb 'countdown issue' PPF: NOP a jal


def irq_logger():
    a = Asm()
    # interrupts only: Cause.ExcCode (bits 2..6) == 0
    if os.environ.get('MKT_ALLEXC'):
        # v9: log EVERY exception (break/syscall/...), not only interrupts:
        # Cause.ExcCode is in the record, so the decoder can tell them apart
        a.emit(MFC0(k0, 13), NOP)
    else:
        a.emit(MFC0(k0, 13), NOP, ANDI(k1, k0, 0x7C))
        a.br('beq', k1, zero, 'log')
        a.jmp('tail')

    a.label('log')
    a.emit(LUI(k1, CTR_HI),
           SW(t0, off(S_T0), k1), SW(t1, off(S_T1), k1),
           LUI(t0, RHI), ADDIU(t0, t0, RLO),          # ring base
           LW(k1, 4, t0), NOP,                        # head
           ANDI(t1, k1, NREC - 1), SLL(t1, t1, 4), ADDU(t1, t1, t0),
           LUI(t0, 0x1F80), LW(t0, 0x1070, t0),       # I_STAT
           SLL(k0, k0, 16),                           # Cause << 16 (fills the load delay)
           ANDI(t0, t0, 0xFFFF), OR(k0, k0, t0),
           SW(k0, 20, t1),
           MFC0(k0, 14), SW(ra, 28, t1),              # EPC; the $ra store fills the delay
           SW(k0, 24, t1),
           LUI(k0, TAG_IRQ << 8), OR(k0, k0, k1), SW(k0, 16, t1),
           ADDIU(k1, k1, 1),
           LUI(t0, RHI), ADDIU(t0, t0, RLO),
           SW(k1, 4, t0),                             # publish
           LUI(k1, CTR_HI),
           LW(t0, off(S_T0), k1), LW(t1, off(S_T1), k1), NOP)

    # the four original vector words, copied in at install time
    a.label('tail')
    tail = len(a.w)
    a.emit(NOP, NOP, NOP, NOP)
    a.hard.update(range(tail + 1, tail + 4))
    return a, tail


def mask_irq():
    """$at <- SR, then clear SR.IEc.  Restore with MTC0(AT, 12).

    $at (the assembler temporary) is dead at both hook points -- CdControl's
    entry and the loader epilogue -- so it needs no save.  The ADDIU fills
    the MFC0 load-delay slot."""
    return [MFC0(AT, 12), ADDIU(t0, zero, -2), AND(t0, AT, t0), MTC0(t0, 12)]


def ring_slot():
    """$t0 <- ring base, $t1 <- head, $t2 <- slot (record at +16)."""
    return [LUI(t0, RHI), ADDIU(t0, t0, RLO), LW(t1, 4, t0), NOP,
            ANDI(t2, t1, NREC - 1), SLL(t2, t2, 4), ADDU(t2, t2, t0)]


def ring_publish(tag):
    """w0 = tag<<24 | seq, then head++ (publishes the record)."""
    return [LUI(t0, tag << 8), OR(t0, t0, t1), SW(t0, 16, t2),
            ADDIU(t1, t1, 1), LUI(t0, RHI), ADDIU(t0, t0, RLO), SW(t1, 4, t0)]


SAVE = [ADDIU(sp, sp, -16), SW(t0, 0, sp), SW(t1, 4, sp), SW(t2, 8, sp)]
RESTORE = [LW(t0, 0, sp), LW(t1, 4, sp), LW(t2, 8, sp), ADDIU(sp, sp, 16)]


def cdcontrol_log(displaced, ret, irq_entry, tail_va):
    """Entered from CdControl's entry, AFTER its own `addiu sp,-0x38` ran in
    the delay slot.  With guest interrupts masked (SR.IEc), so nothing can
    race the ring head:
      * v3: on the FIRST call, installs the exception-vector hook (was a
        separate VSync hook in v1/v2 -- moved here to free dead space for
        the load-done marker; masked interrupts make the install atomic);
      * logs {3<<24|seq, com, param bytes, caller $ra}.
    $a0-$a2/$ra are read, never written.  The param pointer may be NULL or
    unaligned (callers pass sp+0x15); lwr/lwl handle both, and a NULL read
    hits low RAM, which is harmless."""
    tail_hi = (tail_va + 0x8000) >> 16
    tail_off = tail_va - (tail_hi << 16)
    jword = J(irq_entry)
    a = Asm()
    a.emit(*SAVE)
    a.emit(*mask_irq())
    a.emit(LUI(t1, CTR_HI), LW(t0, off(S_INST), t1), NOP)
    a.br('beq', t0, zero, 'install')
    a.jmp('installed')
    a.label('install')
    a.emit(ADDIU(t0, zero, 1), SW(t0, off(S_INST), t1),
           LUI(t2, VECTOR >> 16), LUI(t1, tail_hi))
    for k in range(4):
        a.emit(LW(t0, (VECTOR & 0xFFFF) + k * 4, t2), NOP,
               SW(t0, tail_off + k * 4, t1))
    a.emit(LUI(t0, jword >> 16), ORI(t0, t0, jword & 0xFFFF),
           SW(t0, VECTOR & 0xFFFF, t2),
           SW(zero, (VECTOR & 0xFFFF) + 4, t2))
    a.label('installed')
    # v4: RCnt2 = 1 kHz sampling tick (sysclk/8, reset+IRQ at target, repeat),
    # and I_MASK bit 6 re-asserted on every call in case libetc rewrote it
    a.emit(LUI(t0, 0x1F80), ORI(t1, zero, RC2_TARGET), SW(t1, 0x1128, t0),
           ORI(t1, zero, RC2_MODE), SW(t1, 0x1124, t0),
           LW(t1, 0x1074, t0), NOP, ORI(t1, t1, 0x40), SW(t1, 0x1074, t0))
    a.emit(*ring_slot())
    a.emit(SW(a0, 20, t2),
           LWR(t0, 0, a1), LWL(t0, 3, a1), NOP,
           SW(t0, 24, t2),
           SW(ra, 28, t2))
    a.emit(*ring_publish(TAG_CDCTL))
    a.emit(MTC0(AT, 12))
    a.emit(*RESTORE)
    a.emit(displaced, J(ret), NOP)
    return a


def loaddone_log(displaced, ret):
    """Load-done marker in the file loader 0x8009b370 (fileIndex, dest).

    Hooked at 0x8009b510 in its epilogue, after `lw $ra,0x34($sp)` has run
    and before $s2..$s6 are restored, so it sees the loader's own state:
        w1 = idx << 24 | size     ($s2 = idx*4, $s4 = byte size)
        w2 = dest buffer          ($s3)
        w3 = caller $ra           (where the game goes NEXT)
    Reached on success (checksum matched) and after the error handler
    0x8009b810 on the 3-strikes path.  Interrupts masked as above."""
    a = Asm()
    a.emit(*SAVE)
    a.emit(*mask_irq())
    a.emit(*ring_slot())
    a.emit(SLL(t0, s2, 22), OR(t0, t0, s4), SW(t0, 20, t2),
           SW(s3, 24, t2), SW(ra, 28, t2))
    a.emit(*ring_publish(TAG_LOADDONE))
    a.emit(MTC0(AT, 12))
    a.emit(*RESTORE)
    a.emit(displaced, J(ret), NOP)
    return a


TAG_MARK = 5
t4, v0, s3 = 12, 2, 19
# v5 breadcrumbs: (site, target) -- target None = jalr through the register named
SITES = [
    (0x8009D6D8, 0x800A99A4, 'loop:DrawSync'),
    (0x8009D6E0, 0x800A47D0, 'loop:VSync'),
    (0x8009D6E8, 0x800A9410, 'loop:flip'),
    (0x8009D714, 0x800A798C, 'loop:bgfill'),
    (0x8009D730, 0x800A8EA4, 'loop:DrawOTag'),
    (0x8009D738, 0x8009D780, 'loop:next'),
    (0x800A9F60, v0,         'DrawOTag:addque'),
    (0x800AB700, s3,         'addque:kick'),
    (0x800AB72C, 0x800A3E64, 'addque:after'),
]


# v8: MKT_GATE=site:target[:name]  (target 'v0'/'s3' for jalr sites)
GATE = None
if os.environ.get('MKT_GATE'):
    _g = os.environ['MKT_GATE'].split(':')
    GATE = (int(_g[0], 16), {'v0': v0, 's3': s3}.get(_g[1]) or int(_g[1], 16),
            _g[2] if len(_g) > 2 else 'gate')
    SITES[:] = [x for x in SITES if x[2] not in ('loop:flip', 'loop:bgfill', 'addque:after')]
    if not any(x[0] == GATE[0] for x in SITES):
        SITES.append(GATE)


# v9: MKT_AGATE=site:target -- assembly-safe gate at a `jal target` site in the
# Midway asm (live $t registers): $t0 parked in low-RAM word 0x20 (unused
# TLB-refill vector area, zero in every dump), nothing else touched.
AGATE = None
if os.environ.get('MKT_AGATE'):
    _g = os.environ['MKT_AGATE'].split(':')
    AGATE = (int(_g[0], 16), int(_g[1], 16))
    SITES[:] = [x for x in SITES if x[2] not in ('loop:flip', 'loop:bgfill', 'addque:after')]
    if os.environ.get('MKT_AGATE_PROBE'):
        SITES[:] = [x for x in SITES if x[2] in ('loop:DrawOTag', 'loop:next')]
AG_SLOT = 0x20


def agate_stub(target, trap_entry):
    a = Asm()
    a.emit(SW(t0, AG_SLOT, zero), LUI(t0, CTR_HI), LW(t0, off(S_ARM), t0), NOP,
           ADDIU(t0, t0, -2))
    a.br('beq', t0, zero, 'spin')
    a.w[-1] = LW(t0, AG_SLOT, zero)                 # delay slot: restore on both paths
    a.emit(J(target), NOP)
    a.label('spin')
    if os.environ.get('MKT_AGATE_PROBE'):
        # v10: spin path only (guest never resumes, so any register is free):
        # re-execute process 5's wait-check loads and park the results in the
        # unused low-RAM words 0x24..0x3c for the watchdog dump.
        a.emit(SW(a0, 0x24, zero),                    # a0 as the game computed it
               LWL(t1, 0x49, t7), LWR(t1, 0x46, t7), NOP,
               SW(t1, 0x28, zero),                    # pointer (expect 8003245c)
               LH(t2, 0, t1), LHU(t3, 0, t1), LW(t4, 0, t1),
               LH(t5, 0x4a, t7),
               SW(t2, 0x2c, zero), SW(t3, 0x30, zero), SW(t4, 0x34, zero),
               SW(t5, 0x38, zero), SW(t7, 0x3c, zero))
    a.emit(J(trap_entry), NOP)
    return a


def mark_routine(irq_entry, tail_va):
    """Breadcrumb logger.  Reached by `j` from a per-site stub, with $ra =
    site+8 (the game's own jal/jalr wrote it) and $t4 = the real call target.
    Logs {5<<24|seq, $ra, $a0, $a1} and tail-jumps to $t4, so the callee
    returns straight to the game.

    Only $at/$t0-$t2/$t4 are touched: at a call site these are dead by the
    ABI (temporaries, not arguments), and $v0/$v1/$a0-$a3/$s*/$ra are kept.
    The first call also installs the exception-vector hook (moved here from
    the v4 CdControl hook, which v5 drops)."""
    tail_hi = (tail_va + 0x8000) >> 16
    tail_off = tail_va - (tail_hi << 16)
    jword = J(irq_entry)
    a = Asm()
    a.emit(*mask_irq())
    a.emit(LUI(t1, CTR_HI), LW(t0, off(S_INST), t1), NOP)
    a.br('beq', t0, zero, 'install')
    a.jmp('installed')
    a.label('install')
    a.emit(ADDIU(t0, zero, 1), SW(t0, off(S_INST), t1),
           LUI(t2, VECTOR >> 16), LUI(t1, tail_hi))
    for k in range(4):
        a.emit(LW(t0, (VECTOR & 0xFFFF) + k * 4, t2), NOP,
               SW(t0, tail_off + k * 4, t1))
    a.emit(LUI(t0, jword >> 16), ORI(t0, t0, jword & 0xFFFF),
           SW(t0, VECTOR & 0xFFFF, t2),
           SW(zero, (VECTOR & 0xFFFF) + 4, t2))
    a.label('installed')
    a.emit(*ring_slot())
    a.emit(SW(ra, 20, t2), SW(a0, 24, t2), SW(a1, 28, t2))
    a.emit(*ring_publish(TAG_MARK))
    a.emit(MTC0(AT, 12))
    a.emit(JR(t4), NOP)
    return a


S_ARM = 3
PLAYTRACK = 0x8009F18C
ARM_SITES = [0x80097B58, 0x8009F0F8]       # the two `jal playTrack` call sites
ARM_BELOW = 21                              # table index <21 = stage tracks; menus are 22..24
TRAP_SITE = 0x8009D730                      # loop:DrawOTag


def arm_stub(mark_entry):
    """playTrack(idx) call site: S_ARM = (idx < 21), then mark + call."""
    hi = (PLAYTRACK + 0x8000) >> 16
    return [SLTIU(t0, a0, ARM_BELOW), LUI(t1, CTR_HI), SW(t0, off(S_ARM), t1),
            LUI(t4, hi), J(mark_entry), ADDIU(t4, t4, PLAYTRACK - (hi << 16))]


def trap_routine():
    """Guest freeze: mask interrupts and spin, so PS1 RAM stops changing and
    pslog's watchdog dumps it with the fatal display list still unsent."""
    a = Asm()
    if os.environ.get('MKT_TRAP', 'MASK') == 'MASK':
        a.emit(MFC0(t0, 12), ADDIU(t1, zero, -2), AND(t0, t0, t1), MTC0(t0, 12))
    # MKT_TRAP=IE (v7): spin with guest interrupts LEFT ON, so POPS keeps
    # delivering VBL/CD/DMA interrupts while no guest code past DrawOTag runs
    a.label('spin')
    a.br('beq', zero, zero, 'spin')
    return a


def trap_stub(target, mark_entry, trap_entry):
    """loop:DrawOTag site: always logs the mark; if armed, MARK tail-jumps
    into the trap instead of DrawOTag."""
    a = Asm()
    th, xh = (trap_entry + 0x8000) >> 16, (target + 0x8000) >> 16
    a.emit(LUI(t1, CTR_HI), LW(t0, off(S_ARM), t1), LUI(t4, xh))
    a.br('bne', t0, zero, 'armed')
    a.w[-1] = ADDIU(t4, t4, target - (xh << 16))      # delay slot: finish target
    a.emit(J(mark_entry), NOP)
    a.label('armed')
    if GATE or AGATE:
        # v8: the fight frame draws normally; S_ARM=2 opens the downstream gate
        a.emit(ADDIU(t0, zero, 2), SW(t0, off(S_ARM), t1), J(mark_entry), NOP)
    else:
        a.emit(LUI(t4, th), J(mark_entry), ADDIU(t4, t4, trap_entry - (th << 16)))
    return a


def gate_stub(target, mark_entry, trap_entry):
    """v8 bisection gate at a C call site: once S_ARM == 2 (the fight frame's
    DrawOTag has been sent), spin here with interrupts ON instead of calling.
    Otherwise an ordinary mark.  $t0/$t1/$t4 are dead at a C call site."""
    a = Asm()
    a.emit(LUI(t1, CTR_HI), LW(t0, off(S_ARM), t1), NOP, ADDIU(t0, t0, -2))
    a.br('beq', t0, zero, 'spin')
    if target in (v0, s3):
        a.emit(J(mark_entry), ADDU(t4, target, zero))
    else:
        hi = (target + 0x8000) >> 16
        a.emit(LUI(t4, hi), J(mark_entry), ADDIU(t4, t4, target - (hi << 16)))
    a.label('spin')
    a.emit(J(trap_entry), NOP)
    return a


def site_stub(target, mark_entry):
    if target in (v0, s3):
        return [J(mark_entry), ADDU(t4, target, zero)]
    hi = (target + 0x8000) >> 16
    return [LUI(t4, hi), J(mark_entry), ADDIU(t4, t4, target - (hi << 16))]


if __name__ == '__main__':
    assert not is_branch(insn(SITE)) and not is_branch(insn(SITE + 4))
    assert insn(COUNTDOWN) == 0x0C02B28B, hex(insn(COUNTDOWN))
    for base, n in v14.REGIONS:
        at = base - v14.TADDR + v14.EXEHDR
        assert all(32 <= c < 127 or c == 0 for c in v14.IMG[at:at + n * 4]), hex(base)
    assert v14.REGIONS[0] == (RING, 91)

    free = [[RING + RING_WORDS * 4, 91 - RING_WORDS]] + [[s, n] for s, n in v14.REGIONS[1:]]

    irq, tail = irq_logger()
    irq_entry, irq_out, irq_va = finish(irq, free)
    tail_va = irq_va[tail]
    assert irq_va[tail + 3] == tail_va + 12, 'vector copy buffer got split'

    mk = mark_routine(irq_entry, tail_va)
    mk_entry, mk_out, _ = finish(mk, free)

    table = dict(irq_out)
    table.update(mk_out)
    tr = trap_routine()
    trap_entry, tr_out, _ = finish(tr, free)
    table.update(tr_out)
    for site in ARM_SITES:
        assert insn(site) == 0x0C000000 | ((PLAYTRACK & 0x0FFFFFFF) >> 2), hex(site)
        st = Asm(); st.emit(*arm_stub(mk_entry)); st.hard.update(range(1, len(st.w)))
        st_entry, st_out, _ = finish(st, free)
        table.update(st_out)
        table[site] = [0x0C000000 | ((st_entry & 0x0FFFFFFF) >> 2)]
    for site, target, name in SITES:
        w = insn(site)
        if target in (v0, s3):
            assert w == ((target << 21) | (31 << 11) | 0x09), (hex(site), hex(w))
        else:
            assert w == 0x0C000000 | ((target & 0x0FFFFFFF) >> 2), (hex(site), hex(w))
        assert not is_branch(insn(site - 4)) and not is_branch(insn(site + 4))
        if site == TRAP_SITE:
            st = trap_stub(target, mk_entry, trap_entry)
        elif GATE and site == GATE[0]:
            st = gate_stub(target, mk_entry, trap_entry)
        else:
            st = Asm(); st.emit(*site_stub(target, mk_entry))
        st.hard.update(range(1, len(st.w)))
        st_entry, st_out, _ = finish(st, free)
        table.update(st_out)
        table[site] = [0x0C000000 | ((st_entry & 0x0FFFFFFF) >> 2)]   # jal stub; delay slot kept
    if AGATE:
        site, target = AGATE
        assert insn(site) == 0x0C000000 | ((target & 0x0FFFFFFF) >> 2), hex(site)
        assert not is_branch(insn(site - 4)) and not is_branch(insn(site + 4))
        st = agate_stub(target, trap_entry)   # branch/delay-slot rules are enforced by nosplit()
        e, o, _ = finish(st, free); table.update(o)
        table[site] = [0x0C000000 | ((e & 0x0FFFFFFF) >> 2)]
    table[CTR_BASE] = [0] * 4
    table[RING] = [MAGIC, 0, NREC, VERSION] + [0] * (NREC * 4)
    table[COUNTDOWN] = [0]

    print(f'IRQ logger   {irq_entry:08x}  {len(irq.w):3d} insns, '
          f'{len(irq_out)} fragment(s), vector copy at {tail_va:08x}')
    print(f'mark         {mk_entry:08x}  {len(mk.w):3d} insns, {len(mk_out)} fragment(s), {len(SITES)} sites')
    print(f'ring         {RING:08x}..{RING + RING_WORDS * 4:08x}  ({NREC} records)')
    print(f'{sum(r[1] for r in free)} insns of dead space left over')

    recs = records(table)
    dest = os.path.join(HERE, '..', 'pslog', (f'SLUS-00330-agate-{AGATE[0]:08x}{"-probe" if os.environ.get("MKT_AGATE_PROBE") else ""}.ppf' if AGATE else f'SLUS-00330-gate-{GATE[0]:08x}.ppf' if GATE else 'SLUS-00330-pslog6.ppf' if os.environ.get('MKT_TRAP', 'MASK') == 'MASK' else 'SLUS-00330-pslog7-spinie.ppf'))
    size = ppflib.encode(dest, 'SLUS-00330 PSP: breadcrumbs + trap at fight-frame DrawOTag', recs)
    print(f'{len(recs)} PPF records, wrote {dest} ({size} bytes)')
