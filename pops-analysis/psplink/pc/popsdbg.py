#!/usr/bin/env python3
"""popsdbg: a PS1-guest debugger for games running under POPS on a real PSP.

All the logic is here, on the PC.  The PSP runs stock psplink (plus the POPS
fixes in pops-analysis/psplink) and only moves bytes and runs generic
commands: savemem/loadmem, thsusp/thresm, thlist, ... (psplink.py).

    popsdbg.py --hostdir DIR                 # interactive
    popsdbg.py --hostdir DIR popsregs            # one command
    popsdbg.py --hostdir DIR "popsdis 0x80010000 8"

DIR is the directory usbhostfs_pc serves as host0:.  Addresses are PS1
addresses (0x80xxxxxx, 0x00xxxxxx and 0xA0xxxxxx all work; main RAM only).
Commands that only make sense for POPS / the PS1 start with "pops"; the
rest of psplink is a general PSP debugger and works on anything.
A command popsdbg does not know is passed to psplink as it is, so every
psplink command (thlist, bpset, exprint, scrshot, ...) works here too.
"""
import argparse
import json
import re
import time
import os
import shlex
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from psplink import PspLink, PspLinkError  # noqa: E402

PS1RAM_BASE = 0x09800000    # where POPS keeps PS1 main RAM (all 6.61 builds)
PS1RAM_SIZE = 0x200000

REGNAMES = ['zr', 'at', 'v0', 'v1', 'a0', 'a1', 'a2', 'a3', 't0', 't1', 't2', 't3',
            't4', 't5', 't6', 't7', 's0', 's1', 's2', 's3', 's4', 's5', 's6', 's7',
            't8', 't9', 'k0', 'k1', 'gp', 'sp', 'fp', 'ra']

GTE_OPS = {0x01: 'rtps', 0x06: 'nclip', 0x0c: 'op', 0x10: 'dpcs', 0x11: 'intpl',
           0x12: 'mvmva', 0x13: 'ncds', 0x14: 'cdp', 0x16: 'ncdt', 0x1b: 'nccs',
           0x1c: 'cc', 0x1e: 'ncs', 0x20: 'nct', 0x28: 'sqr', 0x29: 'dcpl',
           0x2a: 'dpct', 0x2d: 'avsz3', 0x2e: 'avsz4', 0x30: 'rtpt', 0x3d: 'gpf',
           0x3e: 'gpl', 0x3f: 'ncct'}


def g2p(a):
    """PS1 address -> PSP address of that byte, or None outside main RAM."""
    phys = a & 0x1FFFFFFF
    if phys >= 0x800000:
        return None
    return PS1RAM_BASE | (phys & (PS1RAM_SIZE - 1))


def k0(a):
    return 0x80000000 | (a & (PS1RAM_SIZE - 1))


def ram_addr(a):
    """A word address in guest main RAM, as kseg0; ValueError for anything else (BIOS ROM, I/O)."""
    if (a & 0x1FFFFFFF) >= 0x800000:
        raise ValueError('%08x is not in guest RAM (BIOS ROM or I/O): no breakpoints there' % a)
    return k0(a & ~3)


def s16(w):
    return ((w & 0xffff) ^ 0x8000) - 0x8000


def next_pc(pc, w, r, over_calls=False):
    """Where the guest goes after the instruction w at pc, given its registers r
    (the delay slot of a branch runs with it).  Returns (next, note)."""
    op, rs, rt = w >> 26, (w >> 21) & 31, (w >> 16) & 31
    sv = lambda n: r[n] - (1 << 32) if r[n] & 0x80000000 else r[n]
    taken = pc + 4 + (s16(w) << 2)
    if op == 0 and (w & 0x3f) in (8, 9):            # jr, jalr
        if (w & 0x3f) == 9 and over_calls:
            return pc + 8, 'over the call to %08x' % r[rs]
        return r[rs], 'jump to %s' % REGNAMES[rs]
    if op in (2, 3):                                # j, jal
        t = ((pc + 4) & 0xf0000000) | ((w & 0x3ffffff) << 2)
        if op == 3 and over_calls:
            return pc + 8, 'over the call to %08x' % t
        return t, 'jump'
    if op == 1 and rt in (0, 1, 16, 17):            # bltz, bgez, bltzal, bgezal
        if rt >= 16 and over_calls:
            return pc + 8, 'over the call'
        c = sv(rs) < 0 if rt & 1 == 0 else sv(rs) >= 0
    elif op == 4:
        c = r[rs] == r[rt]
    elif op == 5:
        c = r[rs] != r[rt]
    elif op == 6:
        c = sv(rs) <= 0
    elif op == 7:
        c = sv(rs) > 0
    elif op in (0x10, 0x11, 0x12, 0x13) and rs == 8:
        raise ValueError('coprocessor branch at %08x: its condition is not readable; use popsbp' % pc)
    else:
        return pc + 4, ''
    return (taken, 'branch taken') if c else (pc + 8, 'branch not taken')


def num(s):
    return int(s, 0)


class Guest:
    def __init__(self, link):
        self.l = link

    def read(self, a, n):
        p = g2p(a)
        if p is None:
            raise ValueError('0x%08x is not in PS1 main RAM' % a)
        out = b''
        while n:        # RAM wraps at 2 MB: split at the end
            c = min(n, PS1RAM_BASE + PS1RAM_SIZE - p)
            out += self.l.read(p, c)
            n -= c
            p = PS1RAM_BASE
        return out

    def write(self, a, data):
        p = g2p(a)
        if p is None:
            raise ValueError('0x%08x is not in PS1 main RAM' % a)
        self.l.write(p, data)

    def w32(self, a):
        return struct.unpack('<I', self.read(a, 4))[0]

    def ram(self):
        return self.l.read(PS1RAM_BASE, PS1RAM_SIZE)


def disasm(words, addr):
    """R3000 disassembly with GTE names; capstone does the rest."""
    try:
        import capstone
        md = capstone.Cs(capstone.CS_ARCH_MIPS, capstone.CS_MODE_MIPS32 | capstone.CS_MODE_LITTLE_ENDIAN)
    except ImportError:
        md = None
    out = []
    for i, w in enumerate(words):
        a = addr + 4 * i
        text = None
        if (w >> 26) == 0x12 and (w >> 25) & 1:
            text = 'gte     %s (0x%07x)' % (GTE_OPS.get(w & 0x3f, '?%02x' % (w & 0x3f)), w & 0x1ffffff)
        elif md:
            ins = list(md.disasm(struct.pack('<I', w), a))
            if ins:
                text = '%-7s %s' % (ins[0].mnemonic, ins[0].op_str)
        out.append('%08x: %08x  %s' % (a, w, text or '.word'))
    return out


# POPS's dynarec register table: guest rN -> where it lives.  The same 32
# bytes in every 6.61 build (01g..11g), at a different address in each.
#   0..31   an Allegrex GPR (0 = always zero)
#   224..254  FPU register f(256 - v)
#   255     not pinned: the scratchpad slot 0x10120 + 4*N
REGTABLE_SIG = bytes([0, 27, 18, 19, 20, 21, 22, 30, 16, 17, 236, 235, 234])
# POPS's dynarec block lookup starts `blez t9,EVENT; sw t9,0x1b0(gp);
# lw a0,0x1a0(gp); lui a2,0x9c0`.  EVENT (text+0x1a80 in every 6.61 build) is
# where translated code enters POPS when its cycle budget runs out, with the
# next guest PC already at 0x1a0(gp).  No POPS code has run yet, so every
# pinned guest register is live there.  Tight guest loops are compiled to a
# host loop that leaves through the twin entry EVENT-0x18 instead (`sw v0,
# 0x1a0(gp); sw ra,0x1b4(gp); jal dispatcher`): break on its jal, EVENT-0x10.
# (POPS's frame wait is NOT such a place: the functions on the way there
# reuse s0-s2, k0 and fp.)
LOOKUP_SIG = struct.pack('<3I', 0xaf9901b0, 0x8f8401a0, 0x3c0609c0)
# Full dynarec flush on demand: before every translation POPS tests its
# code-cache write pointer (scratchpad 0x101cc) against 0x097b0004 and, past
# it, flushes everything (text+0x7e60: table pages zeroed, pointer back to
# 0x09540000).  Same code in every 6.61 build.  Set the pointer past the
# limit and make the next translation certain by clearing POPS's cached
# translation of the guest exception vector (scratchpad 0x101d4; 60
# interrupts a second go through it) and its table entry.
SCRATCH_EMIT = 0x101cc
SCRATCH_VECXLAT = 0x101d4
EMIT_FULL = 0x097b0008
XLAT_TABLE = 0x09C00000
SCRATCH_REGS = 0x10120      # guest rN slots
SCRATCH_PC = 0x101a0        # guest PC at a dynarec block exit


# Guest breakpoints: a guest `break` at ANY address, caught by our own
# exception handler in guest RAM (POPS runs the guest exception vector).
#   vector 0x80000080 (8 words; the BIOS's 4 + 4 zero words): break -> our
#     handler, anything else -> 0xc80, where the BIOS's own vector goes
#   handler 0x80000010..0x57 (zero in the BIOS): HIT = EPC, spin until the
#     PC writes RELEASE, clear both, return to EPC (rfe).  Only k0 is used.
# The game is frozen while it spins (interrupts off); POPS keeps running, so
# popsregs works.  Every change of a code word is followed by a full dynarec
# flush (blocks only check their first two guest words, so a word in the
# middle of a block would otherwise never be seen).  To continue, the PC
# restores the word, flushes, clears X's table entry and releases: the
# return jump to X then translates from clean memory.  A break in a branch
# delay slot reports the branch (EPC = X-4).
BIOS_VECTOR = [0x3c1a0000, 0x275a0c80, 0x03400008, 0x00000000]
HOOK_VECTOR = [0x401a6800, 0x00000000, 0x335a007c, 0x275affdc,   # mfc0 k0,Cause; nop; andi k0,0x7c; addiu k0,-0x24
               0x1340ffdf, 0x241a0c80, 0x03400008, 0x00000000]   # beqz k0,0x10; li k0,0xc80; jr k0; nop
HANDLER = [0x401a7000, 0x00000000, 0xac1a0050,                   # mfc0 k0,EPC; nop; sw k0,0x50(zero)
           0x8c1a0054, 0x00000000, 0x1340fffd, 0x00000000,       # spin: lw k0,0x54(zero); nop; beqz k0,spin; nop
           0xac000054, 0xac000050,                               # sw zero,0x54; sw zero,0x50
           0x401a7000, 0x00000000, 0x03400008, 0x42000010]       # mfc0 k0,EPC; nop; jr k0; rfe
HANDLER_AT, HIT, RELEASE, VECTOR = 0x80000010, 0x80000050, 0x80000054, 0x80000080
BREAK = 0x0000000d


# Watchpoints: the Allegrex data breakpoint (VR5432 manual, ch. 20, DR5 DBC):
#   bit 1 BEA break on address match, bit 4 ASIDM ignore the ASID,
#   bit 20 BERD loads, bit 21 BEWR stores.  NEVER set bit 3 (AINV, inverts
#   the match: every access breaks and the PSP powers off).  DBAM bits set =
#   not compared: 0xC0000003 = this word through any segment (0x0/4/8/C...).
# It watches the HOST address of the guest word, so every writer is caught:
# translated stores, POPS helpers, POPS's own DMA copies.  A load/store
# break is taken "sometime after" the access.
WATCH_DBC = {'w': 0x200012, 'r': 0x100012, 'rw': 0x300012}
DBC_IDLE = 0x10
WATCH_DBAM = 0xC0000003
CODE_CACHE = (0x09540000, 0x097b0000)
STORES = {0x28: 'sb', 0x29: 'sh', 0x2a: 'swl', 0x2b: 'sw', 0x2e: 'swr'}
LOADS = {0x20: 'lb', 0x21: 'lh', 0x22: 'lwl', 0x23: 'lw', 0x24: 'lbu', 0x25: 'lhu', 0x26: 'lwr'}


def is_branch(w):
    op = w >> 26
    return op in (1, 2, 3, 4, 5, 6, 7) or (op == 0 and (w & 0x3f) in (8, 9))


class Debugger:
    def __init__(self, link):
        self.l = link
        self.g = Guest(link)
        self._pops = None

    def pops(self):
        """POPS's text address, register table and frame-wait site (cached)."""
        if self._pops is None:
            r = self.l.check('modinfo', '@pops')
            m = re.search(r'TextAddr: 0x([0-9A-F]+)', r.text)
            n = re.search(r'TextSize: 0x([0-9A-F]+)', r.text)
            if not m or not n:
                raise PspLinkError('POPS is not running')
            text, size = int(m.group(1), 16), int(n.group(1), 16)
            img = self.l.read(text, size)
            t = img.find(REGTABLE_SIG)
            f = img.find(LOOKUP_SIG) - 4
            if t < 0 or img.find(REGTABLE_SIG, t + 1) >= 0 or f < 0 or img.find(LOOKUP_SIG, f + 5) >= 0:
                raise PspLinkError('unknown POPS build: register table or block lookup not found once')
            w = struct.unpack_from('<I', img, f)[0]
            if w >> 16 != 0x1b20:
                raise PspLinkError('unknown POPS build: block lookup does not start with blez t9')
            event = f + 4 + ((((w & 0xffff) ^ 0x8000) - 0x8000) << 2)
            twin = struct.unpack_from('<5I', img, event - 0x18)
            if twin[:2] != (0xaf8201a0, 0xaf9f01b4) or twin[2] != struct.unpack_from('<I', img, event)[0]:
                raise PspLinkError('unknown POPS build: no loop event entry before the event entry')
            self._pops = {'text': text, 'regtable': list(img[t:t + 32]), 'event': text + event}
        return self._pops

    def at_event(self, fn, timeout=3.0):
        """Stop popsmain where the dynarec enters POPS (guest registers live,
        no translation in progress), run fn(), and let it go on."""
        P = self.pops()
        bps = (P['event'], P['event'] - 0x10)
        for bp in bps:
            self.l.check('bpset', '0x%08x' % bp)
        try:
            t0 = time.time()
            while not any('EPC 0x%08X' % bp in self.l.cmd('exlist').text for bp in bps):
                if time.time() - t0 > timeout:
                    raise PspLinkError('the dynarec did not enter POPS in %gs (hung?)' % timeout)
                time.sleep(0.05)
            return fn()
        finally:
            for bp in bps:
                self.l.cmd('bpdel', '0x%08x' % bp)
            self.l.cmd('exresume')

    def flush(self, also=()):
        """Make POPS throw away all translated code at its next translation."""
        def f():
            self.l.write(SCRATCH_EMIT, struct.pack('<I', EMIT_FULL))
            self.l.write(SCRATCH_VECXLAT, bytes(4))
            nxt = struct.unpack('<I', self.l.read(SCRATCH_PC, 4))[0]
            for ga in (VECTOR, nxt) + tuple(also):
                self.l.write(XLAT_TABLE + (ga & 0x1FFFFC), bytes(4))
        self.at_event(f)

    def flushed(self, timeout=5.0):
        t0 = time.time()
        while struct.unpack('<I', self.l.read(SCRATCH_EMIT, 4))[0] >= EMIT_FULL:
            if time.time() - t0 > timeout:
                return False
            time.sleep(0.05)
        return True

    def live_regs(self, timeout=3.0):
        """Stop popsmain where the dynarec enters POPS; returns (guest regs, sources, pc)."""
        P = self.pops()

        def grab():
            gpr = {k: int(v, 16) for k, v in re.findall(r'(\w\w):0x([0-9A-F]{8})', self.l.check('exprint').text)}
            fpr = {int(k): int(v, 16) for k, v in re.findall(r'fpr(\d\d):0x([0-9A-F]{8})', self.l.check('exprfpu', 'x').text)}
            return gpr, fpr, struct.unpack('<33I', self.l.read(SCRATCH_REGS, 33 * 4))
        gpr, fpr, slots = self.at_event(grab, timeout)
        regs, src = self.merge(gpr, fpr, slots)
        return regs, src, slots[32]

    def merge(self, gpr, fpr, slots):
        """Guest registers from Allegrex GPRs, FPU words and the scratchpad slots."""
        P = self.pops()
        regs, src = [], []
        for n, v in enumerate(P['regtable']):
            if n == 0:
                regs.append(0); src.append('')
            elif v == 255:
                regs.append(slots[n]); src.append('slot')
            elif v >= 224:
                if 256 - v not in fpr:
                    raise PspLinkError('no FPU registers in the capture (exprfpu x needs the pop-fe psplink)')
                regs.append(fpr[256 - v]); src.append('f%d' % (256 - v))
            else:
                regs.append(gpr[REGNAMES[v]]); src.append(REGNAMES[v])
        return regs, src

    # ---- commands: each takes the argument list, prints, returns nothing ----
    def c_help(self, a):
        """help: this list"""
        for n in sorted(k for k in dir(self) if k.startswith('c_')):
            print('  ' + getattr(self, n).__doc__)
        print('  anything else goes to psplink (thlist, bpset, exprint, scrshot, ...)')

    def c_popsinfo(self, a):
        """popsinfo: where POPS and the guest are"""
        r = self.l.cmd('modinfo', '@pops')
        for ln in r.lines[:3]:
            print(ln)
        print('PS1 RAM at PSP 0x%08x' % PS1RAM_BASE)
        v = self.g.read(0x80000080, 16)
        print('guest vector 0x80000080: ' + ' '.join('%08x' % w for w in struct.unpack('<4I', v)))
        print('BIOS PCB pointer (0x80000108): 0x%08x' % self.g.w32(0x80000108))
        for ln in self.l.cmd('thinfo', '@popsmain').lines[1:2]:
            print('popsmain ' + ln.strip())

    def c_popspeek(self, a):
        """popspeek addr [count]: words of PS1 RAM"""
        addr = num(a[0]) & ~3
        n = num(a[1]) if len(a) > 1 else 1
        d = self.g.read(addr, 4 * n)
        for i in range(n):
            print('%08x: %08x' % (k0(addr + 4 * i), struct.unpack_from('<I', d, 4 * i)[0]))

    def c_popspoke(self, a):
        """popspoke addr val [val...]: write words (DATA: the dynarec doesn't see code writes)"""
        addr = num(a[0]) & ~3
        self._not_watched(addr, 4 * (len(a) - 1))
        self.g.write(addr, b''.join(struct.pack('<I', num(v) & 0xffffffff) for v in a[1:]))

    def c_popsdump(self, a):
        """popsdump addr [len]: hex dump"""
        addr = num(a[0]) & ~15
        n = num(a[1]) if len(a) > 1 else 0x100
        d = self.g.read(addr, n)
        for i in range(0, n, 16):
            b = d[i:i + 16]
            print('%08x  %-48s %s' % (k0(addr + i), ' '.join('%02x' % x for x in b),
                                      ''.join(chr(x) if 32 <= x < 127 else '.' for x in b)))

    def c_popssave(self, a):
        """popssave addr len file: PS1 RAM to a local file (popssave ram FILE: all 2 MB)"""
        if a[0] == 'ram':
            d, out = self.g.ram(), a[1]
        else:
            d, out = self.g.read(num(a[0]), num(a[1])), a[2]
        with open(out, 'wb') as f:
            f.write(d)
        print('wrote %d bytes to %s' % (len(d), out))

    def c_popsdis(self, a):
        """popsdis addr [count]: disassemble guest code"""
        addr = num(a[0]) & ~3
        n = num(a[1]) if len(a) > 1 else 16
        d = self.g.read(addr, 4 * n)
        for ln in disasm(struct.unpack('<%dI' % n, d), k0(addr)):
            print(ln)

    def c_popsfind(self, a):
        """popsfind value [mask]: words in PS1 RAM equal to value under mask"""
        v = num(a[0]) & 0xffffffff
        m = num(a[1]) & 0xffffffff if len(a) > 1 else 0xffffffff
        d = self.g.ram()
        hits = [i for i in range(0, PS1RAM_SIZE, 4) if struct.unpack_from('<I', d, i)[0] & m == v & m]
        for i in hits[:64]:
            print('%08x: %08x' % (k0(i), struct.unpack_from('<I', d, i)[0]))
        print('%d hits%s' % (len(hits), ' (first 64 shown)' if len(hits) > 64 else ''))

    def c_popsregs(self, a):
        """popsregs: LIVE guest registers and PC, read where the dynarec next enters POPS"""
        regs, src, pc = self.live_regs()
        print('LIVE guest registers (source in brackets)')
        for i in range(0, 32, 4):
            print('  '.join('%-2s %08x %-5s' % (REGNAMES[j], regs[j], '(%s)' % src[j] if src[j] else '')
                            for j in range(i, i + 4)))
        hit = self.g.w32(HIT)
        if hit and HANDLER_AT <= pc < HIT:
            print('pc %08x: stopped at guest breakpoint %08x (k0 is the handler\'s)' % (hit, hit))
        else:
            print('pc %08x (next guest instruction)' % pc)

    def c_popsbiosregs(self, a):
        """popsbiosregs: guest registers the BIOS saved at the last guest exception (STALE)"""
        pcb = self.g.w32(0x80000108)
        if g2p(pcb) is None or g2p(self.g.w32(pcb)) is None:
            print('no plausible BIOS TCB (PCB pointer 0x%08x)' % pcb)
            return
        tcb = self.g.w32(pcb)
        r = struct.unpack('<37I', self.g.read(tcb + 8, 37 * 4))
        print('saved at the last guest exception, TCB 0x%08x (STALE: not where the guest is now)' % tcb)
        names = REGNAMES + ['epc', 'hi', 'lo', 'sr', 'cause']
        for i in range(0, 37, 4):
            print('  '.join('%-5s %08x' % (names[j], r[j]) for j in range(i, min(i + 4, 37))))

    def c_popsdyn(self, a):
        """popsdyn: POPS dynarec state: guest register slots in the scratchpad (PARTIAL)"""
        # Measured on pops_03g (memory: pops-guest-register-file): guest rN at
        # 0x10120+4*N, the guest PC where POPS left recompiled code at 0x101a0.
        # Some guest registers live in Allegrex registers instead (s7 looked
        # like guest sp), so their slots are stale or junk.
        self.l.check('thsusp', '@popsmain')
        try:
            d = self.l.read(0x10120, 0x88)
        finally:
            self.l.check('thresm', '@popsmain')
        r = struct.unpack('<34I', d)
        print('scratchpad guest register slots (PARTIAL: pinned registers are stale here)')
        for i in range(0, 32, 4):
            print('  '.join('%-3s %08x' % (REGNAMES[j], r[j]) for j in range(i, i + 4)))
        print('guest PC at the last dynarec exit (0x101a0): %08x' % r[32])

    # ---- guest breakpoints ----
    def _bpfile(self):
        return os.path.join(self.l.hostdir, '.popsdbg_bp.json')

    def _bps(self):
        try:
            with open(self._bpfile()) as f:
                return {int(k): v for k, v in json.load(f).items()}
        except (OSError, ValueError):
            return {}

    def _save_bps(self, bps):
        with open(self._bpfile(), 'w') as f:
            json.dump({str(k): v for k, v in bps.items()}, f)

    def _words(self, a, n):
        return list(struct.unpack('<%dI' % n, self.g.read(a, 4 * n)))

    def _hook(self):
        v = self._words(VECTOR, 8)
        if v == HOOK_VECTOR:
            return
        if v != BIOS_VECTOR + [0, 0, 0, 0] or any(self._words(HANDLER_AT, 18)):
            raise ValueError('guest vector or handler area not as expected: not hooking')
        self.l.check('thsusp', '@popsmain')
        try:
            self.g.write(HANDLER_AT, struct.pack('<%dI' % len(HANDLER), *HANDLER) + bytes(0x58 - 0x10 - 4 * len(HANDLER)))
            self.g.write(VECTOR, struct.pack('<8I', *HOOK_VECTOR))
        finally:
            self.l.check('thresm', '@popsmain')
        self.flush()

    def c_popsbp(self, a):
        """popsbp addr: guest breakpoint at any instruction"""
        addr = ram_addr(num(a[0]))
        bps = self._bps()
        if addr in bps:
            print('already set')
            return
        self._not_watched(addr, 4)
        self._hook()
        bps[addr] = self.g.w32(addr)
        self._save_bps(bps)
        self.g.write(addr, struct.pack('<I', BREAK))
        self.flush()
        print('breakpoint at %08x (was %08x)%s' % (addr, bps[addr], '' if self.flushed() else
              ' (POPS has not retranslated yet: it will at its next new block)'))
        if bps[addr] == 0xffffffff:
            print('warning: %08x held ffffffff, which is not code: is the program loaded yet? If code '
                  'loads over the breakpoint, the breakpoint is lost (popsbpdel will not restore it)' % addr)

    def _restore(self, addr, orig, quiet=False):
        """Put the original word back, but only if our break is still there.  If the
        game loaded new code over the breakpoint (an overlay, or the main program
        loading after the boot program), the saved word is stale: writing it back
        would corrupt the new code (HoD 2026-12-22: a breakpoint set during the
        intro restored 0xffffffff over the freshly loaded jal and crashed the game)."""
        now = self.g.w32(addr)
        if now == BREAK:
            self.g.write(addr, struct.pack('<I', orig))
            if not quiet:
                print('removed %08x' % addr)
        else:
            print('removed %08x from the list; memory left alone: it now holds %08x, not our break '
                  '(new code was loaded over it)' % (addr, now))

    def c_popsbpdel(self, a):
        """popsbpdel addr|all: remove guest breakpoints (restores the words)"""
        bps = self._bps()
        gone = []
        for addr in (list(bps) if a[0] == 'all' else [ram_addr(num(a[0]))]):
            if addr in bps:
                self._restore(addr, bps.pop(addr))
                gone.append(addr)
        self._save_bps(bps)
        if gone:
            self.flush(gone)

    def c_popsbplist(self, a):
        """popsbplist: guest breakpoints, and the one hit now"""
        for addr, w in sorted(self._bps().items()):
            print('%08x (orig %08x)' % (addr, w))
        hit = self.g.w32(HIT)
        print('hit: %08x' % hit if hit else 'none hit')

    def c_popswait(self, a):
        """popswait [secs]: wait for a guest breakpoint hit, then show the live registers"""
        t0, limit = time.time(), float(a[0]) if a else 30.0
        while not self.g.w32(HIT):
            if time.time() - t0 > limit:
                print('no hit in %gs' % limit)
                return
            time.sleep(0.1)
        print('hit at %08x' % self.g.w32(HIT))
        self.c_popsregs([])

    def _release(self, hit, plant=None):
        """Restore the breakpoint word at hit (or hit+4, a delay slot), optionally
        plant a one-shot break at `plant`, flush once, and let the guest go."""
        bps = self._bps()
        at = hit if hit in bps else hit + 4 if hit + 4 in bps else None
        if at is not None:
            self._restore(at, bps.pop(at), quiet=True)
        if plant is not None and plant not in bps:
            bps[plant] = self.g.w32(plant)
            self.g.write(plant, struct.pack('<I', BREAK))
        self._save_bps(bps)
        self.flush((hit,) + ((plant,) if plant is not None else ()))
        self.g.write(HIT, bytes(4))         # so a wait cannot see this hit again
        self.g.write(RELEASE, struct.pack('<I', 1))

    def _wait_hit(self, limit):
        t0 = time.time()
        while not self.g.w32(HIT):
            if time.time() - t0 > limit:
                return None
            time.sleep(0.02)
        return self.g.w32(HIT)

    def c_popsgo(self, a):
        """popsgo: continue from a guest breakpoint (the breakpoint is removed)"""
        hit = self.g.w32(HIT)
        if not hit:
            print('no breakpoint hit')
            return
        self._release(hit)
        print('continuing from %08x' % hit)

    def step(self, over_calls=False, limit=5.0):
        """One guest instruction (a branch with its delay slot) from a breakpoint
        stop.  Returns (new pc, note); None for pc if it did not stop again."""
        hit = self.g.w32(HIT)
        if not hit:
            raise ValueError('the guest is not stopped at a breakpoint (popsbp, popswait first)')
        regs, src, pc = self.live_regs()
        bps = self._bps()
        w = bps.get(hit, self.g.w32(hit))       # the real instruction, not our break
        nxt, note = next_pc(hit, w, regs, over_calls)
        if nxt == hit:
            raise ValueError('%08x branches to itself: use popsbp on the exit and popsgo' % hit)
        nxt = ram_addr(nxt) if (nxt & 0x1FFFFFFF) < 0x800000 else None
        if nxt is None:
            raise ValueError('the next instruction is in BIOS ROM; use popsnext at the call site, or popsbp + popsgo')
        self._release(hit, nxt)
        return self._wait_hit(limit), note

    def _show_stop(self, pc, note):
        w = self._bps().get(pc, self.g.w32(pc))
        print('%s%s' % (disasm([w], pc)[0], '   ; ' + note if note else ''))

    def c_popsstep(self, a):
        """popsstep [n]: execute n guest instructions (a branch and its delay slot count as one), then show the registers"""
        for i in range(int(a[0]) if a else 1):
            pc, note = self.step()
            if pc is None:
                print('the guest did not stop again (it may be waiting, or the code was left another way)')
                return
            self._show_stop(pc, note)
        self.c_popsregs([])

    def c_popsnext(self, a):
        """popsnext [n]: like popsstep, but a call (jal, jalr, bltzal, bgezal) runs to its return"""
        for i in range(int(a[0]) if a else 1):
            pc, note = self.step(over_calls=True, limit=30.0)
            if pc is None:
                print('the guest did not stop again (it may be waiting, or the code was left another way)')
                return
            self._show_stop(pc, note)
        self.c_popsregs([])

    def c_popsunhook(self, a):
        """popsunhook: remove all guest breakpoints and the exception hook"""
        self.c_popsbpdel(['all'])
        if self.g.w32(HIT):
            self.g.write(RELEASE, struct.pack('<I', 1))
            time.sleep(0.2)
        if self._words(VECTOR, 8) == HOOK_VECTOR:
            self.l.check('thsusp', '@popsmain')
            try:
                self.g.write(VECTOR, struct.pack('<8I', *(BIOS_VECTOR + [0, 0, 0, 0])))
                self.g.write(HANDLER_AT, bytes(0x58 - 0x10))
            finally:
                self.l.check('thresm', '@popsmain')
            self.flush()
        print('unhooked')

    # ---- watchpoints ----
    def _watchfile(self):
        return os.path.join(self.l.hostdir, '.popsdbg_watch.json')

    def _arm(self, w):
        self.l.check('hwset', 'DBA=0x%08x' % w['host'], 'DBAM=0x%08x' % WATCH_DBAM, 'DBD=0', 'DBDM=0',
                     'DBC=0x%x' % WATCH_DBC[w['mode']])

    def _disarm(self):
        self.l.check('hwset', 'DBC=0x%x' % DBC_IDLE)

    def _watch(self):
        try:
            with open(self._watchfile()) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def _not_watched(self, addr, n):
        """psplink writing the watched word itself would trap its own thread: refuse."""
        w = self._watch()
        if w and any(((addr + i) & 0x1FFFFC) == (w['addr'] & 0x1FFFFC) for i in range(0, max(n, 1), 4)):
            raise ValueError('%08x is watched: popswatchdel first' % w['addr'])

    def c_popswatch(self, a):
        """popswatch addr [w|r|rw]: hardware watchpoint on one guest word (default w: writes)"""
        addr = ram_addr(num(a[0]))
        mode = a[1] if len(a) > 1 else 'w'
        if mode not in WATCH_DBC:
            raise ValueError('mode is w, r or rw')
        w = {'addr': addr, 'host': PS1RAM_BASE | (addr & 0x1FFFFC), 'mode': mode}
        self._arm(w)
        with open(self._watchfile(), 'w') as f:
            json.dump(w, f)
        print('watching %08x (host %08x) for %s' % (addr, w['host'], {'w': 'writes', 'r': 'reads', 'rw': 'reads and writes'}[mode]))

    def c_popswatchdel(self, a):
        """popswatchdel: remove the watchpoint"""
        self._disarm()
        try:
            os.remove(self._watchfile())
        except OSError:
            pass
        print('watchpoint removed')

    def _debug_hit(self):
        for m in re.finditer(r'Exception (\d+)\s*: EPC 0x([0-9A-F]{8}), Cause DEBUG \(([^)]*)\)', self.l.cmd('exlist').text):
            if 'D' in m.group(3):
                return int(m.group(1)), int(m.group(2), 16)
        return None

    def c_popswatchwait(self, a):
        """popswatchwait [secs]: wait for the watchpoint, then show who wrote/read it"""
        w = self._watch()
        if not w:
            print('no watchpoint set')
            return
        t0, limit = time.time(), float(a[0]) if a else 30.0
        while True:
            h = self._debug_hit()
            if h:
                break
            if time.time() - t0 > limit:
                print('no access in %gs' % limit)
                return
            time.sleep(0.05)
        self._disarm()          # nothing else may trap while we look
        ex = self.l.check('exprint').text
        th = re.search(r'Th Name\s+- (\S+)', ex)
        gpr = {k: int(v, 16) for k, v in re.findall(r'(\w\w):0x([0-9A-F]{8})', ex)}
        epc = h[1]
        print('watchpoint %08x hit: host pc %08x, thread %s' % (w['addr'], epc, th.group(1) if th else '?'))
        self._explain(w, epc, gpr)
        print('popsmain is stopped: popspeek/popsdump work; popswatchgo continues and re-arms, popswatchdel + exresume ends')

    def _explain(self, w, epc, gpr):
        P = self.pops()
        text = P['text']
        host, how = None, ''
        if CODE_CACHE[0] <= epc < CODE_CACHE[1]:
            host, how = epc, 'translated code'
        elif text <= epc < text + 0x100000:
            print('  in POPS text+%x, called from %08x' % (epc - text, gpr.get('ra', 0)))
            if CODE_CACHE[0] <= gpr.get('ra', 0) < CODE_CACHE[1]:
                host, how = gpr['ra'], 'a POPS helper called from translated code'
        if host is None:
            pc = struct.unpack('<I', self.l.read(SCRATCH_PC, 4))[0]
            print('  not a guest instruction (POPS itself, e.g. a DMA copy); last guest block exit pc %08x' % pc)
            return
        tab = struct.unpack('<655360I', self.l.read(XLAT_TABLE, 0x280000))
        best, gstart = 0, None
        for i, hv in enumerate(tab):
            if best < hv <= host and CODE_CACHE[0] <= hv:
                best, gstart = hv, i * 4
        if gstart is None:
            print('  %s, but no translated block found below %08x' % (how, host))
            return
        g = (0xbfc00000 | (gstart & 0x1fffff)) if gstart & 0x200000 else (0x80000000 | gstart)
        try:
            fpr = {int(k): int(v, 16) for k, v in re.findall(r'fpr(\d\d):0x([0-9A-F]{8})', self.l.check('exprfpu', 'x').text)}
            slots = struct.unpack('<33I', self.l.read(SCRATCH_REGS, 33 * 4))
            regs, _ = self.merge(gpr, fpr, slots)
        except (PspLinkError, KeyError):
            regs = None
        print('  %s in the guest block at %08x' % (how, g))
        if g >= 0xbfc00000:
            print('  (BIOS ROM block: no disassembly)')
            return
        words = struct.unpack('<64I', self.g.read(g, 256))
        ops = STORES if w['mode'] == 'w' else dict(STORES, **LOADS) if w['mode'] == 'rw' else LOADS
        cands, end = [], len(words)
        for i, x in enumerate(words):
            if is_branch(x):
                end = i + 2
            if i >= end:
                break
            if x >> 26 in ops:
                ea = None if regs is None else (regs[(x >> 21) & 31] + s16(x)) & 0xFFFFFFFF
                hit = ea is not None and (ea & 0x1FFFFC) == (w['addr'] & 0x1FFFFC)
                cands.append((g + 4 * i, x, ea, hit))
        for a, x, ea, hit in cands:
            print('  %s %s%s' % ('=>' if hit else '  ', disasm([x], a)[0],
                                 '' if ea is None else '   ; address %08x' % ea))
        if cands and not any(c[3] for c in cands):
            print('  (no access in this block computes to the watched word with the registers now:'
                  ' its base register may have changed since; the candidates are listed)')

    def c_popswatchgo(self, a):
        """popswatchgo: let POPS continue after a watchpoint hit, and re-arm it"""
        w = self._watch()
        self.l.check('exresume')
        if w:
            time.sleep(0.05)
            self._arm(w)
            print('continuing; watchpoint re-armed')

    def c_popsstop(self, a):
        """popsstop: freeze the emulated PS1 (suspend popsmain)"""
        print(self.l.cmd('thsusp', '@popsmain').text.strip() or 'stopped')

    def c_popscont(self, a):
        """popscont: continue the emulated PS1"""
        print(self.l.cmd('thresm', '@popsmain').text.strip() or 'running')

    def run(self, line):
        a = shlex.split(line)
        if not a:
            return
        f = getattr(self, 'c_' + a[0], None)
        try:
            if f:
                f(a[1:])
            else:
                r = self.l.cmd(*a)
                sys.stdout.write(r.text)
                for ad, w in r.disasm:
                    print(disasm([w], ad)[0])
                if not r.ok:
                    print('(psplink: error)')
        except (PspLinkError, ValueError, IndexError) as e:
            print('error: %s' % e)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--hostdir', required=True, help='directory usbhostfs_pc serves as host0:')
    ap.add_argument('command', nargs='*')
    o = ap.parse_args()
    link = PspLink(o.hostdir)
    try:
        repl(Debugger(link), o.command)
    finally:
        link.close()


def repl(d, command):
    if command:
        d.run(' '.join(command))
        return
    try:
        import readline  # noqa: F401
    except ImportError:
        pass
    while True:
        try:
            line = input('popsdbg> ')
        except EOFError:
            break
        if line.strip() in ('quit', 'exit'):
            break
        d.run(line)


if __name__ == '__main__':
    main()
