#!/usr/bin/env python3
r"""Scan a directory tree for PS1 disc images that have an issue we know how to fix.

    python3 scan_known_issues.py DIR [DIR|IMAGE ...]

      -v, --verbose   also list the discs where nothing was found, and print gamedb's
                  full description of each issue
      --known-only    only look discs up in gamedb, do not scan their code
      --no-leads      hide the heuristic LEAD lines
      --configs       also list discs that merely have a POPS/PS3 config in gamedb
      -j N            images scanned in parallel (default 2)
      --tmp DIR       where .zip images are unpacked (default
                  /var/tmp; needs up to ~1.5 GB per job)

Reads .cue/.bin, .ccd/.img, .iso, .mdf and .zip.  The images are only ever read.
.chd is skipped on purpose: unpacking takes far longer than the scan.  Two independent checks are made on every disc:

KNOWN   The disc is in gamedb's ppf_fixes, or in CONFIG_ISSUES below, by track-1
        md5 or by the serial it boots.  The PPF is compared with the image, so a
        disc that already has the fix is reported as "fixed", not as an issue.

CODE    The disc contains the same instruction sequence as a bug we root-caused,
        whatever the game is.  Every signature includes words that the fix
        changes, so a patched disc does not match.  This finds other releases,
        and other games on the same engine.

LEAD    A heuristic from one of the other scanners in this directory.  It says
        where to look first if the game misbehaves, NOT that it has a bug.

NOT COVERED: a clean result is not a guarantee.
  * Compressed or encrypted executables are not seen by the CODE check.
  * Issues in NOT_SCANNABLE below live in stock Sony library code that nearly every
    game contains, or depend on run-time values.  Those are found as KNOWN only.

Exit status: 0 nothing found, 1 issues found, 2 some images could not be read
(and no issues were found).
"""
import argparse, bisect, contextlib, hashlib, importlib.util, io, multiprocessing, os, re, shutil, struct
import sys, tempfile, zipfile
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path[:0] = [ROOT, HERE]
import cdreadscan, initgeom_scan                                        # noqa: E402
from cue import parse_cue, parse_ccd, ccd2cue                           # noqa: E402
from gamedb import games, ppf_fixes                                     # noqa: E402
from db import disc_by_md5                                              # noqa: E402

# pop-fe has a ppf.py of its own in ROOT; this needs the one next to this script
_spec = importlib.util.spec_from_file_location('tools_ppf', os.path.join(HERE, 'ppf.py'))
ppflib = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ppflib)

SYNC = b'\x00' + b'\xff' * 10 + b'\x00'
CHUNK = 8192                    # sectors per read, 16 MB of user data

# Fixed with an emulator config, no PPF: serial -> [(target, what goes wrong)]
_CD = 'hangs when a match or practice starts: a CD sector arrives one early'
_DRAW = 'stutters: it draws taller than the display, so POPS drops its texture cache on every draw'
_NFS = "runs at about half speed: the music streamer's CD re-seek storm"
_50HZ = 'flickers or stutters: 50 Hz title on a 60 Hz output'
CONFIG_ISSUES = {
    'SLES00759': [('psp', _CD)], 'SLES01576': [('psp', _CD)],
    'SLUS00198': [('psp', _DRAW)], 'SLPS00298': [('psp', _DRAW)],
    'SLUS00300': [('psp', _DRAW)], 'SLPS01025': [('psp', _DRAW)],
    'SLUS00620': [('ps3', _NFS)], 'SLES01154': [('ps3', _NFS)],
    'SLPS01593': [('ps3', _NFS)], 'SLPM80298': [('ps3', _NFS)],
    'SLES02055': [('ps3', _50HZ)], 'SLED02054': [('ps3', _50HZ)],
}

NOT_SCANNABLE = [
    'Phantom Menace (large CD DMA)', "FOX Sports Golf '99 (small LoadImage by CPU)",
    'Heart of Darkness (1024-wide StoreImage)', 'Crash Bash EU (VSync timeout)',
    "VR Golf '97, Dare Devil Derby 3D (draw area)", 'Brian Lara Cricket (CD timing)',
]


# ---------------------------------------------------------------- signatures

def reloc_mask(w):
    """Bits of an instruction that stay the same when the code is relinked."""
    op = w >> 26
    if op in (2, 3):
        return 0xfc000000                                   # j, jal target
    if op == 0x0f:
        return 0xffff0000                                   # lui
    if op >= 0x20 and (w >> 21) & 31 == 28:
        return 0xffff0000                                   # off($gp)
    return 0xffffffff


def sig(words, loose=()):
    """[(value, mask)]; `loose` = indexes whose 16-bit immediate is an address half."""
    out = []
    for i, w in enumerate(words):
        m = 0xffff0000 if i in loose else reloc_mask(w)
        out.append((w & m, m))
    return out


H = lambda v: (v, 0xffff0000)
X = lambda v: (v, 0xffffffff)

SIGS = {
    # Koudelka: wait for the SPU-busy bit in a halfword the main thread also writes
    'spuwait': [X(0x30840010), X(0x10800007), H(0x3c020000), H(0x3c030000), H(0x94620000), X(0),
                X(0x30420002), X(0x1440fffc), H(0x3c020000), H(0x8c420000), X(0), X(0x14400003)],
    # Monkey Hero: linker for prebuilt GPU streams (mkppf_mh_linkfix.LINKER)
    'gpulink': sig([
        0x00061882, 0x00031880, 0x00a33821, 0x00a01021, 0x00042880, 0x8f8382ac, 0x00a02021, 0x00651821,
        0x8c680000, 0x3c03ff00, 0x1000000e, 0x01031824, 0x8c460000, 0x3c05ff00, 0x00c53024, 0x3c0500ff,
        0x34a5ffff, 0x01052824, 0x00c52825, 0xac450000, 0x00062e03, 0x20a50001, 0x00404021, 0x00052880]),
    # Brunswick 2: text renderer prologue reading its stack arguments through $sp
    'staleargs': sig([
        0x27bdffc8, 0xafb40020, 0x8fb4004c, 0xafb7002c, 0x97b70048, 0xafb60028, 0x0080b021, 0xafb20018,
        0x00e09021, 0xafbf0034, 0xafbe0030, 0xafb50024, 0xafb3001c, 0xafb10014]),
    # Dukes of Hazzard: spinner_setup installing its per-frame callback
    'spinner': sig([
        0x2462005c, 0x00402021, 0x0c004e21, 0, 0x3c048001, 0x248407c8, 0x0c0049c9, 0, 0x03c0e821],
        loose=(5,)),
    # Eggs of Steel: MDEC output slices of half a column
    'mdechalf': sig([
        0x8f82016c, 0x8f830194, 0x00021040, 0xaf82016c, 0x000317c2, 0x00621821, 0x3c028008, 0x90423669,
        0x00031843, 0xaf830194, 0x10400004, 0x00031040], loose=(7,)),
    # Eggs of Steel: Getstat settle loop inside the locked CD callback
    'getstat': sig([
        0x00431023, 0x2c420003, 0x1040000a, 0x24100009, 0x24040001, 0x3c068006, 0x24c6a984, 0x0c01224e,
        0x00002821], loose=(6,)),
    # EA streamed audio (NFS3, World Cup 98): ring-buffer retire ISR ...
    'earing': [H(0x3c060000), H(0x24c60000), X(0x8cc40000), H(0x3c030000), H(0x94630000), X(0x00441023),
               X(0x2442000f), X(0x00022a82)],
    # ... which is only a problem next to an unpatched key-on in SpuSetKey
    'kon_w': [X(0xa4660188), X(0xa467018a), (0x08000000, 0xfc000000), X(0)],
    'kon_j': [X(0xa4650188), (0x08000000, 0xfc000000), X(0xa466018a)],
    # World Cup 98 menus: scheduler that skips its run when the clock has not moved
    'wc98menu': [H(0x3c030000), H(0x8c630000), H(0x3c020000), H(0x8c420000), X(0x27bdffd0), X(0xafb40020),
                 X(0x0080a021), X(0xafb3001c), X(0x00009821), X(0xafbf002c), X(0xafb60028), X(0xafb50024),
                 X(0xafb20018), X(0xafb10014), H(0x10620000), X(0xafb00010)],
    # Cross Tantei: channel state stored after SpuStTransfer(PREPARE), one and two channels
    'prepare1': sig([
        0x8d02fb50, 0, 0x00571021, 0x24090006, 0xa0490008, 0x8d02fb50, 0x8fa80010, 0x24040004, 0x01162804,
        0x00571021, 0x0c00df45, 0xac500014, 0x145600c6, 0x24020200, 0x86630008, 0xae620014, 0x24020005,
        0xa2620005], loose=(0, 5, 12)),
    'prepare2': sig([
        0x00c52825, 0x00691821, 0x0c00df45, 0xac620014, 0x14560080, 0x24020200, 0x3c098006, 0xae620014,
        0x8fa80014, 0x2529fae0, 0x01091821, 0xac620014, 0x24020005, 0xa2620005, 0xa0620005],
        loose=(4, 9)),
    # Bust-A-Move 4: CdReadyCallback that sends a blocking GetlocP on every report
    'cdreport': sig([
        0x00808021, 0x24010001, 0x16010053, 0, 0x878295bc, 0x24010001, 0x14410064, 0, 0x878295be, 0,
        0x10400060, 0, 0x24040011, 0x00002821, 0x27869520, 0x0c005c5f, 0, 0x1040fffa, 0, 0x93829520, 0,
        0xa382952b, 0x93829525], loose=(14,)),
    # Poy Poy 2: lid check through $gp, which is 0 in the game's threads
    'lidcheck': sig([
        0x24020002, 0x10620005, 0, 0x0c0110ee, 0x24040001, 0x0c010d4f, 0x2404000a, 0x938212d0, 0x8fbf0018,
        0x8fb10014, 0x8fb00010, 0x30420010, 0x2c420001, 0x03e00008]),
    # Destruction Derby 2: per-object draw setup of its renderer ...
    'dd2draw': sig([
        0x00051040, 0x00451021, 0x00021080, 0x2442fff4, 0x00822021, 0x94650008, 0x3c038008, 0x8c639924,
        0x3c028008, 0x8c429b60, 0x00052880, 0x00031880, 0x8c480070, 0x8c820004, 0x8c840008],
        loose=(7, 9)),
    # ... with the stock GTE Z scale factors, ZSF3=341 and ZSF4=256
    'zsf': [X(0x24080155), X(0x48c8e800), X(0), X(0x24080100), X(0x48c8f000)],
}

# finding -> (target, text).  Order is print order.
CODE = {
    'lwlpair': ('psp', 'load through a pointer just built by lwl/lwr; POPS returns garbage '
                       '(Mortal Kombat Trilogy; fix: mkppf_mkt_lwlfix.py)'),
    'f1exit': ('psp', 'overlay exits through a function pointer in BSS; POPS jumps through zero '
                      '(Formula One; fix: f1port.py)'),
    'spuwait': ('psp,ps3', 'sound driver waits on a busy bit that a lost update can leave set; hangs '
                           '(Koudelka)'),
    'gpulink': ('psp', 'prebuilt GPU streams with GP0 headers split across DMA packets; garbled '
                       'textures (Monkey Hero; fix: mkppf_mh_linkfix.py)'),
    'staleargs': ('psp', 'text renderer reads stale stack arguments; hangs '
                         '(Brunswick Circuit Pro Bowling 2; fix: mkppf_brunfix.py)'),
    'spinner': ('psp', 'loading-spinner callback runs during CD reads; hangs at boot '
                       '(Dukes of Hazzard; fix: mkppf_hazfix.py)'),
    'mdechalf': ('psp', 'movie decoder asks for part of a macroblock; the DMA never completes '
                        '(Eggs of Steel)'),
    'getstat': ('psp', 'CD callback sends Getstat from inside itself; loading stops (Eggs of Steel)'),
    'earing': ('psp', 'streamed audio never sets the SPU loop address; silent after about a second '
                      '(Need for Speed III, World Cup 98; fix: mkppf_wc98_ringfix.py)'),
    'wc98menu': ('psp', 'menu scheduler skips a tick when the clock is off; hangs before a match '
                        '(World Cup 98; fix: mkppf_wc98_ringfix.py)'),
    'prepare1': ('psp', 'voice state stored after SpuStTransfer(PREPARE); voices replay, then a lock '
                        '(Cross Tantei; fix: mkppf_crosstantei_voicefix.py)'),
    'dd2draw': ('psp', 'ordering-table index with no bounds check; hangs in a race '
                       '(Destruction Derby 2; fix: dd2port.py)'),
    'lidcheck': ('ps3', 'CD lid check reads BIOS code instead of a variable; hangs at boot (Poy Poy 2)'),
    'cdreport': ('ps3', 'CD callback sends a blocking GetlocP on every report; CD music stops after the '
                        'first screen (Bust-A-Move 4)'),
}
CODE['prepare2'] = CODE['prepare1']

LEADS = {
    'cdread': ('psp', 'two CdReads from one position command; the second can read the wrong place '
                      '(Adidas Power Soccer; see cdreadscan.py)'),
    'initgeom': ('psp', 'InitGeom/FlushCache in a looped movie path; slow movies '
                        '(The X-Files; see initgeom_scan.py)'),
    'dsread': ('ps3', 'waits with while (DsReadSync() != 0), which never ends after a lost read '
                      "(Goofy's Fun House; try ps3config 0x06=1)"),
    'dsflag': ('psp', 'libds without the lost-Getstat fix; if it hangs on loading or a black screen, '
                      'try the one-word fix (Asciiware Training CD; see LIBDSFLAG)'),
}

# libds DsReadSync, to recognise the Goofy's Fun House wait loops
DSREADSYNC = sig([
    0x27bdffe0, 0xafb10014, 0x00808821, 0x2404ffff, 0xafbf0018, 0x0c01c146, 0xafb00010, 0x3c04800a,
    0x2484960c, 0x8c830000, 0, 0x246304b0, 0x0062182a, 0x10600005, 0x2410ffff], loose=(8,))

# libds VSync handler.  Under POPS the completion of its own Getstat poll can get lost;
# the command-in-flight flag then stays set and libds never sends another command.
# Fix: the nop (word 7, reached only when libds is idle) -> ac80000c, sw zero,0xc(a0).
# Only a lead: the code is stock Sony, so a match alone does not mean the game fails.
# It matches the libds build in Asciiware (libcd 1.86, 1997) only.  Other builds (Phantom
# Menace, Brunswick 2, Goofy's Fun House) have a reworked state machine; whether those
# can lose the flag the same way is not known, and a disc with one is not reported.
LIBDSFLAG = sig([
    0x3c048005, 0x24842640, 0x8c830000, 0x24020001, 0x14620005, 0x24020003, 0x9082001b, 0, 0x10400003,
    0x24020003, 0x1462000b, 0, 0x3c028005, 0x8c42264c, 0, 0x14400006, 0x24020021, 0x3c018005, 0xac22263c,
    0x24040001, 0x0c00808b, 0x00002821], loose=(1, 13, 18))


def find_sig(W, pat):
    """Word indexes in the numpy array W where the masked pattern matches."""
    full = [k for k, (v, m) in enumerate(pat) if m == 0xffffffff and v]
    # anchor on the word least likely to be common: not a small stack save/restore
    a = max(full, key=lambda k: (pat[k][0] >> 21 & 31 != 29, pat[k][0] & 0xffff))
    idx = np.flatnonzero(W == np.uint32(pat[a][0])) - a
    idx = idx[(idx >= 0) & (idx + len(pat) <= len(W))]
    for k, (v, m) in enumerate(pat):
        if not len(idx):
            break
        idx = idx[(W[idx + k] & np.uint32(m)) == v]
    return idx


def find_lwlpair(W):
    """lwl r / lwr r (either order), nop, LOAD r,off(r)."""
    i = np.flatnonzero(W[2:-1] == 0)                         # the nop
    op = W[i] >> 26
    i = i[(op == 0x22) | (op == 0x26)]
    a, b, d = W[i], W[i + 1], W[i + 3]
    r = a >> 16 & 31
    ok = (a >> 26) + (b >> 26) == 0x48
    ok &= (b >> 26 == 0x22) | (b >> 26 == 0x26)
    ok &= (b >> 16 & 31 == r) & (r != 0) & (a >> 21 & 31 == b >> 21 & 31)
    ok &= np.isin(d >> 26, (0x20, 0x21, 0x23, 0x24, 0x25))
    ok &= (d >> 21 & 31 == r) & (d >> 16 & 31 == r)
    return i[ok]


def find_f1exit(W):
    """lw rX,.. ; lui $sp,A ; ori $sp,$sp,B ; jalr rX, rX loaded from BSS (f1port.py)."""
    j = np.flatnonzero(W >> 16 == 0x37bd)                    # ori $sp,$sp,B
    j = j[(j >= 3) & (j + 1 < len(W))]
    j = j[(W[j - 1] >> 16 == 0x3c1d) & (W[j + 1] & 0xfc00003f == 9)]
    lw, lui = W[j - 2], W[j - 3]
    rx, base = lw >> 16 & 31, lw >> 21 & 31
    ok = (lw >> 26 == 0x23) & (W[j + 1] >> 21 & 31 == rx)
    ok &= (base == 28) | ((base == rx) & (lui >> 26 == 0x0f) & (lui >> 16 & 31 == rx))
    return j[ok] - 2


# ------------------------------------------------------------- image access

class NotADisc(Exception):
    pass


class Image:
    """Track 1 of a disc image: raw sectors `start`..`stop` of `path`."""
    def __init__(self, path, start=0, stop=None):
        self.path, self.start = path, start
        size = os.path.getsize(path)
        if size < 20 * 2048:
            raise NotADisc('too small')
        self.mm = np.memmap(path, dtype=np.uint8, mode='r')
        head = self.mm[start * 2352:][:2448 * 2].tobytes()
        if head[:12] == SYNC:
            self.stride = next((s for s in (2352, 2448) if head[s:s + 12] == SYNC), None)
            if not self.stride:
                raise NotADisc('unknown sector size')
        elif self.mm[0x8001:0x8006].tobytes() == b'CD001':
            self.stride = 2048
        else:
            raise NotADisc('no CD sync pattern or ISO9660 volume')
        n = size // self.stride - start
        self.n = n if stop is None else min(n, stop - start + 1)
        if self.data(16, 1)[1:6] != b'CD001':
            raise NotADisc('no ISO9660 volume')
        self.files = sorted(self._walk())
        self.lbas = [f[0] for f in self.files]

    def raw(self, lba, n):
        s = (self.start + lba) * self.stride
        return self.mm[s:s + max(0, min(n, self.n - lba)) * self.stride].reshape(-1, self.stride)

    def user(self, lba, n):
        """2048 user bytes per sector as an (n, 2048) array; XA form 2 sectors read as zeros"""
        r = self.raw(lba, n)
        if self.stride == 2048:
            return np.ascontiguousarray(r)
        mode1 = r[:, 15] == 1
        out = r[:, 24:2072].copy()
        if mode1.any():
            out[mode1] = r[mode1, 16:2064]
        out[~mode1 & (r[:, 18] & 0x20 != 0)] = 0
        return out

    def data(self, lba, nbytes):
        n = (nbytes + 2047) // 2048 if nbytes > 1 else 1
        return self.user(lba, n).tobytes()[:max(nbytes, 2048) if nbytes == 1 else nbytes]

    def _walk(self):
        pvd = self.data(16, 2048)
        todo, seen = [(*struct.unpack_from('<I4xI', pvd, 158), '')], set()
        while todo:
            lba, size, prefix = todo.pop()
            if lba in seen or lba >= self.n or size > 4 << 20:
                continue
            seen.add(lba)
            d, o = self.data(lba, size), 0
            while o < len(d):
                n = d[o]
                if n < 34 or o + n > len(d):
                    o = (o // 2048 + 1) * 2048
                    continue
                elba, esize = struct.unpack_from('<I4xI', d, o + 2)
                name = d[o + 33:o + 33 + d[o + 32]]
                if name not in (b'\0', b'\1'):
                    name = prefix + name.decode('latin-1').split(';')[0]
                    if d[o + 25] & 2:
                        todo.append((elba, esize, name + '/'))
                    elif elba < self.n:
                        yield elba, esize, name
                o += n

    def file_at(self, lba):
        k = bisect.bisect_right(self.lbas, lba) - 1
        if k >= 0 and lba < self.lbas[k] + (self.files[k][1] + 2047) // 2048:
            return self.files[k]
        return None

    def where(self, lba, word):
        """(file name, readable address) of a word in a sector"""
        f = self.file_at(lba)
        if not f:
            return '(outside any file)', 'sector %d' % lba
        off = (lba - f[0]) * 2048 + word * 4
        head = self.data(f[0], 2048)
        if head[:8] == b'PS-X EXE' and off >= 0x800:
            return f[2], '0x%08x' % (struct.unpack_from('<I', head, 0x18)[0] + off - 0x800)
        return f[2], 'file offset 0x%x' % off

    def serial(self):
        """The serial of the boot executable, or None.  Raises NotADisc if this is no PS1 disc."""
        names = {f[2].upper(): f for f in self.files}
        boot = None
        if 'SYSTEM.CNF' in names:
            f = names['SYSTEM.CNF']
            if re.search(rb'BOOT2\s*=', self.data(f[0], min(f[1], 2048))):
                raise NotADisc('PS2 disc')
            m = re.search(r'BOOT\s*=\s*cdrom:?[\\/]*([^;\s]+)',
                          self.data(f[0], min(f[1], 2048)).decode('latin-1'), re.I)
            boot = m and m.group(1).replace('\\', '/')
        for n in [boot] if boot else names:
            m = re.fullmatch(r'([A-Z]{4})[_-]?(\d{3})\.?(\d{2})', n.split('/')[-1].upper())
            if m:
                return ''.join(m.groups())
        if not boot and not any(self.data(f[0], 2048)[:8] == b'PS-X EXE' for f in self.files):
            raise NotADisc('no PS1 executable')
        return None


# ------------------------------------------------------------------- checks

def patch_state(img, path):
    """'fixed', 'not fixed' or 'partly fixed', from comparing a PPF with the image;
    None if that cannot be told (a PPF2 or xdelta patch, or not a raw 2352 image)"""
    path = os.path.join(ROOT, path)
    with open(path, 'rb') as f:
        if f.read(5) != b'PPF30' or img.stride != 2352:
            return None
    recs = ppflib.decode(path)['recs']
    base, end = img.start * 2352, len(img.mm)
    if any(base + o + len(d) > end for o, d in recs):
        return 'not fixed'
    # EDC bytes are optional: tools that patch an image often recompute or skip them
    code = [(o, d) for o, d in recs if o % 2352 < 2072] or recs
    n = sum(img.mm[base + o:base + o + len(d)].tobytes() == bytes(d) for o, d in code)
    return 'fixed' if n == len(code) else 'not fixed' if n == 0 else 'partly fixed'


def known_issues(img, md5, ids):
    out = []
    for gid in ids:
        fix = ppf_fixes.get(gid)
        if fix:
            tags = ','.join(fix.get('tags', [])) or 'any'
            hashes = fix.get('hashes', {})
            entry = hashes.get(md5, {})
            paths = {v for k, v in entry.items()} or ({fix['ppf']} if 'ppf' in fix else set())
            exact = bool(paths)
            if not paths:           # another dump, or a patched one: try each PPF we have
                paths = {v for h in hashes.values() for v in h.values()}
            states = {p: patch_state(img, p) for p in sorted(paths)}
            done = [p for p, s in states.items() if s == 'fixed']
            if done and (exact and len(done) == len(paths) or not exact):
                out.append(('FIXED', tags, 'already patched with %s' % ', '.join(done), fix['desc']))
            else:
                part = [p for p, s in states.items() if s == 'partly fixed']
                note = ('fix: ' + ', '.join(sorted(paths)) if exact else
                        'this dump is not one the fix was made for (md5 %s), so pop-fe will not '
                        'apply it' % md5)
                if part and exact and not entry:            # a listed md5 is an original disc
                    note += ' (some of its bytes are already there)'
                if exact and None in states.values():
                    note += ' (cannot tell whether it is already applied)'
                out.append(('KNOWN', tags, fix['desc'], note))
        for target, text in CONFIG_ISSUES.get(gid, []):
            cfg = games.get(gid, {}).get(target + 'config')
            out.append(('KNOWN', target, text, 'fix: %s, applied by pop-fe' % cfg if cfg
                        else 'its config is missing from gamedb'))
    return out


def scan_track(img, code):
    """One pass over track 1: its md5, and {check: [(lba, word)]}"""
    h, hits = hashlib.md5(), {}
    for lba in range(0, img.n, CHUNK):
        raw = img.raw(lba, CHUNK)
        h.update(raw.tobytes())
        if not code:
            continue
        # one sector of overlap; a hit belongs to the chunk it starts in
        W = img.user(lba, CHUNK + 1).reshape(-1).view('<u4')
        found = {k: find_sig(W, p) for k, p in SIGS.items()}
        found['lwlpair'], found['f1exit'] = find_lwlpair(W), find_f1exit(W)
        for k, idx in found.items():
            idx = idx[idx < CHUNK * 512]
            if len(idx):
                hits.setdefault(k, []).extend((lba + int(i) // 512, int(i) % 512) for i in idx)
    return h.hexdigest(), hits


def code_issues(img, hits):
    """Turn raw signature hits into findings, applying the two-part signatures"""
    per = {}                                    # check -> file -> [address]
    for k, places in hits.items():
        for lba, word in places:
            name, addr = img.where(lba, word)
            per.setdefault(k, {}).setdefault(name, []).append(addr)
    for k, needs in (('earing', ('kon_w', 'kon_j')), ('dd2draw', ('zsf',))):
        ok = set().union(*(per.get(n, {}) for n in needs))
        per[k] = {f: a for f, a in per.get(k, {}).items() if f in ok}
    out = []
    for k, (target, text) in CODE.items():
        for name, addrs in sorted(per.get(k, {}).items()):
            out.append(('CODE', target, text, '%s: %d site%s, first at %s' %
                        (name, len(addrs), 's' * (len(addrs) > 1), addrs[0])))
    return out


def lead_issues(img):
    out, failed = [], []
    for lba, size, name in img.files:
        if not 0x1000 <= size <= 2 << 20 or img.data(lba, 2048)[:8] != b'PS-X EXE':
            continue
        blob = img.data(lba, size)
        ta = struct.unpack_from('<I', blob, 0x18)[0]
        blob = blob[:0x800 + (len(blob) - 0x800) // 4 * 4]
        W = struct.unpack_from('<%dI' % ((len(blob) - 0x800) // 4), blob, 0x800)

        def cdread():
            r = cdreadscan.scan(ta, W)
            return ['0x%08x' % f for f, _ in r['hits']] if r and r.get('ok') else []

        def initgeom():
            r = initgeom_scan.scan_exe(name, blob)
            return [m.group(1) for m in (re.search(r' at (\w+).*LOOP.*MDEC', x) for x in r[1]) if m] \
                if r and 'CANDIDATE' in r[2] else []

        def dsread():
            A, sites = np.array(W, dtype=np.uint32), []
            for f in find_sig(A, DSREADSYNC):
                jal = 0x0c000000 | (ta + 4 * int(f)) >> 2 & 0x3ffffff
                i = np.flatnonzero(A[:-2] == np.uint32(jal))
                sites += ['0x%08x' % (ta + 4 * int(k)) for k in i[A[i + 2] == 0x1440fffd]]
            return sites

        def dsflag():
            return ['0x%08x' % (ta + 4 * int(k) + 28)        # the nop to replace
                    for k in find_sig(np.array(W, dtype=np.uint32), LIBDSFLAG)]

        for key, fn in (('cdread', cdread), ('initgeom', initgeom), ('dsread', dsread),
                        ('dsflag', dsflag)):
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    sites = fn()
            except Exception as e:                  # a scanner tripping over odd code
                failed.append('%s on %s: %s' % (key, name, e or type(e).__name__))
                continue
            if sites:
                target, text = LEADS[key]
                out.append(('LEAD', target, text, '%s: %d site%s, first at %s' %
                            (name, len(sites), 's' * (len(sites) > 1), sites[0])))
    return out, failed


# ------------------------------------------------------- finding the images

def open_image(path, tmp):
    ext = os.path.splitext(path)[1].lower()
    if ext == '.zip':
        with zipfile.ZipFile(path) as z:
            seen = {}
            for m in z.infolist():
                base = os.path.basename(m.filename.replace('\\', '/'))      # never trust its paths
                ext = os.path.splitext(base)[1].lower()
                if m.is_dir() or ext not in IMAGE_EXT - {'.zip'}:
                    continue
                if ext not in ('.cue', '.ccd') and m.file_size < 1 << 20:
                    continue                                # firmware blobs and the like
                if base in seen:
                    raise ValueError('two files called %s in the zip' % base)
                seen[base] = os.path.join(tmp, base)
                with z.open(m) as i, open(seen[base], 'wb') as o:
                    shutil.copyfileobj(i, o, 1 << 20)
        inner = find_images([tmp])[0]
        if not inner:
            raise NotADisc('no disc image inside')
        if len(inner) > 1:
            raise ValueError('%d disc images in one zip; unpack it first' % len(inner))
        sub = tempfile.mkdtemp(dir=tmp)
        return open_image(inner[0], sub)
    if ext in ('.cue', '.ccd'):
        toc = parse_cue(path) if ext == '.cue' else ccd2cue(parse_ccd(path))
        t = toc['TRACKS'][1]
        if t['MODE'] == 'AUDIO':
            raise NotADisc('audio CD')
        i = t['INDEX'][max(t['INDEX'])]                      # same choice as bchunk.md5()
        if t['MODE'].endswith('/2352'):
            return Image(t['FILE'], i['STARTSECT'], i['STOPSECT'])
        return Image(t['FILE'])
    return Image(path)


IMAGE_EXT = {'.cue', '.ccd', '.zip', '.bin', '.img', '.iso', '.mdf'}
UNSUPPORTED = {'.chd', '.pbp', '.ecm', '.7z', '.rar', '.cso', '.nrg', '.cdi', '.pkg'}


def find_images(args):
    """([image paths], number of unsupported containers).  A .bin/.img that belongs
    to a .cue/.ccd is represented by that file."""
    files = []
    for a in args:
        if os.path.isdir(a):
            for d, dirs, names in os.walk(a):
                dirs.sort()
                files += [os.path.join(d, n) for n in sorted(names)]
        else:
            files.append(a)
    ext = lambda p: os.path.splitext(p)[1].lower()
    owned = set()
    for p in files:
        if ext(p) == '.cue':
            try:
                text = open(p, errors='replace').read()
            except OSError:
                continue
            for q, u in re.findall(r'^\s*FILE\s+(?:"([^"]+)"|(\S+))', text, re.M | re.I):
                name = (q or u).replace('\\', '/')
                owned.add(os.path.realpath(os.path.join(os.path.dirname(p), name)))
        elif ext(p) == '.ccd':
            owned.add(os.path.realpath(os.path.splitext(p)[0] + '.img'))
    out = [p for p in files if ext(p) in IMAGE_EXT and os.path.realpath(p) not in owned]
    return out, sum(ext(p) in UNSUPPORTED for p in files)


def scan_image(job):
    path, opt = job
    res = dict(path=path, title='', found=[], error=None, notdisc=False, failed=[])
    tmp = None
    try:
        if path.lower().endswith('.zip'):
            tmp = tempfile.mkdtemp(prefix='scan-known-', dir=opt.tmp)
        img = open_image(path, tmp)
        serial = img.serial()
        md5, hits = scan_track(img, not opt.known_only)
        rec = disc_by_md5.get(md5, {})
        ids = [i for i in dict.fromkeys((rec.get('id'), serial)) if i]
        if 'SCES02836' in ids:
            ids.append('SCPS02836')                          # Terracon, renamed by pop-fe for the PSP
        name = rec.get('title') or next((games[i]['title'] for i in ids if i in games), 'unknown game')
        res['title'] = '%s [%s]%s' % (name, ids[0] if ids else 'no serial', '' if rec else ' (md5 not in db)')
        res['found'] = known_issues(img, md5, ids)
        if opt.configs:
            for i in ids:
                for t in ('psp', 'ps3'):
                    c = games.get(i, {}).get(t + 'config')
                    if c and not any(x[0] == t for x in CONFIG_ISSUES.get(i, [])):
                        res['found'].append(('CONFIG', t, 'gamedb has a config for this disc', c))
        if not opt.known_only:
            res['found'] += code_issues(img, hits)
            if not opt.no_leads:
                leads, res['failed'] = lead_issues(img)
                res['found'] += leads
    except NotADisc as e:
        res['notdisc'], res['error'] = True, str(e)
    except Exception as e:
        res['error'] = str(e) or type(e).__name__
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('paths', nargs='+', metavar='DIR')
    ap.add_argument('-v', '--verbose', action='store_true')
    ap.add_argument('--known-only', action='store_true')
    ap.add_argument('--no-leads', action='store_true')
    ap.add_argument('--configs', action='store_true')
    ap.add_argument('-j', type=int, default=2, metavar='N')
    # not /tmp: that is often a RAM disk, and a disc image can fill it
    ap.add_argument('--tmp', metavar='DIR', default='/var/tmp' if os.path.isdir('/var/tmp') else None)
    opt = ap.parse_args()
    for p in opt.paths:
        if not os.path.exists(p):
            ap.error('%s does not exist' % p)
    paths, unsupported = find_images(opt.paths)
    count = dict(discs=0, issues=0, fixed=0, leads=0, errors=0, notdisc=0)
    tty = sys.stderr.isatty()
    with multiprocessing.Pool(max(1, opt.j)) as pool:
        for n, r in enumerate(pool.imap_unordered(scan_image, [(p, opt) for p in paths]), 1):
            if tty:
                print('\r\x1b[K', end='', file=sys.stderr, flush=True)
            kinds = {f[0] for f in r['found']}
            if r['notdisc']:
                count['notdisc'] += 1
                if opt.verbose:
                    print('%s\n  skipped: %s' % (r['path'], r['error']))
            elif r['error']:
                count['errors'] += 1
                print('%s\n  COULD NOT SCAN: %s' % (r['path'], r['error']))
            else:
                count['discs'] += 1
                count['issues'] += bool(kinds & {'KNOWN', 'CODE'})
                count['fixed'] += 'FIXED' in kinds
                count['leads'] += kinds == {'LEAD'}
                if r['found'] or r['failed'] or opt.verbose:
                    print('%s\n  %s' % (r['path'], r['title']))
                    if not r['found']:
                        print('  nothing found')
                for kind, target, text, note in r['found']:
                    if not opt.verbose:                     # gamedb's descriptions run to a page
                        text, note = (re.split(r'(?<=[a-z0-9)])\. (?=[A-Z(])', t)[0] for t in (text, note))
                    print('  %-6s [%s] %s\n         %s' % (kind, target.upper(), text, note))
                for f in r['failed']:
                    print('  NOTE   this check did not run: %s' % f)
            sys.stdout.flush()
            if tty:
                print('%d/%d images' % (n, len(paths)), end='', file=sys.stderr, flush=True)
    if tty:
        print('\r\x1b[K', end='', file=sys.stderr)
    print('\n%(discs)d discs scanned: %(issues)d with a known issue, %(fixed)d already fixed, '
          '%(leads)d with only leads, %(errors)d could not be scanned.' % count)
    if count['notdisc'] or unsupported:
        print('Skipped %d files that are not PS1 disc images and %d in formats this does not read (%s).' %
              (count['notdisc'], unsupported, ' '.join(sorted(UNSUPPORTED))))
    return 1 if count['issues'] else 2 if count['errors'] else 0


if __name__ == '__main__':
    sys.exit(main())
