"""Verify a DD2 PPF by DISASSEMBLY, not by an emulator pre-screen.

Applies the PPF to the in-memory copy of the executable, then disassembles the
hook sites and every stub reachable from them, so a build's correctness is
established before a hardware cycle is spent on it.

Usage:  python3 dd2verify.py ../../ppf/SCUS-94350-psp-none.ppf
"""
import os, sys, struct
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import ppf as ppflib

TADDR, LBA = 0x80010000, 18306
SEC, RAWHDR, USER, EXEHDR = 2352, 24, 2048, 0x800
SCRATCH = os.environ.get('DD2_SCRATCH', os.path.join(HERE, '..'))


def img_to_va(off):
    """Track-image byte offset -> guest virtual address, or None if not user data."""
    blk, r = divmod(off, SEC)
    if r < RAWHDR or r >= RAWHDR + USER:
        return None
    fo = (blk - LBA) * USER + (r - RAWHDR)
    return TADDR + fo - EXEHDR


REGS = ['zero', 'at', 'v0', 'v1', 'a0', 'a1', 'a2', 'a3',
        't0', 't1', 't2', 't3', 't4', 't5', 't6', 't7',
        's0', 's1', 's2', 's3', 's4', 's5', 's6', 's7',
        't8', 't9', 'k0', 'k1', 'gp', 'sp', 'fp', 'ra']
R = lambda n: '$' + REGS[n]


def dis(w, pc):
    op, rs, rt, rd, sa, fn = w >> 26, (w >> 21) & 31, (w >> 16) & 31, \
        (w >> 11) & 31, (w >> 6) & 31, w & 63
    imm = w & 0xFFFF
    simm = imm - 0x10000 if imm & 0x8000 else imm
    tgt = (pc + 4) & 0xF0000000 | (w & 0x3FFFFFF) << 2
    if w == 0:
        return 'nop'
    if op == 0:
        if fn == 0x00: return f'sll   {R(rd)}, {R(rt)}, {sa}'
        if fn == 0x02: return f'srl   {R(rd)}, {R(rt)}, {sa}'
        if fn == 0x03: return f'sra   {R(rd)}, {R(rt)}, {sa}'
        if fn == 0x08: return f'jr    {R(rs)}'
        if fn == 0x09: return f'jalr  {R(rd)}, {R(rs)}'
        if fn == 0x21: return f'addu  {R(rd)}, {R(rs)}, {R(rt)}'
        if fn == 0x23: return f'subu  {R(rd)}, {R(rs)}, {R(rt)}'
        if fn == 0x24: return f'and   {R(rd)}, {R(rs)}, {R(rt)}'
        if fn == 0x25: return f'or    {R(rd)}, {R(rs)}, {R(rt)}'
        if fn == 0x27: return f'nor   {R(rd)}, {R(rs)}, {R(rt)}'
        if fn == 0x2a: return f'slt   {R(rd)}, {R(rs)}, {R(rt)}'
        if fn == 0x2b: return f'sltu  {R(rd)}, {R(rs)}, {R(rt)}'
        return f'.word {w:#010x}   ; SPECIAL fn={fn:#x}'
    NAMES = {0x08: 'addi', 0x09: 'addiu', 0x0a: 'slti', 0x0b: 'sltiu',
             0x0c: 'andi', 0x0d: 'ori', 0x0e: 'xori'}
    if op in NAMES:
        return f'{NAMES[op]:<5} {R(rt)}, {R(rs)}, {simm:#x}'
    if op == 0x0f: return f'lui   {R(rt)}, {imm:#x}'
    LS = {0x20: 'lb', 0x21: 'lh', 0x23: 'lw', 0x24: 'lbu', 0x25: 'lhu',
          0x28: 'sb', 0x29: 'sh', 0x2b: 'sw'}
    if op in LS:
        return f'{LS[op]:<5} {R(rt)}, {simm:#x}({R(rs)})'
    if op == 0x02: return f'j     {tgt:#010x}'
    if op == 0x03: return f'jal   {tgt:#010x}'
    if op == 0x04: return f'beq   {R(rs)}, {R(rt)}, {pc + 4 + simm*4:#010x}'
    if op == 0x05: return f'bne   {R(rs)}, {R(rt)}, {pc + 4 + simm*4:#010x}'
    if op == 0x06: return f'blez  {R(rs)}, {pc + 4 + simm*4:#010x}'
    if op == 0x07: return f'bgtz  {R(rs)}, {pc + 4 + simm*4:#010x}'
    if op == 0x01: return f'bcond {R(rs)}, {pc + 4 + simm*4:#010x}'
    if op == 0x12: return f'cop2  {w & 0x1FFFFFF:#x}'
    return f'.word {w:#010x}'


def main(path):
    img = bytearray(open(os.path.join(SCRATCH, 'DD2_EXE.bin'), 'rb').read())
    orig = bytes(img)
    p = ppflib.decode(path)
    print(f'{path}\n  desc "{p["desc"].strip()}"  {len(p["recs"])} records')
    patched = {}                                   # va -> new word
    for off, data in p['recs']:
        for k, b in enumerate(data):
            va = img_to_va(off + k)
            assert va is not None, f'record at {off + k:#x} is not user data'
            fo = va - TADDR + EXEHDR
            img[fo] = b
    # collect every word that differs
    for fo in range(0, len(img), 4):
        if img[fo:fo+4] != orig[fo:fo+4]:
            patched[TADDR + fo - EXEHDR] = struct.unpack_from('<I', img, fo)[0]
    words = sorted(patched)
    print(f'  {len(words)} words changed, '
          f'{words[0]:#010x}..{words[-1]:#010x}')

    def word(va):
        return struct.unpack_from('<I', img, va - TADDR + EXEHDR)[0]

    # print each contiguous run
    runs = []
    for va in words:
        if runs and runs[-1][-1] + 4 == va:
            runs[-1].append(va)
        else:
            runs.append([va])
    for run in runs:
        lo, hi = run[0], run[-1]
        print(f'\n=== {lo:#010x}..{hi + 4:#010x}  ({len(run)} words) ===')
        for va in run:
            w = word(va)
            o = struct.unpack_from('<I', orig, va - TADDR + EXEHDR)[0]
            print(f'  {va:#010x}  {w:08x}  {dis(w, va):<40}'
                  f' ; was {dis(o, va)}')


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else
         os.path.join(HERE, '..', '..', 'ppf', 'SCUS-94350-psp-none.ppf'))
