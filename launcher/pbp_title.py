#!/usr/bin/env python3
"""Set the TITLE in an EBOOT.PBP's PARAM.SFO in place: pbp_title.py EBOOT.PBP 'NEW TITLE'"""
import struct
import sys

pbp, title = sys.argv[1], sys.argv[2].encode()
with open(pbp, 'r+b') as f:
    hdr = f.read(0x28)
    sfo_off, icon_off = struct.unpack_from('<II', hdr, 8)
    f.seek(sfo_off)
    sfo = bytearray(f.read(icon_off - sfo_off))
    magic, ver, key_tab, data_tab, n = struct.unpack_from('<IIIII', sfo, 0)
    for i in range(n):
        ko, fmt, ln, mx, do = struct.unpack_from('<HHIII', sfo, 20 + 16 * i)
        k = sfo[key_tab + ko:sfo.index(b'\0', key_tab + ko)]
        if k == b'TITLE':
            if len(title) + 1 > mx:
                sys.exit('title too long (max %d)' % (mx - 1))
            o = data_tab + do
            sfo[o:o + mx] = title + bytes(mx - len(title))
            struct.pack_into('<I', sfo, 20 + 16 * i + 4, len(title) + 1)
            f.seek(sfo_off)
            f.write(sfo)
            print('TITLE ->', title.decode())
            break
    else:
        sys.exit('no TITLE')
