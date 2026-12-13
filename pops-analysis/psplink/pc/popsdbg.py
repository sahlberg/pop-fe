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
# POPS's per-frame wait on popsmain (subu t5,v0,fp; bgez t5,..): every
# pinned guest register is in its Allegrex register there (callee-saved)
FRAMEWAIT_SIG = bytes.fromhex('23685e000700a105')
SCRATCH_REGS = 0x10120      # guest rN slots
SCRATCH_PC = 0x101a0        # guest PC at the last dynarec block exit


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
            f = img.find(FRAMEWAIT_SIG)
            if t < 0 or img.find(REGTABLE_SIG, t + 1) >= 0 or f < 0 or img.find(FRAMEWAIT_SIG, f + 1) >= 0:
                raise PspLinkError('unknown POPS build: register table or frame wait not found once')
            self._pops = {'text': text, 'regtable': list(img[t:t + 32]), 'framewait': text + f}
        return self._pops

    def live_regs(self, timeout=3.0):
        """Stop popsmain at its next frame wait; returns (guest regs, sources, pc)."""
        P = self.pops()
        bp = P['framewait']
        self.l.check('bpset', '0x%08x' % bp)
        try:
            t0 = time.time()
            while 'EPC 0x%08X' % bp not in self.l.cmd('exlist').text:
                if time.time() - t0 > timeout:
                    raise PspLinkError('popsmain did not reach its frame wait in %gs (hung?)' % timeout)
                time.sleep(0.05)
            gpr = {k: int(v, 16) for k, v in re.findall(r'(\w\w):0x([0-9A-F]{8})', self.l.check('exprint').text)}
            fpr = {int(k): int(v, 16) for k, v in re.findall(r'fpr(\d\d):0x([0-9A-F]{8})', self.l.check('exprfpu', 'x').text)}
            slots = struct.unpack('<33I', self.l.read(SCRATCH_REGS, 33 * 4))
        finally:
            self.l.cmd('bpdel', '0x%08x' % bp)
            self.l.cmd('exresume')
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
        return regs, src, slots[32]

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
        """popsregs: LIVE guest registers, read at POPS's next frame wait"""
        regs, src, pc = self.live_regs()
        print('LIVE guest registers at POPS frame wait (source in brackets)')
        for i in range(0, 32, 4):
            print('  '.join('%-2s %08x %-5s' % (REGNAMES[j], regs[j], '(%s)' % src[j] if src[j] else '')
                            for j in range(i, i + 4)))
        print('pc %08x (approximate: guest PC stored at the last dynarec block exit)' % pc)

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
