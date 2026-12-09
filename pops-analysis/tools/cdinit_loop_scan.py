#!/usr/bin/env python3
r"""Scan a PS1 disc for the "CdInit() called inside a loop" signature.

Motivation: Dukes of Hazzard (SLUS-00859) hangs in its boot loader under POPS.
Its loader re-initialises the CD controller on every pass of the overlay loop,
placed immediately after the routine that disturbs the CD -- i.e. it is a
workaround the original developer wrote for a bug they hit on real hardware.
That workaround does not work under POPS.

None of that is specific to the title.  Loaders get reused across a studio's
catalogue, so "an early loop that keeps calling CdInit()" is worth checking
first for any game that hangs on a blank screen right after the PS logo.

Finding CdInit without knowing its address: PSY-Q's CdInit retries its inner
init up to five times, and that retry loop is distinctive --

    addiu $sN, $zero, 4        ; retry counter
    ...
    addiu $sN, $sN, -1
    addiu $v0, $zero, -1
    bne   $sN, $v0, <backward> ; loop while counter != -1

Then: find every `jal` to that function, and report the ones that sit inside a
loop (a backward branch after the call whose target is at or before it).

    python3 cdinit_loop_scan.py <disc.bin|disc.cue|boot.exe> ...
"""
import os, re, struct, sys

def sectors(path):
    """Yield (lba, 2048-byte user data). Handles 2352 raw (mode1/mode2) and 2048."""
    size = os.path.getsize(path)
    for ss, off in ((2352, 24), (2352, 16), (2048, 0)):
        if size % ss: continue
        with open(path, 'rb') as f:
            f.seek(16 * ss + off)
            if f.read(6)[1:6] == b'CD001':
                return ss, off
    return None, None

def read_sector(path, ss, off, lba):
    with open(path, 'rb') as f:
        f.seek(lba * ss + off)
        return f.read(2048)

def iso_files(path, ss, off):
    pvd = read_sector(path, ss, off, 16)
    rlba = struct.unpack('<I', pvd[156 + 2:156 + 6])[0]
    rlen = struct.unpack('<I', pvd[156 + 10:156 + 14])[0]
    data = b''.join(read_sector(path, ss, off, rlba + i)
                    for i in range((rlen + 2047) // 2048))
    out, p = {}, 0
    while p < len(data):
        L = data[p]
        if L == 0:
            p = (p // 2048 + 1) * 2048
            if p >= len(data): break
            continue
        e = data[p:p + L]
        ex = struct.unpack('<I', e[2:6])[0]
        sz = struct.unpack('<I', e[10:14])[0]
        nl = e[32]; nm = e[33:33 + nl].decode('latin1', 'replace')
        out[nm] = (ex, sz)
        p += L
    return out

def boot_exe(path):
    """Return (name, bytes) of the boot executable, or None."""
    ss, off = sectors(path)
    if ss is None: return None
    files = iso_files(path, ss, off)
    cnf = next((v for k, v in files.items() if k.upper().startswith('SYSTEM.CNF')), None)
    if not cnf: return None
    txt = read_sector(path, ss, off, cnf[0]).decode('latin1', 'replace')
    m = re.search(r'BOOT\s*=\s*cdrom:?\\?([A-Z0-9_.]+)', txt, re.I)
    if not m: return None
    want = m.group(1).upper().lstrip('\\')
    ent = next((v for k, v in files.items() if k.upper().split(';')[0] == want.split(';')[0]), None)
    if not ent: return None
    lba, sz = ent
    blob = b''.join(read_sector(path, ss, off, lba + i)
                    for i in range((sz + 2047) // 2048))[:sz]
    return want, blob


def exes_any_depth(path):
    """Fallback when the root-directory reader finds nothing: every PS-X EXE
    anywhere in the ISO9660 tree (e.g. Monkey Hero boots \\MONKEY\\SLUS_007.65),
    or the file itself when it is a bare PS-X EXE.  Returns [(name, bytes)]
    and the boot path from SYSTEM.CNF (or None)."""
    import re as _re
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from lwlpair_scan import iso_files as _walk
    try:
        files = _walk(path)
    except (ValueError, OSError):
        b = open(path, 'rb').read()
        return ([(os.path.basename(path), b)] if b[:8] == b'PS-X EXE' else []), None
    boot = None
    for n, b in files:
        if n.upper().lstrip('/').startswith('SYSTEM.CNF'):
            m = _re.search(r'BOOT\s*=\s*cdrom:?\\?([A-Z0-9_.\\]+)', b.decode('latin1', 'replace'), _re.I)
            if m:
                boot = m.group(1).upper().split(';')[0].replace('\\', '/')
    return [(n.lstrip('/').split(';')[0], b) for n, b in files if b[:8] == b'PS-X EXE'], boot

def load_exe(blob):
    if blob[:8] != b'PS-X EXE': return None
    taddr = struct.unpack('<I', blob[0x18:0x1c])[0]
    text = blob[0x800:]
    words = [struct.unpack('<I', text[i:i + 4])[0] for i in range(0, len(text) - 3, 4)]
    return taddr, words

def find_cdinit(taddr, W):
    """Locate PSY-Q CdInit by its retry loop.

    The loop ends with the counter compared against -1:

        addiu rT, $zero, -1
        bne   rS, rT, <backward>

    The counter is initialised with **ori rS,$zero,N** (opcode 0x0D), not
    addiu -- matching only addiu was why this returned "CdInit not identified"
    on every game tried, including Adidas Power Soccer where CdInit is at
    0x80089190.  And `addiu rS,rS,-1` is NOT adjacent to the compare: in Adidas
    it sits in a branch delay slot 0x3C earlier, so it has to be searched for
    between the init and the compare rather than assumed to be at a fixed
    offset.
    """
    hits = []
    for i in range(1, len(W) - 1):
        w1, w2 = W[i], W[i + 1]
        if (w1 & 0xFFE0FFFF) != 0x2400FFFF:                 # addiu rT,$zero,-1
            continue
        rt = (w1 >> 16) & 31
        if (w2 >> 26) != 0x05:                              # bne rS,rT,<back>
            continue
        if ((w2 >> 16) & 31) != rt:
            continue
        rs = (w2 >> 21) & 31
        if rs == rt or not (w2 & 0x8000):                   # must branch backward
            continue
        head = i + 1 + 1 + (((w2 & 0xFFFF) - 0x10000))      # the loop head
        if head < 0 or head >= i:
            continue
        # the counter must be initialised just before the loop.  CdInit retries
        # 4-5 times; CdControl / CdControlB / CdRead share this exact loop shape
        # but initialise to 3, so bounding the constant to 4..6 separates them.
        init = None
        for k in range(max(0, head - 24), head):
            w = W[k]
            if ((w >> 26) in (0x0D, 0x09) and ((w >> 21) & 31) == 0
                    and ((w >> 16) & 31) == rs and 4 <= (w & 0xFFFF) <= 6):
                init = k
        if init is None:
            continue
        # and it must be decremented somewhere inside the loop
        if not any((W[k] & 0xFC00FFFF) == 0x2400FFFF
                   and ((W[k] >> 21) & 31) == rs and ((W[k] >> 16) & 31) == rs
                   for k in range(head, i + 1)):
            continue
        # walk back to the function prologue
        j = init
        while j > 0 and not ((W[j] >> 26) == 0x09 and ((W[j] >> 21) & 31) == 29
                             and ((W[j] >> 16) & 31) == 29 and (W[j] & 0x8000)):
            j -= 1
        hits.append(taddr + j * 4)
    return sorted(set(hits))

def jal_sites(taddr, W, target):
    enc = 0x0C000000 | ((target & 0x0FFFFFFF) >> 2)
    return [taddr + i * 4 for i, w in enumerate(W) if w == enc]

def func_end(taddr, W, start):
    i = (start - taddr) // 4
    for k in range(i, min(i + 4000, len(W))):
        if W[k] == 0x03E00008: return taddr + (k + 2) * 4
    return taddr + min(i + 4000, len(W)) * 4

def in_loop(taddr, W, site, fstart, fend):
    """True if some branch/jump after `site` (within the function) targets <= site."""
    for va in range(site + 4, fend, 4):
        w = W[(va - taddr) // 4]
        op = w >> 26
        t = None
        if op == 0x02:                                   # j
            t = ((w & 0x03FFFFFF) << 2) | (va & 0xF0000000)
        elif op in (0x04, 0x05, 0x06, 0x07, 0x01):       # beq/bne/blez/bgtz/bcond
            o = w & 0xFFFF
            if o >= 0x8000: o -= 0x10000
            t = va + 4 + o * 4
        if t is not None and fstart <= t <= site:
            return True, va
    return False, None

def find_fstart(taddr, W, va):
    i = (va - taddr) // 4
    while i > 0:
        w = W[i]
        if (w >> 26) == 0x09 and ((w >> 21) & 31) == 29 and ((w >> 16) & 31) == 29 \
           and (w & 0x8000):
            return taddr + i * 4
        i -= 1
    return taddr

def scan(path):
    name = os.path.basename(path)
    orig_path = path
    if path.lower().endswith('.cue'):
        base = os.path.splitext(path)[0]
        for cand in (base + '.bin', base + ' (Track 1).bin'):
            if os.path.exists(cand): path = cand; break
        else:
            print('%-58s  no .bin beside the .cue' % name); return
    try:
        got = boot_exe(path)
    except Exception as e:
        print('%-58s  unreadable (%s)' % (name, e)); return
    if not got or not load_exe(got[1]):
        exes, boot = exes_any_depth(orig_path)
        pick = [e for e in exes if boot and e[0].upper() == boot] or (exes if len(exes) == 1 else [])
        if pick:
            got = pick[0]
    if not got:
        print('%-58s  no boot EXE found' % name); return
    exe, blob = got
    loaded = load_exe(blob)
    if not loaded:
        print('%-58s  %s is not a PS-X EXE' % (name, exe)); return
    taddr, W = loaded
    cds = find_cdinit(taddr, W)
    if not cds:
        print('%-58s  %-14s CdInit not identified' % (name, exe)); return
    flagged = []
    for cd in cds:
        for site in jal_sites(taddr, W, cd):
            fs = find_fstart(taddr, W, site)
            fe = func_end(taddr, W, fs)
            looped, back = in_loop(taddr, W, site, fs, fe)
            if looped: flagged.append((cd, site, fs, back))
    tag = '*** LOOPED CdInit ***' if flagged else 'clean'
    print('%-58s  %-14s CdInit@%s  %s' % (
        name, exe, ','.join('%08x' % c for c in cds), tag))
    for cd, site, fs, back in flagged:
        print('        jal %08x at %08x, inside function %08x '
              '(loops back at %08x)' % (cd, site, fs, back))

if __name__ == '__main__':
    for p in sys.argv[1:]:
        scan(p)
