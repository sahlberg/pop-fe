#!/usr/bin/env python3
"""ps3dbg: debug a PS1 game running under the PS3's PS1 emulator (ps1_netemu).

Talks to webMAN MOD's PS3MAPI server (TCP 7887) over the network: nothing is
installed on the PS3 beyond webMAN MOD.  All the logic is here.

    ps3dbg.py --ps3 IP                                   # interactive
    ps3dbg.py --ps3 IP regs                              # one command
    ps3dbg.py --ps3 IP "waitboot; trace 0x80016f0c=CdControl; tracelog 600 cd.log"

See README.md in this directory.
"""
import argparse
import os
import re
import socket
import struct
import sys
import time

# ---- where ps1_netemu keeps the PS1 machine (Rebug 4.90 CEX, found 2026-12) ----
PS1RAM = 0x770780          # 2 MB of PS1 RAM, little-endian, PS1 address & 0x1fffff
GPR = 0x76c080             # r0..r31, big-endian u32
COP0 = 0x76c100            # cop0 r0..r31, big-endian (SR 12, Cause 13, EPC 14)
HILO = 0x76c180            # hi, lo, big-endian
PS1RAM_SIZE = 0x200000

REGNAMES = ['zr', 'at', 'v0', 'v1', 'a0', 'a1', 'a2', 'a3', 't0', 't1', 't2', 't3', 't4', 't5', 't6', 't7',
            's0', 's1', 's2', 's3', 's4', 's5', 's6', 's7', 't8', 't9', 'k0', 'k1', 'gp', 'sp', 'fp', 'ra']

# ---- the call tracer: guest code, all in PS1 RAM ----
# BIOS vector 0x80000080 is `lui k0,0; addiu k0,k0,0xc80; jr k0; nop`.  Changing
# the ONE word at 0x80000084 to `addiu k0,k0,0x10` sends every exception to a
# 4-word jump at 0x80000010 (unused by the PS3's BIOS; 0x60/0x68 are NOT free),
# which jumps to the handler in a free RAM area.  The handler sends anything but
# a `break` back to 0xc80; for a break at a traced function it appends
# {EPC, a0, a1, a2, a3, ra, [a1], [a1+4]} to a ring and returns through a
# trampoline that runs the displaced instruction and jumps to entry+4.  The
# game never waits for the PC: if the PC goes away, logging just continues.
VECTOR, VEC_BIOS, VEC_HOOK = 0x80000080, 0x275a0c80, 0x275a0010
BIOS_VECTOR = [0x3c1a0000, VEC_BIOS, 0x03400008, 0x00000000]
DISPATCH = 0x80000010
BREAK = 0x0000000d
DEFAULT_AREA = 0x801e8000  # free in Bust-a-Move 4; use `freescan` for other games
AREA_SIZE = 0x3000
# area layout
O_CODE, O_TRAMP, O_TABLE, O_MAGIC, O_COUNT, O_OFF, O_RING = 0x0, 0x400, 0x600, 0xff0, 0xff8, 0xffc, 0x1000
TABLE_ENTRY = 24           # addr, displaced word, 16-byte name
RING_MASK = 0x1fe0         # 256 entries of 32 bytes
MAX_HOOKS = 24             # handler space: 0x400 bytes
MAGIC = 0x50533344         # 'PS3D'

CDCMD = {0: 'Sync', 1: 'Getstat', 2: 'Setloc', 3: 'Play', 4: 'Forward', 5: 'Backward', 6: 'ReadN',
         7: 'Standby', 8: 'Stop', 9: 'Pause', 0xa: 'Init', 0xb: 'Mute', 0xc: 'Demute', 0xd: 'Setfilter',
         0xe: 'Setmode', 0xf: 'Getparam', 0x10: 'GetlocL', 0x11: 'GetlocP', 0x13: 'GetTN', 0x14: 'GetTD',
         0x15: 'SeekL', 0x16: 'SeekP', 0x19: 'Test', 0x1a: 'GetID', 0x1b: 'ReadS', 0x1c: 'Reset'}


def num(s):
    return int(s, 0)


def k0(a):
    return 0x80000000 | (a & 0x1fffff)


def ram_addr(a):
    """A PS1 RAM address in any segment (kuseg/kseg0/kseg1), as kseg0."""
    if (a & 0x1fffffff) >= PS1RAM_SIZE:
        raise ValueError('%08x is not PS1 RAM' % a)
    return k0(a)


# ---------------------------------------------------------------- PS3MAPI
class PS3MAPI:
    """Minimal client for webMAN MOD's PS3MAPI server (an FTP-like protocol)."""

    def __init__(self, host, port=7887, timeout=30):
        self.s = socket.create_connection((host, port), timeout=timeout)
        self.f = self.s.makefile('rb')
        while not self._line().startswith('230'):
            pass

    def close(self):
        for x in (self.f, self.s):
            try:
                x.close()
            except OSError:
                pass

    def _line(self):
        ln = self.f.readline()
        if not ln:
            raise IOError('PS3MAPI closed the connection')
        return ln.decode('latin1').strip()

    def _expect(self, codes):
        # skip stale replies: a late 2xx from an earlier command shifts every later one
        while True:
            r = self._line()
            if r[:3] in codes or r[:1] in '45':
                return r

    def cmd(self, c):
        self.s.sendall((c + '\r\n').encode())
        return self._line()

    def pids(self):
        r = self.cmd('PROCESS GETALLPID')
        return [int(x) for x in r[4:].split('|') if x.strip() and int(x)]

    def name(self, pid):
        return self.cmd('PROCESS GETNAME %d' % pid)[4:]

    def _pasv(self):
        self.s.sendall(b'PASV\r\n')
        r = self._expect(('227',))
        h = [int(x) for x in re.search(r'\((\d+),(\d+),(\d+),(\d+),(\d+),(\d+)\)', r).groups()]
        return socket.create_connection(('%d.%d.%d.%d' % tuple(h[:4]), h[4] * 256 + h[5]), timeout=30)

    def memget(self, pid, addr, size):
        d = self._pasv()
        self.s.sendall(('MEMORY GET %d %X %d\r\n' % (pid, addr, size)).encode())
        r = self._expect(('150',))
        if not r.startswith('150'):
            d.close()
            raise IOError(r)
        buf = bytearray()
        while len(buf) < size:
            b = d.recv(min(65536, size - len(buf)))
            if not b:
                break
            buf += b
        d.close()
        r = self._expect(('226',))
        if not r.startswith('226'):
            raise IOError(r)
        return bytes(buf)

    def memset(self, pid, addr, data):
        d = self._pasv()
        self.s.sendall(('MEMORY SET %d %X\r\n' % (pid, addr)).encode())
        r = self._expect(('150',))
        if not r.startswith('150'):
            d.close()
            raise IOError(r)
        d.sendall(bytes(data))
        d.shutdown(socket.SHUT_WR)
        d.close()
        r = self._expect(('226',))
        if not r.startswith('226'):
            raise IOError(r)


def netemu_pids(host):
    """ps1_netemu process ids, from the process list only (never reads memory)."""
    m = PS3MAPI(host)
    try:
        return [p for p in m.pids() if 'netemu' in m.name(p)]
    finally:
        m.close()


class Guest:
    """The PS1 inside ps1_netemu."""

    def __init__(self, host):
        self.host = host
        self.connect()

    def connect(self):
        self.m = PS3MAPI(self.host)
        p = [p for p in self.m.pids() if 'netemu' in self.m.name(p)]
        if not p:
            self.m.close()
            raise IOError('no ps1_netemu process: is a PS1 game running?')
        if getattr(self, 'pid', p[0]) != p[0]:
            self.m.close()
            raise IOError('the game restarted (pid 0x%x, was 0x%x): its RAM is a new game\'s' % (p[0], self.pid))
        self.pid = p[0]

    def _retry(self, fn):
        # A timed-out request leaves the PS3MAPI session out of step: start a
        # fresh one and repeat.  Every request here is idempotent.
        for attempt in range(3):
            try:
                return fn()
            except (IOError, OSError) as e:
                if attempt == 2:
                    raise
                print('  PS3MAPI: %s; reconnecting' % (e or type(e).__name__), flush=True)
                self.m.close()
                time.sleep(2)
                self.connect()

    def read(self, addr, n):
        a = addr & 0x1fffff
        assert a + n <= PS1RAM_SIZE
        return self._retry(lambda: self.m.memget(self.pid, PS1RAM + a, n))

    def write(self, addr, data):
        a = addr & 0x1fffff
        assert a + len(data) <= PS1RAM_SIZE
        self._retry(lambda: self.m.memset(self.pid, PS1RAM + a, data))

    def w32(self, addr):
        return struct.unpack('<I', self.read(addr, 4))[0]

    def put32(self, addr, v):
        self.write(addr, struct.pack('<I', v & 0xffffffff))

    def words(self, addr, n):
        return list(struct.unpack('<%dI' % n, self.read(addr, 4 * n)))

    def ram(self):
        return self.read(0, PS1RAM_SIZE)

    def regs(self):
        g = struct.unpack('>32I', self._retry(lambda: self.m.memget(self.pid, GPR, 128)))
        c = struct.unpack('>32I', self._retry(lambda: self.m.memget(self.pid, COP0, 128)))
        hi, lo = struct.unpack('>2I', self._retry(lambda: self.m.memget(self.pid, HILO, 8)))
        return g, c, hi, lo


# ---------------------------------------------------------------- MIPS helpers
def disasm(words, addr):
    try:
        import capstone
    except ImportError:
        return ['%08x: %08x' % (addr + 4 * i, w) for i, w in enumerate(words)]
    md = capstone.Cs(capstone.CS_ARCH_MIPS, capstone.CS_MODE_MIPS32 + capstone.CS_MODE_LITTLE_ENDIAN)
    out = []
    for i, w in enumerate(words):
        a = addr + 4 * i
        if w == 0x42000010:
            txt = 'rfe'
        else:
            ins = list(md.disasm(struct.pack('<I', w), a))
            txt = '%-8s %s' % (ins[0].mnemonic, ins[0].op_str) if ins else '.word 0x%08x' % w
        out.append('%08x: %08x  %s' % (a, w, txt))
    return out


def is_branch(w):
    """True for any MIPS I jump/branch (incl. jal/jalr/syscall/break/rfe/eret)."""
    op = w >> 26
    if op in (1, 2, 3, 4, 5, 6, 7, 0x14, 0x15, 0x16, 0x17):
        return True
    if op == 0 and (w & 0x3f) in (0x08, 0x09, 0x0c, 0x0d):
        return True
    if op == 0x10 and (w & 0x3f) in (0x10, 0x18):
        return True
    return False


def I(op, rs, rt, imm):
    return (op << 26) | (rs << 21) | (rt << 16) | (imm & 0xffff)


ZERO, K0, K1, A0, A1, A2, A3, RA = 0, 26, 27, 4, 5, 6, 7, 31
lui = lambda rt, imm: I(0x0f, 0, rt, imm)
ori = lambda rt, rs, imm: I(0x0d, rs, rt, imm)
addiu = lambda rt, rs, imm: I(0x09, rs, rt, imm)
andi = lambda rt, rs, imm: I(0x0c, rs, rt, imm)
xori = lambda rt, rs, imm: I(0x0e, rs, rt, imm)
lw = lambda rt, off, base: I(0x23, base, rt, off)
sw = lambda rt, off, base: I(0x2b, base, rt, off)
srl = lambda rd, rt, sa: (rt << 16) | (rd << 11) | (sa << 6) | 0x02
addu = lambda rd, rs, rt: (rs << 21) | (rt << 16) | (rd << 11) | 0x21
jr = lambda rs: (rs << 21) | 0x08
j = lambda a: (0x02 << 26) | ((a >> 2) & 0x3ffffff)
mfc0 = lambda rt, rd: 0x40000000 | (rt << 16) | (rd << 11)
NOP, RFE = 0, 0x42000010
hi16 = lambda a: ((a + 0x8000) >> 16) & 0xffff
lo16 = lambda a: a & 0xffff


def assemble(area, hooks):
    """Handler words, trampoline words, dispatch words for hooks [(addr, orig_word)]."""
    c, L, fix = [], {}, []

    def lab(n):
        L[n] = len(c)

    def br(op, rs, rt, label):
        fix.append((len(c), label))
        c.append(I(op, rs, rt, 0))

    def base():                                                               # k1 = area
        return [lui(K1, hi16(area)), addiu(K1, K1, lo16(area))]
    c += [mfc0(K0, 13), NOP, andi(K0, K0, 0x7c), addiu(K0, K0, -0x24)]      # ExcCode == 9 (Bp)?
    br(0x04, K0, ZERO, 'brk')
    c += [NOP, addiu(K0, ZERO, 0xc80), jr(K0), NOP]                          # no: on to the BIOS
    lab('brk')
    R = O_RING
    c += base() + [lw(K0, O_OFF, K1), NOP, addu(K1, K1, K0),
                   mfc0(K0, 14), NOP,
                   sw(K0, R + 0, K1), sw(A0, R + 4, K1), sw(A1, R + 8, K1), sw(A2, R + 12, K1),
                   sw(A3, R + 16, K1), sw(RA, R + 20, K1), sw(ZERO, R + 24, K1), sw(ZERO, R + 28, K1),
                   srl(K0, A1, 21), xori(K0, K0, 0x400)]                     # a1 in 0x80000000..0x801fffff?
    br(0x05, K0, ZERO, 'skip')
    c += [andi(K0, A1, 3)]                                                    # and word-aligned?
    br(0x05, K0, ZERO, 'skip')
    c += [NOP, lw(K0, 0, A1), NOP, sw(K0, R + 24, K1), lw(K0, 4, A1), NOP, sw(K0, R + 28, K1)]
    lab('skip')
    c += base() + [lw(K0, O_OFF, K1), NOP, addiu(K0, K0, 0x20), andi(K0, K0, RING_MASK), sw(K0, O_OFF, K1),
                   lw(K0, O_COUNT, K1), NOP, addiu(K0, K0, 1), sw(K0, O_COUNT, K1),
                   mfc0(K1, 14), NOP]
    for i, (a, w) in enumerate(hooks):
        t = area + O_TRAMP + 16 * i
        c += [lui(K0, a >> 16), ori(K0, K0, a & 0xffff)]
        br(0x05, K0, K1, 'next%d' % i)
        c += [NOP, lui(K0, t >> 16), ori(K0, K0, t & 0xffff), jr(K0), RFE]  # rfe in jr's delay slot
        lab('next%d' % i)
    c += [addiu(K0, ZERO, 0xc80), jr(K0), NOP]                                # a break that is not ours
    for idx, label in fix:
        c[idx] |= (L[label] - idx - 1) & 0xffff
    assert 4 * len(c) <= O_TRAMP
    tramp = []
    for a, w in hooks:
        tramp += [w, j(a + 4), NOP, NOP]
    disp = [lui(K0, hi16(area)), addiu(K0, K0, lo16(area)), jr(K0), NOP]
    return c, tramp, disp


# ---------------------------------------------------------------- the debugger
class Debugger:
    def __init__(self, host, area=DEFAULT_AREA):
        self.host = host
        self.area = area
        self._g = None
        self.names = {}
        self.seen = None           # ring entries tracelog has shown (None: start from now)

    @property
    def g(self):
        if self._g is None:
            self._g = Guest(self.host)
        return self._g

    def run(self, line):
        for part in line.split(';'):
            a = part.split()
            if not a:
                continue
            f = getattr(self, 'c_' + a[0], None)
            if f is None:
                print('unknown command %s (help lists them)' % a[0])
                return
            try:
                f(a[1:])
            except (IOError, OSError, ValueError, AssertionError, IndexError) as e:
                print('%s: %s' % (a[0], e or type(e).__name__))
                return

    # ---- general ----
    def c_help(self, a):
        """help: this list"""
        for n in sorted(k for k in dir(self) if k.startswith('c_')):
            print('  ' + getattr(self, n).__doc__)

    def c_info(self, a):
        """info: the ps1_netemu process, a sanity check of the PS1 RAM mapping, and the tracer state"""
        g = self.g
        print('ps1_netemu pid 0x%x; PS1 RAM at process 0x%x, registers at 0x%x' % (g.pid, PS1RAM, GPR))
        v = g.words(VECTOR, 4)
        ok = v[0] == BIOS_VECTOR[0] and v[2:] == BIOS_VECTOR[2:] and v[1] in (VEC_BIOS, VEC_HOOK)
        print('exception vector 0x80000080: %s  %s' % (' '.join('%08x' % w for w in v),
              'BIOS' if v[1] == VEC_BIOS else 'HOOKED (tracer)' if v[1] == VEC_HOOK else '?'))
        if not ok:
            print('  this does not look like PS1 RAM: the addresses above may not fit this firmware')
        print('BIOS PCB pointer (0x80000108): %08x' % g.w32(0x80000108))
        self._tracer_state()

    def c_quit(self, a):
        """quit: leave (tracing, if armed, carries on in the game)"""
        raise SystemExit(0)

    # ---- memory ----
    def c_peek(self, a):
        """peek addr [count]: words of PS1 RAM"""
        addr = ram_addr(num(a[0])) & ~3
        n = num(a[1]) if len(a) > 1 else 1
        for i, w in enumerate(self.g.words(addr, n)):
            print('%08x: %08x' % (addr + 4 * i, w))

    def c_poke(self, a):
        """poke addr val [val...]: write words to PS1 RAM (code too: ps1_netemu retranslates)"""
        addr = ram_addr(num(a[0])) & ~3
        self.g.write(addr, b''.join(struct.pack('<I', num(v) & 0xffffffff) for v in a[1:]))

    def c_patch(self, a):
        """patch addr old new: write one word, only if it currently holds old (shows both)"""
        addr, old, new = ram_addr(num(a[0])) & ~3, num(a[1]) & 0xffffffff, num(a[2]) & 0xffffffff
        cur = self.g.w32(addr)
        if cur != old:
            print('%08x holds %08x, not %08x: not patched' % (addr, cur, old))
            return
        self.g.put32(addr, new)
        print(disasm([old], addr)[0])
        print(disasm([self.g.w32(addr)], addr)[0])

    def c_dump(self, a):
        """dump addr [len]: hex dump"""
        addr = ram_addr(num(a[0])) & ~15
        n = num(a[1]) if len(a) > 1 else 0x100
        d = self.g.read(addr, n)
        for i in range(0, n, 16):
            b = d[i:i + 16]
            print('%08x  %-48s %s' % (addr + i, ' '.join('%02x' % x for x in b),
                                      ''.join(chr(x) if 32 <= x < 127 else '.' for x in b)))

    def c_save(self, a):
        """save addr len file | save ram file: PS1 RAM to a local file (all 2 MB takes ~5 s)"""
        if a[0] == 'ram':
            d, out = self.g.ram(), a[1]
        else:
            d, out = self.g.read(ram_addr(num(a[0])), num(a[1])), a[2]
        with open(out, 'wb') as f:
            f.write(d)
        print('wrote %d bytes to %s' % (len(d), out))

    def c_dis(self, a):
        """dis addr [count]: disassemble guest code"""
        addr = ram_addr(num(a[0])) & ~3
        n = num(a[1]) if len(a) > 1 else 16
        for ln in disasm(self.g.words(addr, n), addr):
            print(ln)

    def c_find(self, a):
        """find value [mask]: words in PS1 RAM equal to value under mask"""
        v = num(a[0]) & 0xffffffff
        m = num(a[1]) & 0xffffffff if len(a) > 1 else 0xffffffff
        d = self.g.ram()
        hits = [i for i in range(0, PS1RAM_SIZE, 4) if struct.unpack_from('<I', d, i)[0] & m == v & m]
        for i in hits[:64]:
            print('%08x: %08x' % (k0(i), struct.unpack_from('<I', d, i)[0]))
        print('%d hits%s' % (len(hits), ' (first 64 shown)' if len(hits) > 64 else ''))

    def c_watch(self, a):
        """watch addr [len] [secs] [interval]: print a RAM range whenever it changes (read-only)"""
        addr = ram_addr(num(a[0]))
        n = num(a[1]) if len(a) > 1 else 4
        secs = float(a[2]) if len(a) > 2 else 60
        iv = max(0.2, float(a[3]) if len(a) > 3 else 0.5)
        t0, last = time.time(), None
        while time.time() - t0 < secs:
            try:
                d = self.g.read(addr, n)
            except (IOError, OSError) as e:
                print('read failed (%s)' % e)
                if 'restarted' in str(e) or 'no ps1_netemu' in str(e):
                    break
                time.sleep(2)
                continue
            except KeyboardInterrupt:
                break
            if d != last:
                print('%s %08x: %s' % (time.strftime('%H:%M:%S'), addr, d.hex(' ', 4)), flush=True)
                last = d
            time.sleep(iv)

    def c_freescan(self, a):
        """freescan [secs]: RAM that is zero in two snapshots secs apart (default 30): logger homes"""
        secs = float(a[0]) if a else 30
        r1 = self.g.ram()
        print('first snapshot taken; waiting %gs (play the game meanwhile)' % secs)
        time.sleep(secs)
        r2 = self.g.ram()
        start = None
        for i in range(0, PS1RAM_SIZE + 16, 16):
            z = i < PS1RAM_SIZE and r1[i:i + 16] == bytes(16) and r2[i:i + 16] == bytes(16)
            if z and start is None:
                start = i
            if not z and start is not None:
                if i - start >= 0x1000:
                    print('%08x len 0x%05x%s' % (k0(start), i - start,
                                                '   (fits the tracer)' if i - start >= AREA_SIZE + 0x100 else ''))
                start = None
        print('zero twice is not proof of free: prefer areas far from the stack and above the EXE\'s BSS')

    # ---- registers ----
    def c_regs(self, a):
        """regs: ps1_netemu's R3000 register file (GPRs, SR/Cause/EPC, HI/LO); no live PC exists"""
        g, c, hi, lo = self.g.regs()
        for i in range(0, 32, 4):
            print('  '.join('%-2s %08x' % (REGNAMES[k], g[k]) for k in range(i, i + 4)))
        print('sr %08x  cause %08x  epc %08x  hi %08x  lo %08x' % (c[12], c[13], c[14], hi, lo))
        print('(the registers as of ps1_netemu\'s last sync; epc is the last exception\'s pc)')

    def c_biosregs(self, a):
        """biosregs: the guest registers the BIOS saved at the last guest exception (stale)"""
        pcb = self.g.w32(0x80000108)
        tcb = self.g.w32(pcb) if (pcb & 0x1fffffff) < PS1RAM_SIZE else 0
        if not tcb or (tcb & 0x1fffffff) >= PS1RAM_SIZE:
            print('no plausible BIOS TCB (PCB pointer %08x)' % pcb)
            return
        r = struct.unpack('<37I', self.g.read(tcb + 8, 37 * 4))
        for i in range(0, 32, 4):
            print('  '.join('%-2s %08x' % (REGNAMES[k], r[k]) for k in range(i, i + 4)))
        print('epc %08x  hi %08x  lo %08x  sr %08x  cause %08x' % r[32:37])

    # ---- boot ----
    def c_waitboot(self, a):
        """waitboot [delay]: wait for the running game to quit, then for a fresh launch, then delay s (15)"""
        delay = float(a[0]) if a else 15
        self._g = None
        if netemu_pids(self.host):
            print('waiting for the running game to quit (process list only)', flush=True)
            while netemu_pids(self.host):
                time.sleep(2)
        print('no game running; waiting for a launch (process list only)', flush=True)
        while not netemu_pids(self.host):
            time.sleep(2)
        # Reading the new process's memory while it is still being created hung a
        # PS3 once; the process list is safe, so wait before the first memory read.
        print('game process seen; first memory read in %gs' % delay, flush=True)
        time.sleep(delay)
        print('ready: pid 0x%x' % self.g.pid, flush=True)

    # ---- call tracing ----
    def _hooks(self):
        """[(addr, orig)] from the table in guest RAM (empty if the tracer is not installed)."""
        if self.g.w32(self.area + O_MAGIC) != MAGIC:
            return []
        n = self.g.w32(self.area + O_MAGIC + 4)
        t = self.g.read(self.area + O_TABLE, TABLE_ENTRY * n) if n else b''
        out = []
        for i in range(n):
            h, o = struct.unpack_from('<2I', t, TABLE_ENTRY * i)
            nm = t[TABLE_ENTRY * i + 8:TABLE_ENTRY * (i + 1)].rstrip(b'\0').decode('latin1')
            if nm:
                self.names[h] = nm
            out.append((h, o))
        return out

    def _tracer_state(self):
        hooks = self._hooks()
        vec = self.g.w32(VECTOR + 4)
        if not hooks:
            print('tracer: not installed (area %08x)' % self.area)
            return
        live = [(h, o) for h, o in hooks if self.g.w32(h) == BREAK]
        print('tracer at %08x: %d hooks, %d armed, vector %s, %d calls logged' % (
            self.area, len(hooks), len(live), 'hooked' if vec == VEC_HOOK else 'BIOS', self.g.w32(self.area + O_COUNT)))
        for h, o in hooks:
            print('  %08x %-20s (displaced %08x)%s' % (h, self.names.get(h, ''), o, '' if (h, o) in live else '  [not armed]'))

    def c_trace(self, a):
        """trace addr[=name] ...: log every call to these functions (non-blocking; replaces any trace)"""
        want = []
        for s in a:
            addr, _, name = s.partition('=')
            addr = ram_addr(num(addr))
            if addr & 3:
                raise ValueError('%08x is not word-aligned' % addr)
            want.append(addr)
            if name:
                self.names[addr] = name
        if not want or len(want) > MAX_HOOKS:
            raise ValueError('give 1..%d addresses' % MAX_HOOKS)
        g = self.g
        v = g.words(VECTOR, 4)
        if v[0] != BIOS_VECTOR[0] or v[2:] != BIOS_VECTOR[2:] or v[1] not in (VEC_BIOS, VEC_HOOK):
            raise ValueError('exception vector is not the BIOS one: %s' % ' '.join('%08x' % w for w in v))
        if self._hooks():
            self.c_untrace([])
        area = g.read(self.area, AREA_SIZE)
        if area != bytes(AREA_SIZE) and struct.unpack_from('<I', area, O_MAGIC)[0] != MAGIC:
            raise ValueError('tracer area %08x..%08x is not free (see freescan, --area)' % (self.area, self.area + AREA_SIZE))
        disp = g.words(DISPATCH, 4)
        hooks = []
        for addr in want:
            w, prev = g.w32(addr), g.w32(addr - 4)
            if w == BREAK:
                raise ValueError('%08x already holds a break' % addr)
            if is_branch(w):
                raise ValueError('%08x: %s is a branch/jump: hook a non-branch instruction' % (addr, disasm([w], addr)[0][20:]))
            if is_branch(prev):
                raise ValueError('%08x is in the delay slot of %s' % (addr, disasm([prev], addr - 4)[0][20:]))
            hooks.append((addr, w))
        c, tramp, d = assemble(self.area, hooks)
        if disp not in ([0, 0, 0, 0], d):
            raise ValueError('0x80000010 is not free: %s' % ' '.join('%08x' % x for x in disp))
        # everything first, the vector word next, the breaks last
        g.write(self.area, bytes(AREA_SIZE))
        g.write(self.area + O_TRAMP, struct.pack('<%dI' % len(tramp), *tramp))
        g.write(self.area + O_CODE, struct.pack('<%dI' % len(c), *c))
        g.write(self.area + O_TABLE, b''.join(struct.pack('<2I16s', h, o, self.names.get(h, '').encode('latin1')[:16])
                                              for h, o in hooks))
        g.write(self.area + O_MAGIC, struct.pack('<2I', MAGIC, len(hooks)))
        assert g.read(self.area + O_CODE, 4 * len(c)) == struct.pack('<%dI' % len(c), *c)
        g.write(DISPATCH, struct.pack('<4I', *d))
        assert g.words(DISPATCH, 4) == d
        g.put32(VECTOR + 4, VEC_HOOK)
        for h, o in hooks:
            g.put32(h, BREAK)
        self.seen = 0
        print('tracing %d functions; tracelog shows the calls, untrace removes the hooks' % len(hooks))

    def c_untrace(self, a):
        """untrace: restore the traced instructions and the BIOS vector"""
        hooks = self._hooks()
        for h, o in hooks:
            if self.g.w32(h) == BREAK:
                self.g.put32(h, o)
        time.sleep(0.2)                      # let an exception in flight finish
        if self.g.w32(VECTOR + 4) == VEC_HOOK:
            self.g.put32(VECTOR + 4, VEC_BIOS)
        print('removed %d hooks; vector %08x' % (len(hooks), self.g.w32(VECTOR + 4)))

    def _fmt(self, e):
        epc, a0, a1, a2, a3, ra, m0, m1 = e
        n = self.names.get(epc, '%08x' % epc)
        s = 'a0=%08x a1=%08x a2=%08x a3=%08x' % (a0, a1, a2, a3)
        if n.startswith('CdControl'):
            cmd = a0 & 0xff
            s = '%-9s' % CDCMD.get(cmd, 'cmd%02x' % cmd)
            if cmd in (2, 3, 0x15, 0x16) and (a1 >> 21) == 0x400:
                b = struct.pack('<I', m0)
                s += ' %02x:%02x:%02x' % (b[0], b[1], b[2])
            elif cmd in (0xd, 0xe) and (a1 >> 21) == 0x400:
                s += ' %02x' % (m0 & 0xff)
        elif (a1 >> 21) == 0x400 and not a1 & 3:
            s += ' [a1]=%08x %08x' % (m0, m1)
        return '%-16s %-48s ra=%08x' % (n, s, ra)

    def c_tracelog(self, a):
        """tracelog [secs] [file]: show traced calls as they arrive (repeats collapsed); Ctrl-C stops"""
        secs = float(a[0]) if a else 60
        out = open(a[1], 'a') if len(a) > 1 else None
        if not self._hooks():
            raise ValueError('nothing traced (trace first)')
        cnt = self.g.w32(self.area + O_COUNT)
        seen = cnt if self.seen is None or self.seen > cnt else self.seen
        t0, last, reps = time.time(), None, 0

        def emit(s):
            print(s, flush=True)
            if out:
                out.write(s + '\n')
                out.flush()
        try:
            while time.time() - t0 < secs:
                try:
                    cnt = self.g.w32(self.area + O_COUNT)
                    if cnt != seen:
                        ring = self.g.read(self.area + O_RING, RING_MASK + 0x20)
                        if cnt - seen > 256:
                            emit('  ... %d calls lost (poll faster or trace fewer functions)' % (cnt - seen - 256))
                            seen = cnt - 256
                        for k in range(seen, cnt):
                            line = self._fmt(struct.unpack_from('<8I', ring, (k * 32) & RING_MASK))
                            if line == last:
                                reps += 1
                                continue
                            if reps:
                                emit('      (x%d more)' % reps)
                                reps = 0
                            emit('%s %6d %s' % (time.strftime('%H:%M:%S'), k, line))
                            last = line
                        seen = self.seen = cnt
                except (IOError, OSError) as e:
                    emit('  read failed (%s)' % e)
                    if 'restarted' in str(e) or 'no ps1_netemu' in str(e):
                        break
                    time.sleep(2)
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        if reps:
            emit('      (x%d more)' % reps)
        if out:
            out.close()

    # ---- finding things ----
    def c_findlibcd(self, a):
        """findlibcd: libcd's CdControl family, found through libcd's "CD_cw" string (from RAM)"""
        d = self.g.ram()
        W = struct.unpack('<%dI' % (PS1RAM_SIZE // 4), d)
        jal = {}
        for i, w in enumerate(W):
            if w >> 26 == 3:
                jal.setdefault(0x80000000 | ((w & 0x3ffffff) << 2), []).append(k0(4 * i))
        targets = sorted(jal)

        def func_of(addr):                    # the nearest call target at or below addr
            lo, hi = 0, len(targets)
            while lo < hi:
                mid = (lo + hi) // 2
                if targets[mid] <= addr:
                    lo = mid + 1
                else:
                    hi = mid
            return targets[lo - 1] if lo else None

        def a0_cmds(f):                       # the immediates the callers put in a0
            out = set()
            for site in jal.get(f, []):
                i = (site & 0x1fffff) // 4
                for jx in (i + 1, i - 1, i - 2, i - 3):
                    x = W[jx]
                    if x >> 16 in (0x3404, 0x2404):          # ori/addiu a0,zero,imm
                        out.add(x & 0xffff)
                        break
                    if x >> 26 not in (0, 1, 2, 3, 4, 5, 0x28, 0x29, 0x2b) and ((x >> 16) & 31) == A0:
                        break
            return out
        s = d.find(b'CD_cw\0')
        if s < 0:
            print('no "CD_cw" string in RAM: this game\'s libcd is not the usual one')
            return
        sa = k0(s)
        refs = []                             # lui rX,hi ... addiu/ori ?,rX,lo within 8 words
        for i, w in enumerate(W):
            if w >> 21 == 0x1e0 and (w & 0xffff) == hi16(sa):
                rx = (w >> 16) & 31
                if any(x >> 26 in (0x09, 0x0d) and (x >> 21) & 31 == rx and (x & 0xffff) == lo16(sa)
                       for x in W[i + 1:i + 9]):
                    refs.append(k0(4 * i))
        if not refs:
            print('"CD_cw" at %08x but no code refers to it' % sa)
            return
        cw = func_of(refs[0])
        print('CD_cw (libcd\'s command writer) at %08x' % cw)
        fams = sorted({func_of(site) for site in jal.get(cw, [])} - {None})
        for f in fams:
            cmds = sorted(c for c in a0_cmds(f) if c < 0x20)
            print('  %08x  called from %3d sites  a0 = %s' % (f, len(jal.get(f, [])),
                  ' '.join(CDCMD.get(c, '%x' % c) for c in cmds) or '-'))
        print('CdControl, CdControlF and CdControlB are the ones called with CD commands; trace them')
        print('with names starting "CdControl" (trace 0x...=CdControl) and tracelog decodes the commands')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--ps3', default=os.environ.get('PS3_HOST'), help='the PS3\'s IP address (or PS3_HOST)')
    ap.add_argument('--area', default=hex(DEFAULT_AREA), help='free PS1 RAM for the tracer (0x3000 bytes)')
    ap.add_argument('command', nargs='*')
    o = ap.parse_args()
    if not o.ps3:
        ap.error('--ps3 IP (or PS3_HOST) is required')
    d = Debugger(o.ps3, num(o.area))
    if o.command:
        d.run(' '.join(o.command))
        return
    try:
        import readline  # noqa: F401
    except ImportError:
        pass
    while True:
        try:
            line = input('ps3dbg> ')
        except EOFError:
            break
        if line.strip() in ('quit', 'exit'):
            break
        d.run(line)


if __name__ == '__main__':
    main()
