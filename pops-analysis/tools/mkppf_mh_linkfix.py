#!/usr/bin/env python3
"""Build the Monkey Hero PSP fix for any release, from its disc image.

usage: mkppf_mh_linkfix.py <disc.cue> <out.ppf>

Monkey Hero ships prebuilt GPU streams (animated texture uploads, palette
uploads, VRAM fills) that come pre-cut into DMA linked-list packets.  POPS
mis-reads a 3-word GP0 header (A0 upload, 02 fill) that is split across a
packet boundary: it takes the parameters from the memory after the packet, so
a random-sized upload swallows the rest of the frame as pixels and the
textures turn to noise (root cause found on SLUS-00765, 2026-12-09).

The fix replaces the game's stream linker with mh_linker.S, which also
re-buckets any split header into a 3-word bridge packet.  The GPU word stream
is unchanged.  The code lives in the body of libgpu's FntPrint, which nothing
in the game calls; its entry becomes `jr ra; nop` in case anything ever does.

This script finds the boot executable (SYSTEM.CNF), the linker (a masked
match of the USA code), its OT/pool gp offsets, the linker's two
function-pointer loads, and FntPrint, and proves FntPrint has no reference.
It then assembles the linker for this release, checks every original word
against the disc, writes the PPF, and reads the patch back.
"""
import os, re, struct, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ppf as ppflib
from mkppf_mkt_lwlfix import data_track, SECTOR, RAWHDR, USER
from mkppf_words import find_path

PSPDEV = '/data/sahlberg/PSP/pspdev/bin'

# The original linker of SLUS-00765 (0x8005eac0, 45 words).
LINKER = [
    0x00061882, 0x00031880, 0x00a33821, 0x00a01021, 0x00042880, 0x8f8382ac, 0x00a02021, 0x00651821,
    0x8c680000, 0x3c03ff00, 0x1000000e, 0x01031824, 0x8c460000, 0x3c05ff00, 0x00c53024, 0x3c0500ff,
    0x34a5ffff, 0x01052824, 0x00c52825, 0xac450000, 0x00062e03, 0x20a50001, 0x00404021, 0x00052880,
    0x00451020, 0x1447fff2, 0x00000000, 0x8f8282b0, 0x3c0500ff, 0x20420008, 0xaf8282b0, 0x8f8282b0,
    0x34a7ffff, 0x01072824, 0x3c060100, 0x2442fff8, 0x00a62825, 0xac450000, 0x00472824, 0xac460004,
    0x8f8282ac, 0x00651825, 0x00441021, 0x03e00008, 0xac430000,
]
OT_AT, POOL_AT = 0x14, 0x6c          # the linker's first OT-pointer load and first pool-pointer load
FNT_SIG = [0xafa40000, 0xafa50004, 0xafa60008, 0xafa7000c, 0x27bdfdc8]   # FntPrint: varargs, 0x238 frame


def mask(w):
    op = w >> 26
    if op in (0x23, 0x2b) and (w >> 21) & 31 == 28:
        return w & 0xffff0000                     # gp offsets differ per release
    if op in (1, 4, 5, 6, 7, 2, 3):
        return w & 0xfc000000 if op in (2, 3) else w & 0xffff0000
    return w


def s16(w):
    w &= 0xffff
    return w - 0x10000 if w & 0x8000 else w


def references(W, T, f):
    jal, j = 0x0c000000 | ((f & 0x3ffffff) >> 2), 0x08000000 | ((f & 0x3ffffff) >> 2)
    hi, lo = (f >> 16) + (1 if f & 0x8000 else 0), f & 0xffff
    refs = [T + 4 * i for i, x in enumerate(W) if x in (jal, j, f)]
    refs += [T + 4 * i for i, x in enumerate(W[:-8]) if x >> 26 == 0xf and x & 0xffff == hi
             and any(W[k] >> 26 == 9 and W[k] & 0xffff == lo for k in range(i + 1, i + 8))]
    return refs


def main():
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    cue, dest = sys.argv[1:]
    img = open(data_track(cue), 'rb').read()
    U = lambda lba: img[lba * SECTOR + RAWHDR:lba * SECTOR + RAWHDR + USER]
    lba, size = find_path(img, 'SYSTEM.CNF')
    cnf = U(lba)[:size].decode(errors='replace')
    boot = re.search(r'BOOT\s*=\s*cdrom:\\*([^;\r\n]+)', cnf).group(1).replace('\\', '/')
    lba, size = find_path(img, boot)
    exe = b''.join(U(lba + k) for k in range((size + USER - 1) // USER))[:size]
    assert exe[:8] == b'PS-X EXE', boot
    T = struct.unpack_from('<I', exe, 0x18)[0]
    W = struct.unpack_from('<%dI' % ((len(exe) - 0x800) // 4), exe, 0x800)
    g = lambda a: W[(a - T) // 4]

    pat = [mask(x) for x in LINKER]
    hits = [T + 4 * i for i in range(len(W) - len(pat)) if all(mask(W[i + k]) == pat[k] for k in range(len(pat)))]
    assert len(hits) == 1, 'linker matches: %r' % hits
    link = hits[0]
    ot, pool = s16(g(link + OT_AT)), s16(g(link + POOL_AT))
    loads = references(W, T, link)
    assert len(loads) == 2, 'expected 2 function-pointer loads of the linker, got %r' % loads

    fnt = [T + 4 * i for i in range(len(W) - 5) if list(W[i:i + 5]) == FNT_SIG]
    assert len(fnt) == 1, 'FntPrint matches: %r' % fnt
    fnt = fnt[0]
    end = fnt
    while g(end) != 0x03e00008:
        end += 4
    end += 8
    refs = references(W, T, fnt)
    assert not refs, 'FntPrint is referenced at %r' % refs
    cave = fnt + 8

    with tempfile.TemporaryDirectory() as d:
        env = dict(os.environ, PATH=PSPDEV + ':' + os.environ['PATH'])
        run = lambda *c: subprocess.run(c, check=True, env=env)
        run('psp-as', '-march=r3000', '-mabi=32', '-EL', '--defsym', 'OT_OFF=%d' % ot,
            '--defsym', 'POOL_OFF=%d' % pool, '-o', d + '/l.o', os.path.join(HERE, 'mh_linker.S'))
        run('psp-ld', '-Ttext=0x%08x' % cave, '-e', 'mh_linker', '-o', d + '/l.elf', d + '/l.o')
        run('psp-objcopy', '-O', 'binary', '-j', '.text', d + '/l.elf', d + '/l.bin')
        code = open(d + '/l.bin', 'rb').read()
    assert cave + len(code) <= end, 'cave too small'

    new = {fnt: 0x03e00008, fnt + 4: 0}
    for k in range(len(code) // 4):
        new[cave + 4 * k] = struct.unpack_from('<I', code, 4 * k)[0]
    new[link] = 0x08000000 | ((cave & 0x3ffffff) >> 2)
    new[link + 4] = 0

    def image_off(a):
        fo = a - T + 0x800
        return (lba + fo // USER) * SECTOR + RAWHDR + fo % USER

    recs = []
    for a in sorted(new):
        io = image_off(a)
        assert struct.unpack_from('<I', img, io)[0] == g(a)            # disc == the view planned from
        data = struct.pack('<I', new[a])
        if recs and recs[-1][0] + len(recs[-1][1]) == io:
            recs[-1] = (recs[-1][0], recs[-1][1] + data)
        else:
            recs.append((io, data))
    n = ppflib.encode(dest, 'Monkey Hero PSP: repair GP0 headers split across packets', recs)

    # read back: apply the PPF to a copy and check every word
    chk = bytearray(img)
    for off, data in ppflib.decode(dest)['recs']:
        chk[off:off + len(data)] = data
    for a, v in new.items():
        assert struct.unpack_from('<I', chk, image_off(a))[0] == v, hex(a)
    print('%s: %s, linker %08x (OT %d, pool %d, loaded at %s), FntPrint %08x..%08x unreferenced, '
          '%d-word linker at %08x -> %s (%d bytes, %d words changed)'
          % (os.path.basename(cue), boot, link, ot, pool, ' '.join('%08x' % x for x in loads),
             fnt, end, len(code) // 4, cave, dest, n, len(new)))


if __name__ == '__main__':
    main()
