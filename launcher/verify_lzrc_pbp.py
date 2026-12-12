#!/usr/bin/env python3
"""Check every ISO block of a single-disc EBOOT.PBP against the source image.

    verify_lzrc_pbp.py EBOOT.PBP image.bin

For each index entry: decode (LZRC if shorter than 0x9300, else stored),
compare with the source image, and check the SHA1 field: LZRC blocks must
carry SHA1(stored bytes)[:16] (what the PS3 checks).  Reports idx[6] values.
"""
import collections
import hashlib
import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import popstation  # noqa: E402

pbp, img = sys.argv[1], sys.argv[2]
f = open(pbp, 'rb')
hdr = f.read(0x28)
psar = struct.unpack_from('<I', hdr, 0x24)[0]
f.seek(psar)
magic = f.read(16)
iso = psar
if magic == b'PSTITLEIMG000000':
    f.seek(psar + 0x200)
    iso = psar + struct.unpack('<I', f.read(4))[0]
f.seek(iso)
if f.read(12) != b'PSISOIMG0000':
    sys.exit('no PSISOIMG for disc 1')
f.seek(iso + 0x4000)
idx = f.read(0x100000 - 0x4000)
src = open(img, 'rb')
flags6 = collections.Counter()
n = lz = raw = bad = badsha = 0
for i in range(0, len(idx), 32):
    off, ln = struct.unpack_from('<IH', idx, i)
    if ln == 0:
        break
    e = idx[i:i + 32]
    flags6[e[6]] += 1
    f.seek(iso + 0x100000 + off)
    stored = f.read(ln)
    ref = src.read(0x9300)
    ref = ref + bytes(0x9300 - len(ref))
    if ln != 0x9300:
        lz += 1
        out = popstation.ps3_lzrc_decompress(stored)
        if hashlib.sha1(stored).digest()[:16] != e[8:24]:
            badsha += 1
    else:
        raw += 1
        out = stored
        if hashlib.sha1(stored).digest()[:16] != e[8:24]:
            badsha += 1
    if out != ref:
        bad += 1
        if bad <= 5:
            print('block %d mismatch' % n)
    n += 1
print('blocks=%d lzrc=%d stored=%d mismatches=%d bad_sha=%d idx6=%s' %
      (n, lz, raw, bad, badsha, dict(flags6)))
sys.exit(1 if bad or badsha else 0)
