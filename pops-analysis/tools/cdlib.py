"""Minimal MODE2/2352 CD image + ISO9660 reader for the Phantom Menace analysis."""
import struct

SECTOR = 2352
HDR = 24          # 12 sync + 4 header + 8 subheader (Mode2 Form1)
USER = 2048


class Image:
    def __init__(self, path):
        self.path = path
        self.f = open(path, 'rb')
        self.f.seek(0, 2)
        self.size = self.f.tell()
        self.nsectors = self.size // SECTOR

    def raw_sector(self, lba):
        self.f.seek(lba * SECTOR)
        return self.f.read(SECTOR)

    def data(self, lba):
        """2048 bytes of user data for sector lba."""
        return self.raw_sector(lba)[HDR:HDR + USER]

    def read(self, lba, nbytes):
        # One pread for the whole span, then strip the per-sector headers.
        # (The old version did a seek+read per 2048 bytes and grew `out` with
        # bytes concatenation, which is O(n^2) -- a bogus multi-megabyte
        # directory length made it run for ever.)
        avail = max(0, self.nsectors - lba) * USER
        nbytes = min(nbytes, avail)
        if nbytes <= 0:
            return b''
        nsec = (nbytes + USER - 1) // USER
        self.f.seek(lba * SECTOR)
        raw = self.f.read(nsec * SECTOR)
        out = bytearray()
        for i in range(nsec):
            o = i * SECTOR + HDR
            out += raw[o:o + USER]
        return bytes(out[:nbytes])

    # ---- offset mapping helpers ----
    def file_off_to_lba(self, off):
        lba, rem = divmod(off, SECTOR)
        return lba, rem, rem - HDR   # third value = offset within 2048 user data

    def lba_off_to_file_off(self, lba, useroff):
        return lba * SECTOR + HDR + useroff


def both16(b, o):
    return struct.unpack_from('<H', b, o)[0]


def both32(b, o):
    return struct.unpack_from('<I', b, o)[0]


def parse_dir(img, lba, length, path='/'):
    """Yield (path, lba, size, isdir)."""
    buf = img.read(lba, length)
    entries = []
    pos = 0
    while pos < len(buf):
        rlen = buf[pos]
        if rlen == 0:
            # advance to next logical sector boundary
            pos = (pos // USER + 1) * USER
            if pos >= len(buf):
                break
            continue
        rec = buf[pos:pos + rlen]
        ext_lba = both32(rec, 2)
        ext_len = both32(rec, 10)
        flags = rec[25]
        namelen = rec[32]
        name = rec[33:33 + namelen]
        if namelen == 1 and name in (b'\x00', b'\x01'):
            pass
        else:
            nm = name.decode('latin-1').split(';')[0]
            entries.append((path + nm, ext_lba, ext_len, bool(flags & 2)))
        pos += rlen
    return entries


def walk(img, root_lba, root_len):
    out = []
    stack = [(root_lba, root_len, '/')]
    while stack:
        lba, ln, p = stack.pop(0)
        for e in parse_dir(img, lba, ln, p):
            out.append(e)
            if e[3]:
                stack.append((e[1], e[2], e[0] + '/'))
    return out


def open_iso(path):
    img = Image(path)
    pvd = img.data(16)
    assert pvd[1:6] == b'CD001', pvd[:16]
    rootrec = pvd[156:156 + 34]
    root_lba = both32(rootrec, 2)
    root_len = both32(rootrec, 10)
    return img, root_lba, root_len
