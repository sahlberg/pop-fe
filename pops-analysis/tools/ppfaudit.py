"""Audit shipped PPFs for delay-slot defects.

Born 2026-08-16, after the DD2 frame counter came back from hardware painting
exactly ONE of its twenty cells.  The cause was not the counter: `place()` in
mkppf_mktprobe14.py had chosen a fragment boundary immediately after the cell
loop's `bne`, and the bridge `j <next fragment>` it appends when it splits
landed in that branch's DELAY SLOT.  The branch is taken, the bridge fires
anyway, and the loop runs exactly once.

Nothing about that is visible in the generator's output -- it prints a happy
"N insns spare" -- and nothing about it is visible in a screenshot pre-screen
either, because the build runs fine.  It is only visible in the instruction
stream, which is what this checks.

Two defect classes:

  BRANCH-IN-DELAY-SLOT   a conditional branch immediately followed by another
                         branch or jump.  Undefined on R3000 and, however the
                         recompiler resolves it, not what the author wrote.

  SELF-BRANCH            a branch whose target is itself (offset -1), i.e. a
                         label that resolved to the branch's own index.  Spins
                         forever when taken.  Found in MKT probe6.

Usage:
    python3 ppfaudit.py                 # every DD2 and MKT ppf
    python3 ppfaudit.py <ppf> ...       # named ones, game inferred from name
"""
import os, sys, struct, glob
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import ppf as ppflib
from dd2verify import dis

SEC, RAWHDR, USER, EXEHDR, TADDR = 2352, 24, 2048, 0x800, 0x80010000

GAMES = {
    'DD2': dict(lba=18306, exe=os.path.join(HERE, '..', 'DD2_EXE.bin'),
                glob='SCUS-94350*.ppf'),
    'MKT': dict(lba=129, exe=os.path.join(HERE, '..', 'TRILOGY_EXE.bin'),
                glob='SLUS-00330*.ppf'),
    'HAZ': dict(lba=209, exe=os.path.join(HERE, '..', 'hazzard', 'SLUS_008.59'),
                glob='SLUS-00859*.ppf'),
    'PM': dict(lba=272563, exe=os.path.join(HERE, '..', 'SLUS_008.84'),
               glob='SLUS-00884*.ppf'),
}


def is_branch(w):
    op = w >> 26
    return op in (1, 2, 3, 4, 5, 6, 7) or (op == 0 and (w & 0x3F) in (8, 9))


def is_conditional(w):
    return (w >> 26) in (1, 4, 5, 6, 7)


def audit(path, lba, base):
    img = bytearray(base)
    outside = 0
    for off, data in ppflib.decode(path)['recs']:
        for k, b in enumerate(data):
            blk, r = divmod(off + k, SEC)
            if r < RAWHDR or r >= RAWHDR + USER:
                outside += 1
                continue
            fo = (blk - lba) * USER + (r - RAWHDR)
            if 0 <= fo < len(img):
                img[fo] = b
            else:
                outside += 1
    hits = []
    for fo in range(0, len(img) - 8, 4):
        if img[fo:fo+4] == base[fo:fo+4]:
            continue                       # only judge words the patch wrote
        w = struct.unpack_from('<I', img, fo)[0]
        n = struct.unpack_from('<I', img, fo + 4)[0]
        va = TADDR + fo - EXEHDR
        if is_conditional(w) and (w & 0xFFFF) == 0xFFFF:
            hits.append(('SELF-BRANCH', va, w, n))
        elif is_conditional(w) and is_branch(n):
            hits.append(('BRANCH-IN-DELAY-SLOT', va, w, n))
    return hits, outside


def main(argv):
    todo = []
    if argv:
        for p in argv:
            bn = os.path.basename(p)
            g = ('MKT' if 'SLUS-00330' in bn else
                 'HAZ' if 'SLUS-00859' in bn else
                 'PM' if 'SLUS-00884' in bn else 'DD2')
            todo.append((g, p))
    else:
        for g, cfg in GAMES.items():
            for p in sorted(glob.glob(os.path.join(HERE, '..', '..', 'ppf',
                                                   cfg['glob']))):
                todo.append((g, p))
    cache, bad = {}, 0
    for g, p in todo:
        if g not in cache:
            cache[g] = open(GAMES[g]['exe'], 'rb').read()
        hits, outside = audit(p, GAMES[g]['lba'], cache[g])
        note = f'  ({outside} bytes outside image)' if outside else ''
        print(f'{g} {os.path.basename(p):<40}'
              f'{"*** %d ***" % len(hits) if hits else "ok"}{note}')
        for kind, va, w, n in hits:
            bad += 1
            print(f'      {kind}')
            print(f'      {va:#010x}  {dis(w, va)}')
            print(f'      {va+4:#010x}  {dis(n, va+4)}   <- delay slot')
    print(f'\n{len(todo)} patches, {bad} defects')
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
