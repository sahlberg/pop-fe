#!/usr/bin/env python3
r"""Port the Formula One 99 (SLUS-00870) POPS fix across the Formula One family.

WHAT THE F1 99 PPF DOES  (decoded from ppf/SLUS-00870.ppf, 147 records)

  Boot EXE, 4 branches nop'd -- the overlay-load retry logic:
      the failure branch in the "Loading EXE number %d" function
      two 10-attempt retry loops in the "Retry."/"fail... CD init retry" function
      a wait loop
  Every overlay, 1 site each -- the overlay-exit vector.  Each overlay ends by
  jumping through a function pointer held in BSS.  The original reads the copy
  in the OVERLAY's own memory; the fix reads sp_value + 0x18, which is the
  t_addr field of the PS-EXE header buffer the resident loader keeps at
  sp_value (the boot EXE carries the literal `PS-X EXE` there, and
  t_addr == sp_value + 0x800).  sp_value is not invented by the patch: it is
  what the original code itself installs in $sp on the two instructions before
  the `jalr`.  If the overlay's own copy is not correctly initialised under
  POPS, `jalr` jumps through zero -> black screen, and the loader then retries
  for ever.

  Two encodings of the vector load appear:
      absolute   lui rX,HI ; lw rX,LO(rX) ; lui $sp,A ; ori $sp,$sp,B ; jalr rX
      $gp-rel    lw  rX,off($gp)          ; lui $sp,A ; ori $sp,$sp,B ; jalr rX
  The patch replaces everything up to and including the `ori $sp`, leaving the
  `jalr`.

ENCODING NOTE.  F1 99 emits `lui $sp,A ; lw rX,(B+0x18)($sp)`, which leaves $sp
at A<<16 rather than the original (A<<16)|B.  That only works while B+0x18 is a
positive 16-bit displacement.  F1 99 has B = 0x2F00; F1 2000 has B = 0xBF00,
which sign-extends NEGATIVE and would read the wrong address.  So for F1 2000
this emits `lui $sp,A ; ori $sp,$sp,B ; lw rX,0x18($sp)`, which reaches the same
address AND restores $sp exactly as the original did.

    python3 f1port.py --verify         # regenerate F1 99 and diff vs the shipped PPF
    python3 f1port.py 01-enfi 01-ru    # emit ppf/<gameid>-psp.ppf for those keys
    python3 f1port.py                  # default: the four F1 2000 releases
    python3 f1verify.py <same keys>    # ALWAYS audit the result by disassembly
"""
import os, re, sys, struct, bisect
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import cdlib, ppf as ppflib

SECTOR, RAWHDR, USER, EXEHDR = 2352, 24, 2048, 0x800
NOP = 0
LUI  = lambda rt, i: (0x0F << 26) | (rt << 16) | (i & 0xFFFF)
ORI  = lambda rt, rs, i: (0x0D << 26) | (rs << 21) | (rt << 16) | (i & 0xFFFF)
LW   = lambda rt, off, rs: (0x23 << 26) | (rs << 21) | (rt << 16) | (off & 0xFFFF)
SP = 29

D = '/data/sahlberg/pop-fe/'
GAMES = {
 # key          disc image                                                        gameid
 'f199':   (D+"Formula One 99 [SLUS00870]/Formula One 99 (USA, Canada) (En,Fr,Es).bin", 'SLUS-00870'),
 'usa':    (D+"Formula One 2000 [SLUS01134]/Formula One 2000 (USA).bin",                'SLUS-01134'),
 'eu-enfi':(D+"Formula One 2000 (Europe) (En,Fi) [SCES02777]/Formula One 2000 (Europe) (En,Fi).bin",  'SCES-02777'),
 'eu-frde':(D+"Formula One 2000 (Europe) (Fr,De) [SCES02778]/Formula One 2000 (Europe) (Fr,De).bin",  'SCES-02778'),
 'eu-esit':(D+"Formula One 2000 (Europe) (Es,It) [SCES02779]/Formula One 2000 (Europe) (Es,It).bin",  'SCES-02779'),
 # --- Formula One 99, the other releases.  The USA disc already ships the
 # --- hand-made SLUS-00870.ppf and is left alone.
 '99-esfi':(D+"Formula One 99 (Europe) (En,Es,Fi) [SCES02222]/Formula One 99 (Europe) (En,Es,Fi).bin", 'SCES-02222'),
 '99-frde':(D+"Formula One 99 (Europe) (En,Fr,De,It) [SCES01979]/Formula One 99 (Europe) (En,Fr,De,It).bin", 'SCES-01979'),
 '99-beta':(D+"Formula One 99 (Europe) (En,Fr,De,It) (Beta) (1999-09-09) [SCES01979]/Formula One 99 (Europe) (En,Fr,De,It) (Beta) (1999-09-09).bin", 'SCES-01979-beta'),
 '99-jp':  (D+"Formula One 99 (Japan) [SCPS10101]/Formula One 99 (Japan) (Track 1).bin",               'SCPS-10101'),
 # --- Formula One 2001.  Same loader, same overlay-exit vector; the PS-EXE
 # --- header buffer sits at 0x80027f00 instead of 0x8002bf00.
 '01-enfi':(D+"Formula One 2001 (Europe) (En,Fi) [SCES03404]/Formula One 2001 (Europe) (En,Fi).bin", 'SCES-03404'),
 '01-beta':(D+"Formula One 2001 (Europe) (En,Fi) (Beta) (2001-03-21) [SCES03404]/Formula One 2001 (Europe) (En,Fi) (Beta) (2001-03-21).bin", 'SCES-03404-beta'),
 '01-frde':(D+"Formula One 2001 (Europe) (Fr,De) [SCES03423]/Formula One 2001 (Europe) (Fr,De).bin", 'SCES-03423'),
 '01-esit':(D+"Formula One 2001 (Europe) (Es,It) [SCES03424]/Formula One 2001 (Europe) (Es,It).bin", 'SCES-03424'),
 '01-ru':  (D+"Formula One 2001 (Russia) [SCES03524]/Formula One 2001 (Russia).bin",                 'SCES-03524'),
 # --- Formula One Arcade.  Same loader again; header buffer at 0x8001f000.
 # --- NOTE: ppf/SCES-03886.ppf is an OLDER, unrelated and unregistered attempt
 # --- at this disc (cache-flush stub + load SELECT.EXE instead of SOUND.EXE).
 # --- This emits SCES-03886-psp.ppf and does not touch it.
 'arcade': (D+"Formula One Arcade (Europe) (En,Fr,De,Es,It) [SCES03886]/Formula One Arcade (Europe) (En,Fr,De,Es,It).bin", 'SCES-03886'),
}


def words(blob):
    ta = struct.unpack_from('<I', blob, 0x18)[0]
    n = (len(blob) - EXEHDR) // 4
    return ta, struct.unpack(f'<{n}I', blob[EXEHDR:EXEHDR + n * 4])


def fn_index(ta, W):
    jt = {}
    for i, w in enumerate(W):
        if (w >> 26) == 3:
            t = ((ta + i * 4) & 0xF0000000) | ((w & 0x03FFFFFF) << 2)
            jt.setdefault(t, []).append(ta + i * 4)
    starts = sorted(t for t in jt if ta <= t < ta + len(W) * 4)
    def fof(a):
        k = bisect.bisect_right(starts, a) - 1
        return starts[k] if k >= 0 else None
    return jt, fof


def str_fn(blob, ta, W, fof, pat):
    """the function that references the first match of `pat`"""
    m = re.search(pat, blob)
    if not m:
        return None
    sva = ta + m.start() - EXEHDR
    hi, lo = (sva >> 16) & 0xFFFF, sva & 0xFFFF
    hise = (hi + 1) & 0xFFFF if lo & 0x8000 else hi
    for i in range(len(W) - 1):
        if (W[i] >> 26) != 0x0F or (W[i] & 0xFFFF) != hise:
            continue
        rt = (W[i] >> 16) & 0x1F
        for j in range(i + 1, min(i + 5, len(W))):
            x = W[j]
            if ((x >> 21) & 0x1F) != rt:
                continue
            if (x >> 26) == 0x09 and (x & 0xFFFF) == lo:
                return fof(ta + j * 4)
            break
    return None


def boot_patches(blob):
    """the four branches to nop"""
    ta, W = words(blob)
    jt, fof = fn_index(ta, W)
    va = lambda i: ta + i * 4
    f_load = str_fn(blob, ta, W, fof, rb'Loading EXE number')
    f_retry = str_fn(blob, ta, W, fof, rb'Retry\.')
    out = []
    for i in range(len(W) - 2):
        w, x, y = W[i], W[i + 1], W[i + 2]
        a = va(i + 1)
        # addiu $v1,$zero,1 ; bne $v0,$v1,<fwd>     (the failure branch)
        if (w == 0x24030001 and (x >> 26) == 0x05
                and ((x >> 21) & 0x1F) == 2 and ((x >> 16) & 0x1F) == 3
                and fof(a) == f_load):
            out.append(('fail', a))
        # slti $sN,$sN,0xa ; bnez $sN,<back>        (the 10-attempt retries)
        if ((w >> 26) == 0x0A and (w & 0xFFFF) == 0x0A):
            rt = (w >> 16) & 0x1F
            if ((x >> 26) == 0x05 and ((x >> 21) & 0x1F) == rt
                    and ((x >> 16) & 0x1F) == 0 and (x & 0x8000)
                    and fof(a) == f_retry):
                out.append(('retry', a))
        # beqz $v0,<back> ; addiu $v0,$zero,-1 ; j  (the wait loop)
        if ((w >> 26) == 0x04 and ((w >> 21) & 0x1F) == 2
                and ((w >> 16) & 0x1F) == 0 and (w & 0x8000)
                and x == 0x2402FFFF and (y >> 26) == 0x02):
            out.append(('wait', va(i)))
    return ta, out


def overlay_patch(blob, f99_style):
    """(vaddr, [replacement words]) for the overlay-exit vector, or None"""
    ta, W = words(blob)
    for i in range(len(W) - 4):
        w0, w1, w2, w3, w4 = W[i:i + 5]
        # form A: lui rX,HI ; lw rX,LO(rX) ; lui $sp,A ; ori $sp,$sp,B ; jalr rX
        if ((w0 >> 26) == 0x0F and (w1 >> 26) == 0x23
                and ((w1 >> 21) & 0x1F) == ((w0 >> 16) & 0x1F)
                and ((w1 >> 16) & 0x1F) == ((w0 >> 16) & 0x1F)
                and (w2 >> 26) == 0x0F and ((w2 >> 16) & 0x1F) == SP
                and (w3 >> 26) == 0x0D and ((w3 >> 21) & 0x1F) == SP
                and ((w3 >> 16) & 0x1F) == SP
                and (w4 & 0xFC00003F) == 0x09
                and ((w4 >> 21) & 0x1F) == ((w0 >> 16) & 0x1F)):
            rx, A, B, nwords = (w0 >> 16) & 0x1F, w2 & 0xFFFF, w3 & 0xFFFF, 4
        # form B: lw rX,off($gp) ; lui $sp,A ; ori $sp,$sp,B ; jalr rX
        elif ((w0 >> 26) == 0x23 and ((w0 >> 21) & 0x1F) == 28
                and (w1 >> 26) == 0x0F and ((w1 >> 16) & 0x1F) == SP
                and (w2 >> 26) == 0x0D and ((w2 >> 21) & 0x1F) == SP
                and ((w2 >> 16) & 0x1F) == SP
                and (w3 & 0xFC00003F) == 0x09
                and ((w3 >> 21) & 0x1F) == ((w0 >> 16) & 0x1F)):
            rx, A, B, nwords = (w0 >> 16) & 0x1F, w1 & 0xFFFF, w2 & 0xFFFF, 3
        else:
            continue
        if f99_style and (B + 0x18) < 0x8000:
            rep = [LUI(SP, A), LW(rx, B + 0x18, SP)] + [NOP] * (nwords - 2)
        else:
            rep = [LUI(SP, A), ORI(SP, SP, B), LW(rx, 0x18, SP)] + [NOP] * (nwords - 3)
        return ta + i * 4, rep
    return None


def boot_name(img, rl, rlen):
    """the boot executable, from SYSTEM.CNF"""
    files = {p.upper().split(';')[0]: (l, s) for p, l, s, d in cdlib.walk(img, rl, rlen) if not d}
    cnf = img.read(*files['/SYSTEM.CNF']).decode('latin-1')
    return '/' + re.search(r'cdrom:\\?([A-Z0-9_.]+)', cnf, re.I).group(1).split(';')[0].upper()


def build(key, f99_style, dest, desc):
    disc, _gid = GAMES[key]
    img, rl, rlen = cdlib.open_iso(disc)
    boot = boot_name(img, rl, rlen)
    files = [(p, l, s) for p, l, s, d in cdlib.walk(img, rl, rlen) if not d]
    recs = []
    def emit(lba, ta, va, ws):
        data = b''.join(struct.pack('<I', w) for w in ws)
        for k, b in enumerate(data):
            fo = va - ta + EXEHDR + k
            sec, uoff = divmod(fo, USER)
            o = (lba + sec) * SECTOR + RAWHDR + uoff
            if recs and recs[-1][0] + len(recs[-1][1]) == o and uoff != 0:
                recs[-1] = (recs[-1][0], recs[-1][1] + bytes([b]))
            else:
                recs.append((o, bytes([b])))
    nb = nov = 0
    for p, lba, s in files:
        if s < 0x800 or img.read(lba, 16)[:8] != b'PS-X EXE':
            continue
        blob = img.read(lba, s)
        if p.upper().split(';')[0] == boot:
            ta, sites = boot_patches(blob)
            for kind, a in sites:
                emit(lba, ta, a, [NOP]); nb += 1
                print(f'   boot   {kind:6s} nop at 0x{a:08x}')
        else:
            r = overlay_patch(blob, f99_style)
            if r:
                ta, W = words(blob)
                emit(lba, ta, r[0], r[1]); nov += 1
    print(f'   {nb} boot nops, {nov} overlays')
    size = ppflib.encode(dest, desc, sorted(recs))
    return dest, size


if __name__ == '__main__':
    if '--verify' in sys.argv:
        d, _ = build('f199', True, '/tmp/f199-regen.ppf', 'regen')
        a = ppflib.decode(d)['recs']; b = ppflib.decode('/data/sahlberg/pop-fe/ppf/SLUS-00870.ppf')['recs']
        na = {}; nb2 = {}
        for o, x in a:
            for k, c in enumerate(x): na[o + k] = c
        for o, x in b:
            for k, c in enumerate(x): nb2[o + k] = c
        print(f'\nregenerated {len(na)} bytes, shipped {len(nb2)} bytes')
        print('IDENTICAL' if na == nb2 else
              f'DIFFER: only-mine {len(set(na)-set(nb2))}, only-shipped {len(set(nb2)-set(na))}, '
              f'value-mismatch {sum(1 for k in set(na)&set(nb2) if na[k]!=nb2[k])}')
    else:
        import hashlib
        keys = [a for a in sys.argv[1:] if a in GAMES] or ['usa', 'eu-enfi', 'eu-frde', 'eu-esit']
        for k in keys:
            disc, gid = GAMES[k]
            print(f'=== {k}  {gid} ===')
            d, sz = build(k, False, os.path.join(HERE, '..', '..', 'ppf', f'{gid}-psp.ppf'),
                          f'{gid} PSP: overlay-exit vector + loader retry '
                          f'(from SLUS-00870)')
            h = hashlib.md5()
            with open(disc, 'rb') as fh:
                while True:
                    b = fh.read(1 << 22)
                    if not b: break
                    h.update(b)
            print(f'   track-1 md5 {h.hexdigest()}')
            print(f'   -> {d} ({sz} bytes)\n')
