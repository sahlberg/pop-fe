#!/usr/bin/env python3
"""Replace DATA.PSP inside an existing EBOOT.PBP with the pop-fe launcher.

    pbp_datapsp.py EBOOT.PBP datapsp.prx [--flags N]

DATA.PSP must fit in the gap before DATA.PSAR (popstation pads DATA.PSAR to a
64 KiB boundary), so nothing else in the file moves.  --flags sets the
launcher's popfe_cfg[1] (bit0 load POPFEK.PRX, bit1 restore POPS LZRC decoder).
"""
import argparse
import struct
import sys

p = argparse.ArgumentParser()
p.add_argument('pbp')
p.add_argument('prx')
p.add_argument('--flags', type=lambda x: int(x, 0), default=None)
a = p.parse_args()

prx = bytearray(open(a.prx, 'rb').read())
if a.flags is not None:
    i = prx.find(struct.pack('<I', 0x434C4650))
    if i < 0 or prx.find(struct.pack('<I', 0x434C4650), i + 1) >= 0:
        sys.exit('PFLC config word not found exactly once')
    struct.pack_into('<I', prx, i + 4, a.flags)

with open(a.pbp, 'r+b') as f:
    hdr = f.read(0x28)
    if hdr[:4] != b'\0PBP':
        sys.exit('not a PBP')
    psp_off, psar_off = struct.unpack_from('<II', hdr, 0x20)
    gap = psar_off - psp_off
    if len(prx) > gap:
        sys.exit('DATA.PSP is %d bytes, only %d fit' % (len(prx), gap))
    f.seek(psp_off)
    f.write(bytes(prx) + bytes(gap - len(prx)))
print('DATA.PSP replaced: %d bytes at 0x%x (gap %d), flags=%s' %
      (len(prx), psp_off, gap, a.flags))
