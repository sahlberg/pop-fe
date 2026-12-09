#!/usr/bin/env python3
"""Read Eggs of Steel (SLUS-00751) movie/CD/MDEC state out of a DuckStation savestate.

    python3 eos_state.py [state.sav] [--dump ram.bin]

Default state: ~/.local/share/duckstation/savestates/SLUS-00751_resume.sav.
RAM is located by voting on four 64-byte anchors taken from the on-disc EXE
(see memory: duckstation-savestate-readout).  Prints the CD request block, the
channel mask, slot pointers, the decode busy flag, and the MDEC input buffer
header so the command word count can be checked against what DMA0 will move
((count >> 5) << 5 words, see DecDCTin at 0x800471FC).
"""
import os, struct, sys, zstandard

EXE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'eos', 'SLUS_007.51')
T = 0x80012000


def load_ram(path):
    raw = open(path, 'rb').read()
    blobs, i = [], 0
    while True:
        i = raw.find(b'\x28\xb5\x2f\xfd', i)
        if i < 0:
            break
        try:
            blobs.append(zstandard.ZstdDecompressor().decompressobj().decompress(raw[i:]))
        except zstandard.ZstdError:
            pass
        i += 4
    exe = open(EXE, 'rb').read()
    anchors = [0x80014000, 0x80020000, 0x80030118, 0x80047200]
    for blob in sorted(blobs, key=len, reverse=True):
        votes = {}
        for va in anchors:
            a = exe[va - T + 0x800: va - T + 0x840]
            j = blob.find(a)
            if j >= 0:
                base = j - (va & 0x1FFFFF)
                votes[base] = votes.get(base, 0) + 1
        if votes:
            base, n = max(votes.items(), key=lambda kv: kv[1])
            if n >= 3:
                return blob[base: base + 0x200000], n
    raise SystemExit('RAM not found in savestate (fewer than 3 of 4 anchors agree)')


def main():
    argv = sys.argv[1:]
    dump = None
    if '--dump' in argv:
        k = argv.index('--dump')
        dump = argv[k + 1]
        del argv[k:k + 2]
    args = argv
    path = args[0] if args else os.path.expanduser(
        '~/.local/share/duckstation/savestates/SLUS-00751_resume.sav')
    ram, votes = load_ram(path)
    w = lambda va: struct.unpack_from('<I', ram, va & 0x1FFFFF)[0]
    h = lambda va: struct.unpack_from('<H', ram, va & 0x1FFFFF)[0]
    b = lambda va: ram[va & 0x1FFFFF]
    print(f'{path}  (RAM located, {votes}/4 anchors agree)')
    R = 0x800815E0
    print(f'request block @{R:08x}: status(+40)={w(R+0x40)}  chanmask(+24)={w(R+0x24):#x}  '
          f'flags(+00)={w(R):#x}  lba(+18)={w(R+0x18)}  end(+08)={w(R+8)}  start(+10)={w(R+0x10)}')
    print(f'   +2c counters={w(R+0x2c):#010x}  +14 sectors={w(R+0x14)}  +28 retries={w(R+0x28)}  '
          f'+38 desc={w(R+0x38):#x}')
    print(f'current request *(8005A97C)={w(0x8005A97C):#x}  last cmd *(8005A980)={b(0x8005A980):#x}')
    print(f'slotA *(80072FA8)={w(0x80072FA8):#x}  slotB *(80072FAC)={w(0x80072FAC):#x}')
    print(f'decode busy *(80083F72)={h(0x80083F72)}  skip *(80083F74)={h(0x80083F74)}  '
          f'mode *(80083F80)={w(0x80083F80):#x}  outsize *(80073ED8)={w(0x80073ED8):#x}')
    d = w(R + 0x38)
    if 0x80000000 <= d < 0x80200000:
        print(f'descriptor @{d:08x}: hdr+subhdr {[hex(w(d+0x10+4*k)) for k in range(5)]}  '
              f'ring prod(+364)={w(d+0x364):#x} cons(+368)={w(d+0x368):#x}')
    # libpress register table pointers (0x80061E00..) -> MADR/BCR/CHCR as last written are
    # not in RAM; but the MDEC input buffer is: scan for 0x38xxxxxx command headers in RAM
    print('MDEC decode command words (0x3800xxxx / 0x3x...) found in RAM:')
    seen = 0
    for off in range(0, 0x200000, 4):
        v = struct.unpack_from('<I', ram, off)[0]
        if (v & 0xF0000000) == 0x30000000 and (v & 0x01FF0000) == 0 and 0 < (v & 0xffff) <= 0x8000:
            cnt = v & 0xffff
            seen += 1
            if seen <= 20:
                print(f'   {0x80000000+off:08x}: {v:#010x}  count={cnt} words  '
                      f'count%32={cnt % 32}  DMA moves {(cnt >> 5) << 5}')
    if dump:
        open(dump, 'wb').write(ram)
        print('RAM written to', dump)


if __name__ == '__main__':
    main()
