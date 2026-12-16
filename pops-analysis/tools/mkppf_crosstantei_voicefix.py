"""Cross Tantei Monogatari 1 (SLPM-86638/86639): store the channel state before
SpuStTransfer(PREPARE), because POPS can run the prepare callback inside the call.

    python3 mkppf_crosstantei_voicefix.py DISC.cue OUT.ppf
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cdlib  # noqa: E402
import ppf as ppflib  # noqa: E402
from capstone import Cs, CS_ARCH_MIPS, CS_MODE_MIPS32, CS_MODE_LITTLE_ENDIAN  # noqa: E402

ONE_CH_OLD = [
    0x8d02fb50,  # 67c lw    v0, -0x4b0(t0)
    0x00000000,  # 680 nop
    0x00571021,  # 684 addu  v0, v0, s7
    0x24090006,  # 688 addiu t1, zero, 6
    0xa0490008,  # 68c sb    t1, 8(v0)
    0x8d02fb50,  # 690 lw    v0, -0x4b0(t0)
    0x8fa80010,  # 694 lw    t0, 0x10(sp)
    0x24040004,  # 698 addiu a0, zero, 4
    0x01162804,  # 69c sllv  a1, s6, t0
    0x00571021,  # 6a0 addu  v0, v0, s7
    0x0c00df45,  # 6a4 jal   SpuStTransfer
    0xac500014,  # 6a8 sw    s0, 0x14(v0)
    0x145600c6,  # 6ac bne   v0, s6, 0x8002b9c8
    0x24020200,  # 6b0 addiu v0, zero, 0x200
    0x86630008,  # 6b4 lh    v1, 8(s3)
    0xae620014,  # 6b8 sw    v0, 0x14(s3)
    0x24020005,  # 6bc addiu v0, zero, 5
    0xa2620005,  # 6c0 sb    v0, 5(s3)
    0x28630002,  # 6c4 slti  v1, v1, 2
    0x146000bf,  # 6c8 bnez  v1, 0x8002b9c8
    0xa6600010,  # 6cc sh    zero, 0x10(s3)
]

ONE_CH_NEW = [
    0x8d02fb50,  # 67c lw    v0, -0x4b0(t0)      env base
    0x8fa80010,  # 680 lw    t0, 0x10(sp)        fills the load delay
    0x00571021,  # 684 addu  v0, v0, s7
    0x24090006,  # 688 addiu t1, zero, 6
    0xa0490008,  # 68c sb    t1, 8(v0)           env voice status = 6
    0xac500014,  # 690 sw    s0, 0x14(v0)        env data_addr = chunk 0
    0x24040004,  # 694 addiu a0, zero, 4         PREPARE
    0x01162804,  # 698 sllv  a1, s6, t0
    0x24030200,  # 69c addiu v1, zero, 0x200
    0xae630014,  # 6a0 sw    v1, 0x14(s3)        ch.offset = 0x200
    0x24030005,  # 6a4 addiu v1, zero, 5
    0xa2630005,  # 6a8 sb    v1, 5(s3)           ch.state = 5 before the call
    0x0c00df45,  # 6ac jal   SpuStTransfer
    0xa6600010,  # 6b0 sh    zero, 0x10(s3)      ch.counter = 0 (delay slot)
    0x86630008,  # 6b4 lh    v1, 8(s3)           chunk count
    0x00000000,  # 6b8 nop                       load delay
    0x28630002,  # 6bc slti  v1, v1, 2
    0x146000c1,  # 6c0 bnez  v1, 0x8002b9c8
    0x00000000,  # 6c4 nop
    0x00000000,  # 6c8 nop
    0x00000000,  # 6cc nop
]

TWO_CH_OLD = [
    0x24040004,  # 794 addiu a0, zero, 4
    0x27c50011,  # 798 addiu a1, fp, 0x11
    0x00b62804,  # 79c sllv  a1, s6, a1
    0x3c088006,  # 7a0 lui   t0, 0x8006
    0x8fa90010,  # 7a4 lw    t1, 0x10(sp)
    0x8d03fb50,  # 7a8 lw    v1, -0x4b0(t0)
    0x01363004,  # 7ac sllv  a2, s6, t1
    0x8fa90018,  # 7b0 lw    t1, 0x18(sp)
    0x00c52825,  # 7b4 or    a1, a2, a1
    0x00691821,  # 7b8 addu  v1, v1, t1
    0x0c00df45,  # 7bc jal   SpuStTransfer
    0xac620014,  # 7c0 sw    v0, 0x14(v1)
    0x14560080,  # 7c4 bne   v0, s6, 0x8002b9c8
    0x24020200,  # 7c8 addiu v0, zero, 0x200
    0x3c098006,  # 7cc lui   t1, 0x8006
    0xae620014,  # 7d0 sw    v0, 0x14(s3)
    0x8fa80014,  # 7d4 lw    t0, 0x14(sp)
    0x2529fae0,  # 7d8 addiu t1, t1, -0x520
    0x01091821,  # 7dc addu  v1, t0, t1
    0xac620014,  # 7e0 sw    v0, 0x14(v1)
    0x24020005,  # 7e4 addiu v0, zero, 5
    0xa2620005,  # 7e8 sb    v0, 5(s3)
    0xa0620005,  # 7ec sb    v0, 5(v1)
    0xa6600010,  # 7f0 sh    zero, 0x10(s3)
    0x0800ae72,  # 7f4 j     0x8002b9c8
    0xa4600010,  # 7f8 sh    zero, 0x10(v1)
]

TWO_CH_NEW = [
    0x24040004,  # 794 addiu a0, zero, 4         PREPARE
    0x27c50011,  # 798 addiu a1, fp, 0x11
    0x00b62804,  # 79c sllv  a1, s6, a1
    0x3c088006,  # 7a0 lui   t0, 0x8006
    0x8fa90010,  # 7a4 lw    t1, 0x10(sp)
    0x8d03fb50,  # 7a8 lw    v1, -0x4b0(t0)
    0x01363004,  # 7ac sllv  a2, s6, t1
    0x8fa90018,  # 7b0 lw    t1, 0x18(sp)
    0x00c52825,  # 7b4 or    a1, a2, a1          mask of both voices
    0x00691821,  # 7b8 addu  v1, v1, t1
    0xac620014,  # 7bc sw    v0, 0x14(v1)        env partner data_addr
    0x8fa80014,  # 7c0 lw    t0, 0x14(sp)
    0x3c098006,  # 7c4 lui   t1, 0x8006
    0x2529fae0,  # 7c8 addiu t1, t1, -0x520
    0x01091821,  # 7cc addu  v1, t0, t1          partner channel
    0x24020200,  # 7d0 addiu v0, zero, 0x200
    0xae620014,  # 7d4 sw    v0, 0x14(s3)        ch.offset = 0x200
    0xac620014,  # 7d8 sw    v0, 0x14(v1)        partner.offset = 0x200
    0x24020005,  # 7dc addiu v0, zero, 5
    0xa2620005,  # 7e0 sb    v0, 5(s3)           ch.state = 5 before the call
    0xa0620005,  # 7e4 sb    v0, 5(v1)           partner.state = 5
    0xa4600010,  # 7e8 sh    zero, 0x10(v1)      partner.counter = 0
    0x0c00df45,  # 7ec jal   SpuStTransfer
    0xa6600010,  # 7f0 sh    zero, 0x10(s3)      ch.counter = 0 (delay slot)
    0x0800ae72,  # 7f4 j     0x8002b9c8
    0x00000000,  # 7f8 nop
]

SITES = [
    (0x8002b67c, ONE_CH_OLD, ONE_CH_NEW),
    (0x8002b794, TWO_CH_OLD, TWO_CH_NEW),
]

# Kouhen: same code relinked 0x178 higher; only absolute references differ.
KOUHEN_WORDS = {
    0x8d02fb50: 0x8d02fe58,  # lw v0, env pointer 0x8005fb50 -> 0x8005fe58
    0x8d03fb50: 0x8d03fe58,  # lw v1, env pointer
    0x0c00df45: 0x0c00dfae,  # jal SpuStTransfer 0x80037d14 -> 0x80037eb8
    0x2529fae0: 0x2529fde8,  # channel table 0x8005fae0 -> 0x8005fde8
    0x0800ae72: 0x0800aed0,  # j 0x8002b9c8 -> 0x8002bb40
}


def kouhen(words):
    return [KOUHEN_WORDS.get(w, w) for w in words]


DISCS = {
    'SLPM_866.38': SITES,
    'SLPM_866.39': [
        (0x8002b7f4, kouhen(ONE_CH_OLD), kouhen(ONE_CH_NEW)),
        (0x8002b90c, kouhen(TWO_CH_OLD), kouhen(TWO_CH_NEW)),
    ],
}


def find_exe(img, root_lba, root_len):
    for name, lba, size, isdir in cdlib.walk(img, root_lba, root_len):
        base = name.split(';')[0].lstrip('/').upper()
        if not isdir and base in DISCS:
            return base, lba, size
    raise SystemExit('none of %s found on the disc' % ', '.join(DISCS))


def branch_target(insn):
    if insn.mnemonic in ('j', 'jal') or insn.mnemonic.startswith('b'):
        last = insn.op_str.split(',')[-1].strip()
        if last.startswith('0x'):
            return int(last, 16)
    return None


def main():
    src, out = sys.argv[1], sys.argv[2]
    if src.lower().endswith('.cue'):
        line = [l for l in open(src, encoding='utf-8', errors='replace') if l.strip().upper().startswith('FILE')][0]
        src = os.path.join(os.path.dirname(src), line.split('"')[1])

    img, root_lba, root_len = cdlib.open_iso(src)
    exe_name, lba, size = find_exe(img, root_lba, root_len)
    exe = img.read(lba, size)
    assert exe[:8] == b'PS-X EXE', exe[:8]
    t_addr = struct.unpack_from('<I', exe, 0x18)[0]
    t_size = struct.unpack_from('<I', exe, 0x1c)[0]
    print('%s at LBA %d, t_addr 0x%08x, t_size 0x%x' % (exe_name, lba, t_addr, t_size))

    def foff(addr):
        return addr - t_addr + 0x800

    md = Cs(CS_ARCH_MIPS, CS_MODE_MIPS32 + CS_MODE_LITTLE_ENDIAN)
    md.skipdata = True
    code = exe[0x800:0x800 + t_size]
    insns = [(i.address, i.mnemonic, i.op_str, branch_target(i)) for i in md.disasm(code, t_addr)]

    recs = []
    for start, old, new in DISCS[exe_name]:
        assert len(old) == len(new)
        end = start + 4 * len(old)
        cur = list(struct.unpack_from('<%dI' % len(old), exe, foff(start)))
        if cur != old:
            for i, (c, o) in enumerate(zip(cur, old)):
                if c != o:
                    print('MISMATCH 0x%08x: disc %08x expected %08x' % (start + 4 * i, c, o))
            raise SystemExit('disc does not hold the expected code at 0x%08x; refusing' % start)
        inside = [x for x in insns if not (start <= x[0] < end) and x[3] is not None and start < x[3] < end]
        if inside:
            for a, m, o, _ in inside:
                print('BRANCH INTO PATCH 0x%08x: %s %s' % (a, m, o))
            raise SystemExit('something branches into 0x%08x..0x%08x; refusing' % (start, end))
        print('site 0x%08x..0x%08x: words match, no branch or jump targets its inside' % (start, end))

        new_bytes = struct.pack('<%dI' % len(new), *new)
        for i, insn in enumerate(md.disasm(new_bytes, start)):
            print('  %08x  %08x  %-6s %s' % (insn.address, new[i], insn.mnemonic, insn.op_str))
        pos = 0
        while pos < len(new_bytes):
            sec, within = divmod(foff(start) + pos, cdlib.USER)
            n = min(len(new_bytes) - pos, cdlib.USER - within)
            recs.append(((lba + sec) * cdlib.SECTOR + cdlib.HDR + within, new_bytes[pos:pos + n]))
            pos += n

    ppflib.encode(out, 'Cross Tantei %s voice PREPARE race fix' % exe_name, recs)
    assert ppflib.decode(out)['recs'] == recs, 'PPF read-back differs'
    print('wrote %s: %d record(s)' % (out, len(recs)))


if __name__ == '__main__':
    main()
