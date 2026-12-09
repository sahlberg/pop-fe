"""PPF3.0 decode / encode."""
import struct


def decode(path):
    b = open(path, 'rb').read()
    assert b[:5] == b'PPF30', b[:5]
    method = b[5]
    desc = b[6:56].decode('latin-1')
    imagetype = b[56]
    blockcheck = b[57]
    undo = b[58]
    pos = 60
    if blockcheck:
        pos += 1024
    recs = []
    while pos < len(b):
        if len(b) - pos < 9:
            break
        off = struct.unpack_from('<Q', b, pos)[0]
        ln = b[pos + 8]
        pos += 9
        data = b[pos:pos + ln]
        pos += ln
        if undo:
            pos += ln
        recs.append((off, data))
    return dict(method=method, desc=desc, imagetype=imagetype,
                blockcheck=blockcheck, undo=undo, recs=recs)


def encode(path, desc, recs):
    """recs: list of (offset, bytes). Splits >255 automatically."""
    out = bytearray(b'PPF30')
    out.append(2)
    d = desc.encode('latin-1')[:50]
    out += d + b' ' * (50 - len(d))
    out += bytes([0, 0, 0, 0])   # imagetype=BIN, no blockcheck, no undo, dummy
    for off, data in recs:
        i = 0
        while i < len(data):
            chunk = data[i:i + 255]
            out += struct.pack('<Q', off + i)
            out.append(len(chunk))
            out += chunk
            i += len(chunk)
    open(path, 'wb').write(bytes(out))
    return len(out)
