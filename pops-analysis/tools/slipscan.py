#!/usr/bin/env python3
"""Find CD sector slips in a PS1 RAM dump.

A slip is data loaded from disc in which one sector slot holds the wrong
sector: typically sector N is missing and N+1 appears twice (POPS advanced to
the next sector between libcd's header read and its data read, so CdRead's
header check passed but the data came from the following sector).

Every sector of the disc's data track is indexed by its first 32 data bytes.
The RAM dump is searched at every word for those keys, and runs of sectors laid
out 2048 bytes apart (raw) or 2044 bytes apart (games that strip a 4-byte
per-sector trailer, e.g. Heart of Darkness) are checked for continuity.

usage: slipscan.py <disc.bin> <ram.bin> [--base 0x80000000] [--lba-min N] [--lba-max N]
"""
import argparse, struct, sys

SECT, HDR = 2352, 24


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('bin'); ap.add_argument('ram')
    ap.add_argument('--base', type=lambda s: int(s, 0), default=0x80000000)
    ap.add_argument('--lba-min', type=int, default=0)
    ap.add_argument('--lba-max', type=int, default=None)
    a = ap.parse_args()

    img = open(a.bin, 'rb').read()
    n = len(img) // SECT
    hi = n if a.lba_max is None else min(n, a.lba_max + 1)
    data = {}
    idx = {}
    for lba in range(a.lba_min, hi):
        d = img[lba * SECT + HDR: lba * SECT + HDR + 2048]
        k = d[:32]
        if len(set(k)) < 8:          # padding / zero sectors: not identifiable
            continue
        idx.setdefault(k, []).append(lba)
        data[lba] = d
    ram = open(a.ram, 'rb').read()

    hits = {}
    for p in range(0, len(ram) - 32, 4):
        l = idx.get(ram[p:p + 32])
        if l:
            hits[p] = l
    print('%d identifiable sectors indexed, %d sector starts found in RAM' % (len(data), len(hits)))

    def full(p, lba, stride):
        return ram[p:p + stride] == data[lba][:stride]

    slips = 0
    for p in sorted(hits):
        for stride in (2048, 2044):
            q = p - stride
            if q not in hits:
                continue
            prev, cur = hits[q], hits[p]
            if any(c == x + 1 for x in prev for c in cur):
                continue            # continuous
            if not any(full(q, x, stride) for x in prev):
                continue            # predecessor is only a key collision
            good = [c for c in cur if full(p, c, stride)]
            if not good:
                continue
            slips += 1
            want = sorted(x + 1 for x in prev)
            print('SLIP at RAM %08x (stride %d): slot after LBA %s should hold LBA %s, holds LBA %s%s'
                  % (a.base + p, stride, prev, want, good,
                     '  (repeat of the previous slot)' if set(good) & set(prev) else ''))
    print('%d slip(s)' % slips)
    return 1 if slips else 0


if __name__ == '__main__':
    sys.exit(main())
