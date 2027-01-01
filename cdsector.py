#!/usr/bin/env python
# coding: utf-8
#
# Rebuild the parts of raw MODE2/2352 sectors that are blanked in the disc
# images of PSN releases: the sync pattern, the address and, for form 1
# sectors, the EDC and ECC.

import struct
from operator import itemgetter

SYNC = b'\x00' + b'\xff' * 10 + b'\x00'


def _edc_tables():
    t = []
    for i in range(256):
        for _ in range(8):
            i = (i >> 1) ^ (0xd8018001 if i & 1 else 0)
        t.append(i)
    tables = [t]
    for _ in range(3):
        p = tables[-1]
        tables.append([(v >> 8) ^ t[v & 0xff] for v in p])
    return tables


def _ecc_tables():
    f = [(i << 1) ^ (0x11d if i & 0x80 else 0) for i in range(256)]
    b = [0] * 256
    for i in range(256):
        b[i ^ f[i]] = i
    return bytes(f), bytes(b)


_T0, _T1, _T2, _T3 = _edc_tables()
_ECC_F, _ECC_B = _ecc_tables()
# The order that the bytes of sector[12:] go into the Q parity
_Q_ORDER = itemgetter(*[((i >> 1) * 86 + j * 88) % 2236 + (i & 1)
                        for j in range(43) for i in range(52)])


def edc(data):
    """data must be a multiple of 4 bytes"""
    e = 0
    for w in struct.unpack('<%dI' % (len(data) // 4), data):
        e ^= w
        e = _T3[e & 0xff] ^ _T2[(e >> 8) & 0xff] ^ \
            _T1[(e >> 16) & 0xff] ^ _T0[e >> 24]
    return e


def _parity(data, width):
    """Parity of the columns of a table that is width bytes wide"""
    a = b = 0
    for o in range(0, len(data), width):
        v = int.from_bytes(data[o:o + width], 'big')
        b ^= v
        a = int.from_bytes((a ^ v).to_bytes(width, 'big').translate(_ECC_F), 'big')
    f = a.to_bytes(width, 'big').translate(_ECC_F)
    p = (int.from_bytes(f, 'big') ^ b).to_bytes(width, 'big').translate(_ECC_B)
    return p + (int.from_bytes(p, 'big') ^ b).to_bytes(width, 'big')


def ecc(sector):
    """The P and Q parity of a form 1 sector"""
    # The address is not part of the parity for MODE2
    data = bytes(4) + bytes(sector[16:2076])
    p = _parity(data, 86)
    return p + _parity(bytes(_Q_ORDER(data + p)), 52)


def _bcd(i):
    return i // 10 * 16 + i % 10


def rebuild_sectors(buf, lba):
    """Rebuild the blanked sectors in buf, which starts at sector lba of the
    disc. Sectors that are not blanked, or are just padding, are left as is."""
    if all(buf[o:o + 12] != bytes(12) for o in range(0, len(buf), 2352)):
        return buf
    buf = bytearray(buf)
    for o in range(0, len(buf) - 2351, 2352):
        s = buf[o:o + 2352]
        if s[:12] != bytes(12) or s[15] != 2:
            continue
        m = lba + o // 2352 + 150
        s[:12] = SYNC
        s[12:15] = bytes([_bcd(m // 4500), _bcd(m // 75 % 60), _bcd(m % 75)])
        if not s[18] & 0x20 and s[2072:] == bytes(280):
            s[2072:2076] = struct.pack('<I', edc(s[16:2072]))
            s[2076:] = ecc(s)
        buf[o:o + 2352] = s
    return bytes(buf)
