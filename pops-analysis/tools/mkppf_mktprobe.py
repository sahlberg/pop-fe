"""SLUS-00330 Mortal Kombat Trilogy: where does it stop when a fight loads?

THE SYMPTOM
-----------
Select 1P game -> pick fighter -> pick opponent -> the game prints LOADING and
hangs there, eventually powering off on the PSP idle timer.  Reports say it runs
under POPS 3.02, which rules out the SLUS-00884 cause (real-silicon cache
incoherence would not care which POPS build is loaded) -- see ../README.md.
Config knobs have been tried; candidate C from ../mkt-candidates/ changed
nothing.

WHAT IS BEING INSTRUMENTED
--------------------------
The game proper is NOT the boot executable.  /SLUS_003.30 (215KB @ 0x80100000)
is a loader stub; /TRILOGY.EXE (700KB @ 0x80010000, LBA 129) is the game, and
both stay resident with their own copy of Sony's libcd.  libcd's 1995 debug
strings survive in TRILOGY.EXE and name the functions for us:

    0x800a573c  CD_sync           0x800a6c60  CD_read
    0x800a5e88  CD_cw             0x800a67ec  CD read retry
    0x800a6f18  CD_datasync (CdReadSync)      0x800a7110  CD DMA ch3 kick

The load path is that ~2KB of code.  Note CdReadSync is NOT an unbounded spin:
it deadlines on VSync(-1) + 0x1e0 frames AND caps iterations at 0x1E0000, then
prints "CD timeout:" and returns an error.  So a permanent hang cannot simply be
that loop turning -- which is exactly what these bars are meant to separate.

READING THE SCREEN -- five bars, 16px wide, growing DOWNWARD from the top.
All counters are monotonic and there is no clear, so a partial draw can never
be mistaken for a missing one (the lesson from mkppf_lite.py):

    X= 0   VSync calls      >> 7    is the guest executing at all
    X=16   CD_read calls            reads issued
    X=32   CdReadSync entries       waits entered
    X=48   CD DMA ch3 kicks >> 2    transfers actually started
    X=64   CdReadSync timeouts      reads that gave up

    all five frozen                  -> POPS stopped executing guest code
                                        (the SLUS-00884 signature)
    bar 1 growing, 2-5 frozen        -> guest alive, stuck OUTSIDE the CD path
    bars 1-3 growing, bar 4 frozen   -> waiting on a read whose DMA never starts
    bar 5 growing                    -> reads are timing out and something above
                                        libcd is retrying forever

Scratch space: 0x800b4ec8..0x800b5ef0 is a 4136-byte zero run inside the loaded
image that no lui-formed address points into.  Code goes at the bottom, the six
counters at 0x800b5e00.

    python3 mkppf_mktprobe.py
"""
import os, sys, struct

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import ppf as ppflib

# ---- TRILOGY.EXE on the disc -------------------------------------------------
EXE     = os.environ.get('MKT_EXE',
                         os.path.join(HERE, '..', 'mkt', 'TRILOGY.EXE'))
TADDR, EXEHDR = 0x80010000, 0x800
LBA, SECTOR, RAWHDR, USER = 129, 2352, 24, 2048     # /TRILOGY.EXE, MODE2/2352

CODE, CODE_END = 0x800B4EC8, 0x800B5E00             # unreferenced zero run
SBASE   = 0x800B0000                                # lui base for the counters
O_DRAW  = 0x5E00                                    # draw calls (drives throttle)
O_VSYNC = 0x5E04
O_READ  = 0x5E08
O_DSYNC = 0x5E0C
O_KICK  = 0x5E10
O_TMO   = 0x5E14
THROTTLE = 0x1F                                     # redraw every 32nd VSync

# (counter offset, right shift, X column)
BARS = [(O_VSYNC, 7, 0), (O_READ, 0, 16), (O_DSYNC, 0, 32),
        (O_KICK, 2, 48), (O_TMO, 0, 64)]

# hook site -> (counter offset, label); only VSync also redraws
SITES = [
    (0x800A47D0, O_VSYNC, 'VSync entry'),
    (0x800A6C60, O_READ,  'CD_read entry'),
    (0x800A6F18, O_DSYNC, 'CdReadSync entry'),
    (0x800A7110, O_KICK,  'CD DMA ch3 kick'),
    (0x800A6FC0, O_TMO,   'CdReadSync timeout'),
]

zero, t0, t1, t2, t3, t4, t7, sp, ra = 0, 8, 9, 10, 11, 12, 15, 29, 31
def u16(x): return x & 0xFFFF
def LUI(rt,i):      return 0x3C000000|(rt<<16)|u16(i)
def ORI(rt,rs,i):   return 0x34000000|(rs<<21)|(rt<<16)|u16(i)
def ANDI(rt,rs,i):  return 0x30000000|(rs<<21)|(rt<<16)|u16(i)
def ADDIU(rt,rs,i): return 0x24000000|(rs<<21)|(rt<<16)|u16(i)
def SLTIU(rt,rs,i): return 0x2C000000|(rs<<21)|(rt<<16)|u16(i)
def LW(rt,o,rs):    return 0x8C000000|(rs<<21)|(rt<<16)|u16(o)
def SW(rt,o,rs):    return 0xAC000000|(rs<<21)|(rt<<16)|u16(o)
def SLL(rd,rt,sa):  return (rt<<16)|(rd<<11)|((sa&31)<<6)
def SRL(rd,rt,sa):  return (rt<<16)|(rd<<11)|((sa&31)<<6)|0x02
def J(t):           return 0x08000000|((t&0x0FFFFFFF)>>2)
def JAL(t):         return 0x0C000000|((t&0x0FFFFFFF)>>2)
def JR(rs):         return (rs<<21)|0x08
def BNE(rs,rt,c,t): return 0x14000000|(rs<<21)|(rt<<16)|u16((t-(c+4))>>2)
NOP = 0

_img = open(EXE, 'rb').read()
_n = (len(_img) - EXEHDR) // 4
_w = struct.unpack_from(f'<{_n}I', _img, EXEHDR)
def insn(va): return _w[(va - TADDR) // 4]
def is_branch(x):
    op = x >> 26
    return op in (1,2,3,4,5,6,7) or (op == 0 and (x & 0x3F) in (0x08, 0x09))


def draw(base):
    """Bars grow downward; height = value. Fully inlined so $ra survives."""
    a = lambda i: base + i*4
    b = [ADDIU(sp,sp,-32),
         SW(t1,4,sp), SW(t2,8,sp), SW(t3,12,sp), SW(t4,16,sp), SW(t7,20,sp),
         LUI(t7, SBASE >> 16),
         LW(t2, O_DRAW, t7), NOP, ADDIU(t2,t2,1), SW(t2, O_DRAW, t7),
         ANDI(t3, t2, THROTTLE),
         BNE(t3, zero, 0, 0),                       # -> DONE, patched below
         NOP,
         LUI(t1,0x1F80), ORI(t1,t1,0x1810)]         # GP0
    throttle_at = 12

    for off, shift, x in BARS:
        b += [LW(t4, off, t7), NOP, SRL(t4, t4, shift),
              SLTIU(t3, t4, 256),
              BNE(t3, zero, 0, 0),                  # -> skip clamp, patched
              NOP,
              ADDIU(t4, zero, 255)]
        clamp_at = len(b) - 3
        b[clamp_at] = BNE(t3, zero, a(clamp_at), a(len(b)))
        b += [ADDIU(t4, t4, 1)]                     # >= 1px so zero is visible
        for y in (0, 256):                          # both buffers
            b += [LUI(t2,0x02FF), ORI(t2,t2,0xFFFF), SW(t2,0,t1),   # white fill
                  LUI(t2, y), ORI(t2, t2, x), SW(t2,0,t1),          # XY
                  SLL(t2, t4, 16), ORI(t2, t2, 16), SW(t2,0,t1)]    # Ysiz|Xsiz

    done = len(b)
    b += [LW(t1,4,sp), LW(t2,8,sp), LW(t3,12,sp), LW(t4,16,sp), LW(t7,20,sp),
          ADDIU(sp,sp,32), JR(ra), NOP]
    b[throttle_at] = BNE(t3, zero, a(throttle_at), a(done))
    return b


def bump(off, displaced, ret, drawaddr=None):
    """Increment a counter, optionally redraw, run the displaced insn, return."""
    b = [ADDIU(sp,sp,-16), SW(t0,0,sp), SW(t1,4,sp), SW(ra,8,sp),
         LUI(t0, SBASE >> 16),
         LW(t1, off, t0), NOP, ADDIU(t1,t1,1), SW(t1, off, t0)]
    if drawaddr is not None:
        b += [JAL(drawaddr), NOP]
    b += [LW(t0,0,sp), LW(t1,4,sp), LW(ra,8,sp), ADDIU(sp,sp,16),
          displaced, J(ret), NOP]
    return b


if __name__ == '__main__':
    addr = CODE
    DRAW = addr
    body = draw(DRAW)
    probes = {DRAW: body}
    addr += len(body) * 4

    patches = {}
    for site, off, label in SITES:
        # the hook writes J(stub) at `site` and moves insn(site) into the delay
        # slot, so BOTH original instructions must be safe to relocate
        assert not is_branch(insn(site)),     f'{label}: insn(site) is a branch'
        assert not is_branch(insn(site + 4)), f'{label}: insn(site+4) is a branch'
        h = bump(off, insn(site + 4), site + 8,
                 drawaddr=DRAW if off == O_VSYNC else None)
        probes[addr] = h
        patches[site] = [J(addr), insn(site)]
        addr += len(h) * 4
    assert addr <= CODE_END, f'stub overflow: {addr:08x} > {CODE_END:08x}'

    # the scratch region must really be empty, or we are clobbering game data
    for va in range(CODE, CODE_END, 4):
        assert insn(va) == 0, f'scratch not zero at {va:08x}'

    def va_to_image(va):
        fo = va - TADDR + EXEHDR
        lba, uoff = divmod(fo, USER)
        return (LBA + lba) * SECTOR + RAWHDR + uoff, uoff

    def records(t):
        out = []
        for va, words in sorted(t.items()):
            data = b''.join(struct.pack('<I', x) for x in words)
            for k, byte in enumerate(data):
                off, uoff = va_to_image(va + k)
                if out and out[-1][0] + len(out[-1][1]) == off and uoff != 0:
                    out[-1] = (out[-1][0], out[-1][1] + bytes([byte]))
                else:
                    out.append((off, bytes([byte])))
        return out

    print(f'draw routine 0x{DRAW:08x} ({len(body)} insns)')
    print(f'stub end     0x{addr:08x}  (limit 0x{CODE_END:08x}, '
          f'{(CODE_END-addr)//4} insns spare)')
    print(f'{len(BARS)*2*3} GP0 writes per redraw, 1 redraw per {THROTTLE+1} VSync calls')
    print('\nhooks:')
    for site, off, label in SITES:
        print(f'  {site:08x}  {label}')
    print('\nbars:')
    names = {O_VSYNC:'VSync calls', O_READ:'CD_read calls',
             O_DSYNC:'CdReadSync entries', O_KICK:'CD DMA kicks',
             O_TMO:'CdReadSync timeouts'}
    for off, shift, x in BARS:
        print(f'  X={x:2d}  {names[off]:<22} >> {shift}  ({1<<shift} per pixel)')

    table = dict(patches); table.update(probes)
    recs = records(table)
    dest = os.path.join(HERE, '..', '..', 'ppf', 'SLUS-00330-psp-probe.ppf')
    size = ppflib.encode(dest, 'SLUS-00330 PSP: CD load-path telemetry probe', recs)
    print(f'\n{len(recs)} PPF records, wrote {dest} ({size} bytes)')
