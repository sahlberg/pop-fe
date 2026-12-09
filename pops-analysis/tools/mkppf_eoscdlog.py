#!/usr/bin/env python3
"""Eggs of Steel (SLUS-00751): FIX 1 + CD command/callback telemetry (pslog ring).

    python3 mkppf_eoscdlog.py [out.ppf]     # default ../pslog/SLUS-00751-cdlog.ppf

WHY (2026-12-09)
----------------
FIX 1 (whole-column MDEC DMA) makes the intro movie play on the PSP.  Right after
it the game hangs loading "...ND\\CHAZTIT.VB": the CD request sits at status 1
with last command 0x0E (CdlSetmode).  POPS's own state (scratchpad dump) shows the
Setmode WAS executed (mode 0x80), nothing un-acked, no error -- yet the game's
command-completion callback never advanced the request.  The forced-abort build
eosAT reached the menu with music, so the difference is the END-OF-MOVIE CD
sequence.  This logs that sequence.

TAGS
----
  5   DecDCTin breadcrumb (movie progress): $ra, buf, word count
  11  every CdControl call site (22):  $ra (=site+8), com, param bytes 0..3
  12  every libcd ISR callback call (8 `jalr v0`, slot A = 0x2FA8 sync/command,
      slot B = 0x2FAC ready/data):      $ra (=site+8), interrupt type, result bytes 0..3

Placement as mkppf_eospslog.py (ring 0x80023A78, code 0x8001F038).  The sampler,
freeze and DecDCTout breadcrumbs are dropped: with FIX 1 the movie DMA completes,
and the hang is caught by pslog's own watchdog.
"""
import os, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import ppf as ppflib
import mkppf_eospslog as M
from mkppf_eospslog import (Asm, lui, addiu, andi, lw, sw, addu, and_, or_, sll, jr, mfc0, mtc0,
                            j, jal, NOP, hi, lo, I, records, word)

def lbu(rt, off, rs): return I(0x24, rs, rt, off)

FIX1 = {   # addr: (old, new) -- see EGGSOFSTEEL.md "FIX 1"
    0x8002FE04: (0x00021040, 0x00021000), 0x8002FE1C: (0x00031843, 0x00031803),
    0x800304F4: (0x30820001, 0x30820000), 0x80030520: (0x00042042, 0x00042002),
    0x80030A5C: (0x32020001, 0x24020001),
    0x8002FEC8: (0x00621823, 0x30630001), 0x80030320: (0x00621823, 0x30630001),
    0x80030598: (0x00621823, 0x30630001), 0x80030710: (0x00621823, 0x30630001),
}

# FIX 2 (2026-12-09, PSLOG 3 run): the Setmode-completion callback 0x8001630c holds a lock
# (request word0 bit31) and, if Setmode finished <3 vblanks after it was issued, issues
# CdControl(Getstat) from INSIDE itself.  Under POPS the Getstat answers at once, so libcd's
# CdControl delivers its completion callback inline (site 0x80049d24), re-entrantly; the
# lock makes that call return doing nothing; the request stays at status 1 forever.
# sltiu v0,v0,3 -> sltiu v0,v0,0: never take the Getstat settle loop, go straight to Pause.
FIX2 = {0x8001645C: (0x2C420003, 0x2C420000)}
FIXES = {**FIX1, **(FIX2 if os.environ.get('EOS_FIX2', '1') == '1' else {})}

RING, NREC = M.RING, M.NREC
CAVE_A, CAVE_A_W = M.CAVE_A, M.CAVE_A_W
DCTIN_SITE, DCTIN = M.DCTIN_SITE, M.DCTIN
CDCONTROL = 0x80048938
CDCTL_SITES = [0x8001485C, 0x80015954, 0x80015DFC, 0x80016298, 0x800162EC, 0x80016344,
               0x800163B8, 0x80016474, 0x800164BC, 0x800164E8, 0x800167BC, 0x80016860,
               0x8001688C, 0x800168B8, 0x80016B2C, 0x80016D78, 0x8001726C, 0x80017628,
               0x8004AFA4, 0x8004B464, 0x8004B47C, 0x8004B4D8]
CB_SITES = [0x80049618, 0x80049648, 0x80049898, 0x800498C8,
            0x80049CF4, 0x80049D24, 0x8004A610, 0x8004A640]
JALR_V0 = 0x0040F809

a = Asm(CAVE_A, CAVE_A_W)
a.label('emit')                        # identical to mkppf_eospslog's emit
a.emit(mfc0('at', 12), addiu('t0', 'zero', -2), and_('t0', 'at', 't0'), mtc0('t0', 12),
       lui('t0', hi(RING)), addiu('t0', 't0', lo(RING)),
       lw('t6', 4, 't0'), NOP,
       andi('t7', 't6', NREC - 1), sll('t7', 't7', 4), addu('t7', 't7', 't0'),
       sw('t1', 20, 't7'), sw('t2', 24, 't7'), sw('t3', 28, 't7'),
       or_('t1', 't4', 't6'), sw('t1', 16, 't7'),
       addiu('t6', 't6', 1), sw('t6', 4, 't0'),
       mtc0('at', 12), jr('ra'), NOP)
EMIT = a.lab['emit']
# mark (tag 5): t8 = target; w1=$ra w2=$a0 w3=$a1
a.label('mark')
a.emit(addu('t9', 'ra', 'zero'), addu('t1', 'ra', 'zero'), addu('t2', 'a0', 'zero'),
       addu('t3', 'a1', 'zero'), jal(EMIT), lui('t4', 0x0500), jr('t8'), addu('ra', 't9', 'zero'))
# markb: t8 = target, t4 = tag<<24; w1=$ra w2=$a0 w3=bytes a1[0..3] (0 if a1 == 0)
a.label('markb')
a.emit(addu('t9', 'ra', 'zero'), addu('t1', 'ra', 'zero'), addu('t2', 'a0', 'zero'))
a.br(4, 'a1', 'zero', 'nobytes'); a.emit(addu('t3', 'zero', 'zero'))
a.emit(lbu('t3', 0, 'a1'), lbu('t5', 1, 'a1'), lbu('t6', 2, 'a1'), lbu('t7', 3, 'a1'),
       sll('t5', 't5', 8), or_('t3', 't3', 't5'), sll('t6', 't6', 16), or_('t3', 't3', 't6'),
       sll('t7', 't7', 24), or_('t3', 't3', 't7'))
a.label('nobytes')
a.emit(jal(EMIT), NOP, jr('t8'), addu('ra', 't9', 'zero'))
a.label('stub_in'); a.emit(lui('t8', hi(DCTIN)), j(0), addiu('t8', 't8', lo(DCTIN)))
J1 = len(a.w) - 2
a.label('stub_cd'); a.emit(lui('t8', hi(CDCONTROL)), lui('t4', 0x0B00), j(0), addiu('t8', 't8', lo(CDCONTROL)))
J2 = len(a.w) - 2
a.label('stub_cb'); a.emit(lui('t4', 0x0C00), j(0), addu('t8', 'v0', 'zero'))
J3 = len(a.w) - 2
A = a.done()
A[J1] = j(a.lab['mark']); A[J2] = j(a.lab['markb']); A[J3] = j(a.lab['markb'])
STUB_IN, STUB_CD, STUB_CB = a.lab['stub_in'], a.lab['stub_cd'], a.lab['stub_cb']

ring = [0x474C5350, 0, NREC, 1] + [0] * (4 * NREC)

PATCH = {RING: ring, CAVE_A: A}
for va, (old, new) in FIXES.items():
    assert word(va) == old, hex(va)
    PATCH[va] = [new]
assert word(DCTIN_SITE) == jal(DCTIN); PATCH[DCTIN_SITE] = [jal(STUB_IN)]
for s in CDCTL_SITES:
    assert word(s) == jal(CDCONTROL), hex(s); PATCH[s] = [jal(STUB_CD)]
for s in CB_SITES:
    assert word(s) == JALR_V0, hex(s); PATCH[s] = [jal(STUB_CB)]


def patched_exe():
    img = bytearray(M.IMG)
    for va, ws in PATCH.items():
        for k, x in enumerate(ws):
            struct.pack_into('<I', img, va - M.TADDR + M.EXEHDR + 4 * k, x)
    return bytes(img)


if __name__ == '__main__':
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, '..', 'pslog', 'SLUS-00751-cdlog.ppf')
    n = ppflib.encode(out, 'SLUS-00751 fix1+2 + CD command/callback log', records(PATCH))
    print(f'{out}: {n} bytes; {len(PATCH)} patch groups; emit {EMIT:#x} mark {a.lab["mark"]:#x} '
          f'markb {a.lab["markb"]:#x} stub_in {STUB_IN:#x} stub_cd {STUB_CD:#x} stub_cb {STUB_CB:#x} '
          f'(A {len(A)}/{CAVE_A_W} w)')
