"""SLUS-00330 MKT: probe v14 -- is the guest still executing after the hang?

WHAT V13 COULD NOT ANSWER
-------------------------
v13 hung its heartbeat off VSync (0x800a47d0), which the CD wait loops poll
thousands of times a frame, and on hardware every bar froze at the LOADING
hang and stayed frozen.  That proves exactly one thing: **VSync stops being
called.**  It cannot separate

    (a) the guest stopped executing / POPS died        -- the SLUS-00884 shape
    (b) the guest is alive, spinning in a loop that never calls VSync
                                                       -- a missed completion

and those two lead to completely different fixes.  Every instrument so far has
hung off code the *game* chooses to call, so every one of them goes silent in
case (b) as well as case (a).

THE INSTRUMENT: HEARTBEAT FROM THE EXCEPTION VECTOR
---------------------------------------------------
The one piece of code that runs without the game choosing to call it is the
interrupt path.  At the first VSync call we copy the four words at the general
exception vector 0x80000080 into a tail buffer inside our own stub, then write
`j our_handler` over the vector.  Our handler counts, optionally draws, and
falls through into the copied words, which are the original vector's jump
sequence and so continue to the real handler.

Copying all four words verbatim -- rather than decoding them -- means we do not
have to assume anything about what POPS puts at the vector.  `j` is
region-relative and both addresses live in 0x8xxxxxxx, so the copy relocates
correctly wherever the original jumped.

The handler touches only $k0/$k1, which are reserved for exception use and are
clobbered by the BIOS handler we chain into anyway.

NO INTERFERENCE UNTIL IT MATTERS
--------------------------------
Drawing from an interrupt would splice fill commands into whatever GP0 or DMA2
traffic the game had in flight, so the handler stays silent during normal
operation: the VSync hook zeroes a stall counter every time it runs, the
handler increments it every interrupt, and the handler only draws once the
count passes STALL_THRESH -- i.e. only after VSync has already stopped being
called.  In normal play the count never gets past a couple of dozen.

    X=  0   VSync heartbeat            (painted by VSync)
    X= 48   count of CD DMA MADR moves (painted by VSync)
    X= 96   interrupt count            (painted by VSync)
    X=144   interrupt count            (painted by THE HANDLER, only when stalled)

HOW TO READ IT -- every outcome says something
----------------------------------------------
* bars 0/48/96 move in normal play, 144 absent
      -> instrument healthy, hook installed, no false drawing.  This must be
         true before any hang reading means anything.
* at the hang 0/48/96 freeze and **144 appears and grows**
      -> the guest is alive and interrupts are still being serviced.  It is
         stuck in a wait loop for something POPS never delivers.  Case (b).
* at the hang 0/48/96 freeze and 144 never appears
      -> execution and interrupt servicing stopped together.  Case (a), the
         SLUS-00884 shape.  (Caveat: a wait loop running with interrupts masked
         also looks like this, which is why bar 96 must be moving beforehand.)
* bar 96 never moves at all, even in normal play
      -> the vector hook did not take (POPS did not honour the write, or the
         vector is not where we think).  Instrument failure, not a reading.

    python3 mkppf_mktprobe14.py

Everything about placement, the dead-string regions and the PPF encoding is
inherited from v13; see MKT.md for why those regions are the safe ones.
"""
import os, sys, struct

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import ppf as ppflib
import mkppf_mktprobe as v1

EXEHDR, SECTOR, RAWHDR, USER = 0x800, 2352, 24, 2048
TADDR, LBA = 0x80010000, 129

(LUI, ORI, ANDI, ADDIU, LW, SW, SLL, SRL, J) = (
    v1.LUI, v1.ORI, v1.ANDI, v1.ADDIU, v1.LW, v1.SW, v1.SLL, v1.SRL, v1.J)
NOP = v1.NOP
def SLTI(rt, rs, i): return 0x28000000 | (rs << 21) | (rt << 16) | v1.u16(i)

zero, t0, t1, t2, t3, t4, t5, k0, k1, sp = 0, 8, 9, 10, 11, 12, 13, 26, 27, 29

SCRATCH = os.environ.get('MKT_SCRATCH', os.path.join(HERE, '..'))
IMG = open(os.path.join(SCRATCH, 'TRILOGY_EXE.bin'), 'rb').read()
def insn(va): return struct.unpack_from('<I', IMG, va - TADDR + EXEHDR)[0]
def is_branch(x):
    op = x >> 26
    return op in (1,2,3,4,5,6,7) or (op == 0 and (x & 0x3F) in (0x08, 0x09))

REGIONS = [
    (0x80099628, 91), (0x80099798, 8),  (0x80099848, 18), (0x80099894, 9),
    (0x800998BC, 10), (0x800998E8, 11), (0x80099918, 20), (0x80099998, 10),
    (0x80099A38, 19),
]
CTR_BASE = 0x80099B00                   # 8 slots, inside the GPU-timeout string
CTR_HI = (CTR_BASE + 0x8000) >> 16
def off(slot): return (CTR_BASE + slot*4) - (CTR_HI << 16)
O_HB, O_COUNT, O_PREV, O_IRQ, O_STALL, O_SIZE, O_INST, O_DREW = range(8)
NSLOT = 8

SITE = 0x800A47D0                       # VSync entry -- polled, runs during loads
VECTOR = 0x80000080                     # MIPS general exception vector
BAR_W, SHIFT, BUFFER_YS, BAR_MIN = 32, 7, (0, 240), 16
THROTTLE = 0x1FF                        # VSync draws 1 call in 512 (v6-proven)
# Interrupts without a VSync before the handler paints.  Set MKT_STALL=1 to
# build a variant that paints on every interrupt: that is how the handler's
# draw path gets exercised in DuckStation, where the guest never actually hangs
# and so the real threshold is never reached.
#
# 24 is measured, not guessed.  Normal play does briefly stall: at a threshold
# of 4 the handler fired 4 times in a 100s DuckStation run.  At 16 it fired 0
# times in 170s (8586 interrupts, 1811 CD transfers), so 24 carries margin over
# the highest value shown to be clean.  Do not raise it much further -- the
# observed interrupt rate swings between 0.65/s and 50/s depending on what the
# game is doing, and at the low end a high threshold takes a minute to paint.
STALL_THRESH = int(os.environ.get('MKT_STALL', 24))
D_D3MADR = 0x10B0 - 0x1810              # 0x1F8010B0, latched, advances per transfer
GP0 = (0x1F80, 0x1810)
VSYNC_BARS = [(O_HB, 0), (O_COUNT, 48), (O_IRQ, 96)]
IRQ_BAR_X = 144


class Asm:
    """Straight-line emitter with labels, index-relative branches and absolute
    jumps.  Branches must stay inside one fragment (the placer is told so);
    jumps are absolute and may be split across fragments freely."""

    def __init__(self):
        self.w, self.fix, self.labels, self.hard = [], [], {}, set()

    def emit(self, *ws): self.w.extend(ws)
    def label(self, n): self.labels[n] = len(self.w)

    def br(self, kind, rs, rt, n):
        self.fix.append(('br', len(self.w), kind, rs, rt, n))
        self.w += [0, NOP]

    def jmp(self, n):
        self.fix.append(('j', len(self.w), n))
        self.w += [0, NOP]

    def nosplit(self):
        """Indices at which a fragment boundary would break the code.

        Two separate hazards:

        1. A branch offset is relative and must reach its label inside one
           fragment, so no boundary may fall between a branch and its label.
           Backward branches (loops) as well as forward ones.

        2. **A boundary may not fall immediately AFTER any branch or jump.**
           `place` bridges fragments by appending its own `j <next>, nop`, so
           splitting there puts that bridge in the DELAY SLOT of the branch --
           the branch is taken and the bridge fires anyway, so a loop runs
           exactly once.  This shipped in the 2026-08-16 frame counter: the
           cell loop's `bne` got `j 0x80011294` as its delay slot and only one
           of twenty cells was ever painted.  Covers the emitted branch/jump
           placeholders (whose words are still 0 here for `jmp`) and any real
           branch among the displaced instructions copied from the game.
        """
        bad = set(self.hard)
        for f in self.fix:
            if f[0] == 'br':
                a, b = f[1], self.labels[f[5]]
                bad.update(range(min(a, b) + 1, max(a, b) + 1))
            bad.add(f[1] + 1)
        for k, w in enumerate(self.w):
            if is_branch(w):
                bad.add(k + 1)
        return bad

    def resolve_branches(self):
        for f in self.fix:
            if f[0] != 'br': continue
            _, idx, kind, rs, rt, n = f
            # bgez/bltz are BCOND (op 1); the `rt` field selects which, so pass
            # rt=1 for bgez and rt=0 for bltz at the call site.
            # blez/bgtz are their own opcodes and require rt = 0.
            base = {'beq': 0x10000000, 'bne': 0x14000000,
                    'bgez': 0x04000000, 'bltz': 0x04000000,
                    'blez': 0x18000000, 'bgtz': 0x1C000000}[kind]
            assert kind not in ('blez', 'bgtz') or rt == 0, \
                f'{kind} requires rt=0'
            self.w[idx] = base | (rs << 21) | (rt << 16) | v1.u16(self.labels[n] - (idx + 1))


def place(body, nosplit, free):
    """Lay `body` into the free fragments.  Returns (entry, chunks, idx_va,
    idx_loc); idx_loc maps body index -> (fragment base, position in chunk).

    Two passes, because a fragment that cannot hold a safe run has to be
    SKIPPED, and the previous chunk's bridge jump must then point at the
    fragment actually used next rather than at the skipped one.  (A 17-word
    loop does not fit in an 18-word fragment: 2 words go to the bridge, and
    the loop cannot be split.)  The old single pass asserted instead.
    """
    plan, i = [], 0
    for reg in free:
        if i >= len(body): break
        base, cap = reg
        if cap <= 2: continue
        rem = len(body) - i
        take = min(cap, rem)
        # shrink to a legal split point; the moment we stop taking the whole
        # remainder a bridge is needed, which costs 2 of this fragment's words
        while take > 0 and ((i + take) in nosplit or
                            (take < rem and take > cap - 2)):
            take -= 1
        if take <= 0:
            continue                    # nothing legal fits here -- skip it
        plan.append([reg, base, i, take])
        i += take
    assert i >= len(body), f'ran out of dead space ({len(body)-i} insns short)'
    out, idx_va, idx_loc = {}, {}, {}
    for n, (reg, base, start, take) in enumerate(plan):
        chunk = body[start:start+take]
        for k in range(take):
            idx_va[start+k] = base + k*4
            idx_loc[start+k] = (base, k)
        used = take
        if n + 1 < len(plan):
            chunk = chunk + [J(plan[n+1][1]), NOP]; used += 2
        out[base] = chunk
        reg[0] += used*4; reg[1] -= used
    return (plan[0][1] if plan else None), out, idx_va, idx_loc


def finish(a, free):
    """nosplit -> resolve branches -> place -> patch absolute jumps."""
    a.resolve_branches()
    entry, out, idx_va, idx_loc = place(a.w, a.nosplit(), free)
    for f in a.fix:
        if f[0] != 'j': continue
        base, pos = idx_loc[f[1]]
        out[base][pos] = J(idx_va[a.labels[f[2]]])
    return entry, out, idx_va


def irq_handler():
    """Runs on every interrupt.  $k0/$k1 only -- no other register is ours."""
    a = Asm()
    a.emit(LUI(k0, CTR_HI),
           LW(k1, off(O_IRQ), k0), NOP, ADDIU(k1, k1, 1), SW(k1, off(O_IRQ), k0),
           LW(k1, off(O_STALL), k0), NOP, ADDIU(k1, k1, 1), SW(k1, off(O_STALL), k0),
           SLTI(k1, k1, STALL_THRESH))
    a.br('beq', k1, zero, 'draw')       # stall >= threshold -> VSync has stopped
    a.jmp('tail')

    # Only reached once the guest has stopped calling VSync, so there is no
    # GP0 or DMA2 traffic of the game's left to corrupt.
    a.label('draw')
    a.emit(LUI(k0, CTR_HI),
           LW(k1, off(O_DREW), k0), NOP, ADDIU(k1, k1, 1), SW(k1, off(O_DREW), k0),
           LW(k1, off(O_IRQ), k0), NOP,
           SRL(k1, k1, SHIFT), ANDI(k1, k1, 0xFF), ADDIU(k1, k1, BAR_MIN),
           SLL(k1, k1, 16), ORI(k1, k1, BAR_W),
           SW(k1, off(O_SIZE), k0),     # parked: $k1 is needed for the port
           LUI(k0, GP0[0]), ORI(k0, k0, GP0[1]))
    for y in BUFFER_YS:
        a.emit(LUI(k1, 0x02FF), ORI(k1, k1, 0xFFFF), SW(k1, 0, k0))
        if y: a.emit(LUI(k1, y), ORI(k1, k1, IRQ_BAR_X), SW(k1, 0, k0))
        else: a.emit(ORI(k1, zero, IRQ_BAR_X), SW(k1, 0, k0))
        a.emit(LUI(k1, CTR_HI), LW(k1, off(O_SIZE), k1), NOP, SW(k1, 0, k0))

    # Overwritten at install time with the four words from the vector, which
    # are its jump to the real handler.  Must stay contiguous.
    a.label('tail')
    tail = len(a.w)
    a.emit(NOP, NOP, NOP, NOP)
    a.hard.update(range(tail + 1, tail + 4))
    return a, tail


def vsync_hook(displaced, ret, irq_entry, tail_va):
    a = Asm()
    tail_hi = (tail_va + 0x8000) >> 16
    tail_off = tail_va - (tail_hi << 16)
    jword = J(irq_entry)

    a.emit(ADDIU(sp, sp, -28),
           SW(t0, 0, sp), SW(t1, 4, sp), SW(t2, 8, sp), SW(t3, 12, sp),
           SW(t4, 16, sp), SW(t5, 20, sp),
           LUI(t1, CTR_HI),
           LW(t0, off(O_HB), t1), NOP, ADDIU(t0, t0, 1), SW(t0, off(O_HB), t1),
           SW(zero, off(O_STALL), t1),  # the heartbeat is what clears the stall
           ADDIU(t2, zero, 1))
    a.br('beq', t0, t2, 'install')      # first call only
    a.jmp('installed')

    a.label('install')
    a.emit(LUI(t2, VECTOR >> 16), LUI(t3, tail_hi))
    for k in range(4):
        a.emit(LW(t4, (VECTOR & 0xFFFF) + k*4, t2), NOP,
               SW(t4, tail_off + k*4, t3))
    a.emit(LUI(t4, jword >> 16), ORI(t4, t4, jword & 0xFFFF),
           SW(t4, VECTOR & 0xFFFF, t2),
           SW(zero, (VECTOR & 0xFFFF) + 4, t2),
           ADDIU(t4, zero, 1), SW(t4, off(O_INST), t1))
    a.label('installed')

    # CD DMA detection: MADR is latched and advances with every transfer.
    a.emit(LUI(t2, GP0[0]), ORI(t2, t2, GP0[1]),
           LW(t3, D_D3MADR, t2), NOP, LW(t4, off(O_PREV), t1), NOP)
    a.br('beq', t3, t4, 'nomadr')
    a.emit(SW(t3, off(O_PREV), t1),
           LW(t4, off(O_COUNT), t1), NOP, ADDIU(t4, t4, 1),
           SW(t4, off(O_COUNT), t1))
    a.label('nomadr')

    a.emit(ANDI(t3, t0, THROTTLE))      # VSync is polled thousands of times a frame
    a.br('beq', t3, zero, 'draw')
    a.jmp('done')

    a.label('draw')
    a.emit(LUI(t5, 0x02FF), ORI(t5, t5, 0xFFFF))
    for slot, x in VSYNC_BARS:
        a.emit(LW(t4, off(slot), t1), NOP, SRL(t4, t4, SHIFT),
               ANDI(t4, t4, 0xFF), ADDIU(t4, t4, BAR_MIN))
        for y in BUFFER_YS:
            a.emit(SW(t5, 0, t2),
                   LUI(t3, y), ORI(t3, t3, x), SW(t3, 0, t2),
                   SLL(t3, t4, 16), ORI(t3, t3, BAR_W), SW(t3, 0, t2))
    a.label('done')

    a.emit(LW(t0, 0, sp), LW(t1, 4, sp), LW(t2, 8, sp), LW(t3, 12, sp),
           LW(t4, 16, sp), LW(t5, 20, sp), ADDIU(sp, sp, 28),
           displaced, J(ret), NOP)
    return a


def va_to_image(va):
    fo = va - TADDR + EXEHDR
    blk, uoff = divmod(fo, USER)
    return (LBA + blk) * SECTOR + RAWHDR + uoff, uoff


def records(table):
    o = []
    for va, words in sorted(table.items()):
        data = b''.join(struct.pack('<I', x) for x in words)
        for k, byte in enumerate(data):
            a, uoff = va_to_image(va + k)
            if o and o[-1][0] + len(o[-1][1]) == a and uoff != 0:
                o[-1] = (o[-1][0], o[-1][1] + bytes([byte]))
            else:
                o.append((a, bytes([byte])))
    return o


if __name__ == '__main__':
    assert not is_branch(insn(SITE)) and not is_branch(insn(SITE + 4))
    for base, n in REGIONS:
        at = base - TADDR + EXEHDR
        assert all(32 <= c < 127 or c == 0 for c in IMG[at:at+n*4]), hex(base)
    assert CTR_BASE + NSLOT*4 <= 0x80099B2E, 'counters run past the dead string'

    free = [[s, n] for s, n in REGIONS]

    # The handler has to be placed first: the VSync hook needs both its entry
    # point and the address of its tail buffer.
    irq, tail = irq_handler()
    irq_entry, irq_out, irq_va = finish(irq, free)
    tail_va = irq_va[tail]
    assert irq_va[tail + 3] == tail_va + 12, 'vector copy buffer got split'

    hook = vsync_hook(insn(SITE + 4), SITE + 8, irq_entry, tail_va)
    hook_entry, hook_out, _ = finish(hook, free)

    table = dict(irq_out)
    table.update(hook_out)
    table[SITE] = [J(hook_entry), insn(SITE)]
    table[CTR_BASE] = [0] * NSLOT

    print(f'IRQ handler  {irq_entry:08x}  {len(irq.w):3d} insns, '
          f'{len(irq_out)} fragment(s), vector copy at {tail_va:08x}')
    print(f'VSync hook   {hook_entry:08x}  {len(hook.w):3d} insns, '
          f'{len(hook_out)} fragment(s), hooked at {SITE:08x}')
    print(f'{sum(r[1] for r in free)} insns of dead space left over')
    print(f'bars: heartbeat | MADR moves | IRQ count | IRQ count (drawn by the '
          f'handler after {STALL_THRESH} interrupts with no VSync)')

    recs = records(table)
    name = 'SLUS-00330-psp-probe14.ppf' if 'MKT_STALL' not in os.environ else \
           f'SLUS-00330-psp-probe14-stall{STALL_THRESH}.ppf'
    dest = os.path.join(HERE, '..', '..', 'ppf', name)
    size = ppflib.encode(dest, 'SLUS-00330 PSP: interrupt-path liveness probe', recs)
    print(f'{len(recs)} PPF records, wrote {dest} ({size} bytes)')
