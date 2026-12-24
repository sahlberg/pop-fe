#!/usr/bin/env python3
r"""Scan a PS1 disc for the "two CdReads from one position command" signature.

Motivation: Adidas Power Soccer (SCUS-94502) hung on its boot loading screen and
later froze in attract mode under POPS.  Three of its loaders read a header
sector and then an index, from a SINGLE position command -- and PSY-Q libcd's
`CD_read` skips its own reposition on the FIRST attempt of every `CdRead`:

    slti $v0,$v0,7 ; beqz $v0, <skip the Pause+Setloc>

so the second read only lands correctly if the drive is still where the last
position command put it.  Real hardware satisfies that.  POPS does not.  Adding
an explicit `CdControl(CdlSeekL, &loc, 0)` before each second read fixed both
symptoms (verified on hardware 2026-09-02).

None of that is specific to the title.  Any game that issues more than one
`CdRead` per position command is exposed, and it is a cheap thing to check
before starting work on a game that hangs or corrupts data under POPS.

SELF-CALIBRATING -- no hardcoded addresses.  libcd is located from the game's
own code:

  METHOD A -- ATTEMPTED AND ABANDONED, kept here so it is not retried blindly.
  libcd's `CD_read` itself IS reliably locatable, whatever idiom the game uses:  Its first-attempt skip is preceded by a retry-counter
  prologue, and the pair is offset-independent:

      addiu rX,rY,-1 ; sw rX,0(rZ) ; blez rY   ... slti rt,rs,7 ; beqz rt,<fwd>

  but deriving the PUBLIC `CdRead` from it by call-graph shape did not converge.
  Four rules were tried against the known answer (0x800898E8 in Adidas) and all
  four picked something else:

      walk up while there is a single caller  -> stops at CD_read (3 callers)
      BFS up, most call sites                 -> 0x8002D5D0, game code
      stop at the first qualifying level      -> 0x8008B978, another libcd public
      + require locality to CD_read           -> 0x8008983C, the most-used public

  The address is still reported as context.  If this is picked up again, get a
  ground truth for two or three more games first rather than tuning against one.

  METHOD B -- what actually runs.  (A bare `slti rt,rs,7 ; beqz`
  is not selective enough -- 4 hits in Adidas, 15 in NFS3 -- and the branch
  distance is not portable: +89 instructions in Adidas and MKT, other builds
  differ.)

  Count each completed read by its polling idiom:
         jal  <CdReadSync> ; move $a1,$zero ; bgtz $v0,<back> ; ori $a0,$zero,1
     Counting SPINS rather than trying to identify `CdRead` itself avoids a
     trap: walking back from a spin to the nearest `jal` finds the error-message
     printf on the failure path, not the read.
  Either way, the CdControl family is any target called with $a0 = an immediate
  CdlSetloc(02) / CdlSeekL(15) / CdlSeekP(16), and every function is then
  scored: reads vs position commands.

LIMITATION.  Method A only recognises the libcd revision whose `CD_read` has
that prologue; measured 2026-09-02 it fires on Adidas (x3) and Mortal Kombat
Trilogy but not on Brave Fencer Musashi, Fear Effect 2, Monkey Hero, NFS2/3 or
Sonic, all of which do link libcd.  Method B only sees the non-blocking poll.
When neither applies the disc is reported NOT ANALYSABLE -- which means the
check did NOT run, NOT that the game is clean.

A function with no position command at all is a libcd-internal helper called
with the location already set, and is not reported.

    python3 cdreadscan.py <disc.bin|disc.cue> ...
    python3 cdreadscan.py -v <disc.bin>          # also list every CD call site
"""
import os, re, sys, struct, bisect
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cdinit_loop_scan import boot_exe, load_exe, sectors, read_sector, iso_files

POS_CMDS = {0x02: 'CdlSetloc', 0x15: 'CdlSeekL', 0x16: 'CdlSeekP'}


def scan(taddr, W):
    n = len(W)
    va = lambda i: taddr + i * 4
    idx = lambda a: (a - taddr) // 4
    jal_to = {}
    for i in range(n):
        if (W[i] >> 26) == 3:
            t = (va(i) & 0xF0000000) | ((W[i] & 0x03FFFFFF) << 2)
            jal_to.setdefault(t, []).append(va(i))
    starts = sorted(t for t in jal_to if taddr <= t < taddr + n * 4)
    if not starts:
        return None
    def fof(a):
        k = bisect.bisect_right(starts, a) - 1
        return starts[k] if k >= 0 else None

    # METHOD A: find CD_read by its retry prologue + first-attempt skip, then
    # walk up the call graph to the public CdRead.
    cdread = None
    for i in range(n - 24):
        w = W[i]
        if (w >> 26) != 0x09 or (w & 0xFFFF) != 0xFFFF:            # addiu rX,rY,-1
            continue
        rX, rY = (w >> 16) & 0x1F, (w >> 21) & 0x1F
        x = W[i + 1]
        if (x >> 26) != 0x2B or ((x >> 16) & 0x1F) != rX or (x & 0xFFFF) != 0:
            continue                                               # sw rX,0(rZ)
        y = W[i + 2]
        if (y >> 26) != 0x06 or ((y >> 21) & 0x1F) != rY:           # blez rY
            continue
        for k in range(3, 20):
            z = W[i + k]
            if (z >> 26) == 0x0A and (z & 0xFFFF) == 7:             # slti rt,rs,7
                b = W[i + k + 1]
                if (b >> 26) == 0x04 and ((b >> 16) & 0x1F) == 0:   # beqz
                    cd_read = fof(va(i))
                    root = cd_read
                    seen, frontier, best = {root}, [root], None
                    # Ascend up to 3 levels and take the ancestor with the most
                    # call sites that is still INSIDE libcd (within 0x8000 of
                    # CD_read).  Both extra conditions are needed: without the
                    # caller count it stops at a single-caller wrapper, and
                    # without the locality it climbs out into game code
                    # (0x8002D5D0 in Adidas).  Stopping at the first level that
                    # yields any candidate is also wrong -- the public CdRead is
                    # two levels up in Adidas, and another libcd public that also
                    # calls CD_read qualifies one level up.
                    for _ in range(3):
                        nxt = []
                        for g in frontier:
                            for c in jal_to.get(g, []):
                                h = fof(c)
                                if h is None or h in seen:
                                    continue
                                seen.add(h); nxt.append(h)
                                ncall = len(jal_to.get(h, []))
                                spread = (max(jal_to[h]) - min(jal_to[h])
                                          if ncall > 1 else 0)
                                # the public entry point is called from all over
                                # the game, not from adjacent library routines
                                if (ncall >= 2 and spread > 0x1000
                                        and abs(h - root) < 0x8000
                                        and (best is None
                                             or ncall > len(jal_to[best]))):
                                    best = h
                        frontier = nxt
                    cdread = None   # see the note above: not derivable
                break
        if cdread:
            break

    # METHOD B: the read-completion poll:  jal <CdReadSync> ; move $a1,$zero ;
    #    bgtz $v0, <a few instructions back>
    #    The back-branch target and the delay slot VARY between call sites even
    #    inside one function -- one loops to the jal with `ori $a0,$zero,1` in
    #    the slot, another loops one instruction earlier with `move $s1,$zero`.
    #    So identify CdReadSync with the strict form, then count every spin that
    #    calls it.
    def spin_at(i, strict):
        if (W[i] >> 26) != 3 or W[i + 1] != 0x00002821:        # jal ; move $a1,$zero
            return None
        w = W[i + 2]
        if (w >> 26) != 0x07 or ((w >> 21) & 0x1F) != 2:        # bgtz $v0
            return None
        off = (w & 0xFFFF) - 0x10000 if (w & 0x8000) else (w & 0xFFFF)
        if strict:
            if off != -3 or W[i + 3] != 0x34040001:
                return None
        elif not (-8 <= off <= -2):
            return None
        return (va(i) & 0xF0000000) | ((W[i] & 0x03FFFFFF) << 2)

    sync = {}
    for i in range(n - 3):
        t = spin_at(i, True)
        if t is not None:
            sync[t] = sync.get(t, 0) + 1
    cdreadsync = max(sync, key=sync.get) if sync else None
    spins = ([va(i) for i in range(n - 3) if spin_at(i, False) == cdreadsync]
             if cdreadsync else [])
    if cdread is None and not spins:
        return dict(ok=False, why='NOT ANALYSABLE: no non-blocking CdReadSync poll '
                                  '(this game waits some other way) -- check did NOT run')

    # 2. the CdControl family: targets called with a position-command immediate
    def defines_a0(w):
        """does this instruction write $a0?"""
        op = w >> 26
        if op == 0:                                   # R-type: rd
            return ((w >> 11) & 0x1F) == 4 and (w & 0x3F) not in (0x08, 0x09)
        if op in (0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x01):
            return False                              # branches/jumps
        return ((w >> 16) & 0x1F) == 4                # I-type: rt

    def a0_imm(site):
        """the immediate $a0 was last set to, or None if it was set some other
        way.  Must STOP at the first definition of $a0 -- walking past an
        intervening `lui/addiu $a0, <string>` and finding a stale
        `ori $a0,$zero,0x15` counts the error-message printf as a seek."""
        for pos in [site + 4] + [site - 4 * k for k in range(1, 12)]:
            j = idx(pos)
            if not (0 <= j < n):
                continue
            w = W[j]
            if not defines_a0(w):
                continue
            if (w >> 26) == 0x0D and ((w >> 21) & 0x1F) == 0:   # ori $a0,$zero,N
                return w & 0xFFFF
            return None
        return None
    pos_sites = []
    for t, sites in jal_to.items():
        for s in sites:
            if a0_imm(s) in POS_CMDS:
                pos_sites.append((s, a0_imm(s)))

    # score every function.  Prefer method A (CdRead call sites); method B
    # (sync spins) is the fallback.
    method = 'A: CdRead call sites' if cdread else 'B: CdReadSync polls'
    marks = jal_to.get(cdread, []) if cdread else spins
    per = {}
    for s in marks:
        per.setdefault(fof(s), {'r': [], 'p': []})['r'].append(s)
    for s, c in pos_sites:
        f = fof(s)
        if f in per:
            per[f]['p'].append((s, c))
    hits = [(f, v) for f, v in sorted(per.items())
            if v['p'] and len(v['r']) > len(v['p'])]
    return dict(ok=True, cdreadsync=cdreadsync, cdread=cdread, method=method,
                nspin=len(marks), per=per, hits=hits)


def all_exes(path):
    """Every PS-X EXE on the disc, not just the boot one.  Mortal Kombat
    Trilogy's boot executable is a 212 KB loader at 0x80100000 whose real
    program is TRILOGY.EXE, a separate 700 KB overlay -- scanning only the boot
    EXE would have missed the entire game."""
    ss, off = sectors(path)
    if ss is None:
        return []
    out = []
    for nm, (lba, sz) in sorted(iso_files(path, ss, off).items()):
        if sz < 0x800:
            continue
        if read_sector(path, ss, off, lba)[:8] != b'PS-X EXE':
            continue
        data = b''.join(read_sector(path, ss, off, lba + k)
                        for k in range((sz + 2047) // 2048))[:sz]
        out.append((nm.split(';')[0], data))
    return out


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
    out = []
    for n, rd in files:
        # iso_files() hands back a reader function per file, not the bytes
        b = rd() if callable(rd) else rd
        if n.upper().lstrip('/').startswith('SYSTEM.CNF'):
            m = _re.search(r'BOOT\s*=\s*cdrom:?\\?([A-Z0-9_.\\]+)', b.decode('latin1', 'replace'), _re.I)
            if m:
                boot = m.group(1).upper().split(';')[0].replace('\\', '/')
        if b[:8] == b'PS-X EXE':
            out.append((n.lstrip('/').split(';')[0], b))
    return out, boot


def main(argv):
    verbose = '-v' in argv
    for path in [a for a in argv if not a.startswith('-')]:
        tag = os.path.basename(path)
        exes = all_exes(path)
        if not exes:
            got = boot_exe(path)
            exes = [got] if got else []
        if not exes:
            exes = exes_any_depth(path)[0]
        if not exes:
            print(f'{tag:52s} no executable found'); continue
        for name, blob in exes:
            report_one(tag, name, blob, verbose)
        continue


def libcd_version(blob):
    """PSY-Q stamps its RCS id into the binary.  Which revision a game links
    decides whether our detectors apply at all -- measured 2026-09-02:

        bios.c 1.71 (1995/12/01)  CD_read's first-attempt reposition skip is
                                  PRESENT (Adidas Power Soccer, MK Trilogy)
        bios.c 1.86 (1997/03/28)  that structure is ABSENT (Eggs of Steel,
                                  Brunswick 2, Brian Lara, Brave Fencer, NFS3,
                                  Fear Effect 2, Monkey Hero)

    Whether 1.86 is actually IMMUNE to the double-read bug is NOT established --
    only that its CD_read is built differently and neither detector matches it.
    """
    m = re.search(rb'\$Id: bios\.c,v ([0-9.]+) ([0-9/]+)', blob)
    return f'{m.group(1).decode()} {m.group(2).decode()}' if m else '?'


def report_one(tag, name, blob, verbose):
    if True:
        ld = load_exe(blob)
        if not ld:
            print(f'{tag:52s} {name}: not a PS-X EXE'); return
        taddr, W = ld
        r = scan(taddr, W)
        if r is None or not r.get('ok'):
            why = (r or {}).get('why', 'no code')
            print(f'{tag:52s} {name}: [libcd {libcd_version(blob)}] {why}'); return
        flag = (f'*** {len(r["hits"])} SUSPECT ***' if r['hits']
                else 'no double read')
        who = (f'CdRead 0x{r["cdread"]:08x}' if r['cdread']
               else f'CdReadSync 0x{r["cdreadsync"]:08x}')
        print(f'{tag:52s} {name}  [libcd {libcd_version(blob)}]  {who}  [{r["method"]}]  '
              f'{r["nspin"]} read(s) in {len(r["per"])} function(s)  {flag}')
        for f, v in r['hits']:
            cmds = ', '.join(f'{POS_CMDS[c]}@{s:08x}' for s, c in v['p'])
            rd = ', '.join(f'{s:08x}' for s in sorted(v['r']))
            print(f'      function 0x{f:08x}: {len(v["r"])} reads (at {rd})'
                  f' but only {len(v["p"])} position command ({cmds})')
        if verbose:
            for f, v in sorted(r['per'].items()):
                print(f'      0x{f:08x}  reads {len(v["r"])}  positions {len(v["p"])}')


if __name__ == '__main__':
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    main(sys.argv[1:])
