"""Does the game ever execute from, or DMA into, the scratchpad?"""
import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
DECRYPTED = _os.path.join(HERE, '..', 'decrypted')
EXE = _os.environ.get('PM_EXE', _os.path.join(HERE, '..', 'SLUS_008.84'))
_sys.path.insert(0, HERE)
import struct

EXE = EXE
HDR = 0x800
# read the load address from the PS-EXE header -- it is NOT always 0x80010000
# (Mortal Kombat Trilogy loads at 0x80100000, and a hardcoded TADDR reports
# every address 0xF0000 out)
TADDR = struct.unpack_from("<I", open(EXE, "rb").read(), 0x18)[0]
REGS = ['zero', 'at', 'v0', 'v1', 'a0', 'a1', 'a2', 'a3', 't0', 't1', 't2', 't3',
        't4', 't5', 't6', 't7', 's0', 's1', 's2', 's3', 's4', 's5', 's6', 's7',
        't8', 't9', 'k0', 'k1', 'gp', 'sp', 'fp', 'ra']

code = open(EXE, 'rb').read()[HDR:]
n = len(code) // 4
w = struct.unpack(f'<{n}I', code[:n * 4])

TEXT_END = TADDR + 0x76800

# 1. indirect jumps: jr rs (rs != ra), jalr
print('=== indirect jumps (jr rs where rs != $ra, and jalr) ===')
ind = []
for i, x in enumerate(w):
    if (x >> 26) != 0:
        continue
    f = x & 0x3f
    rs = (x >> 21) & 0x1f
    if f == 0x08 and rs != 31:
        ind.append((TADDR + i * 4, 'jr', rs))
    elif f == 0x09:
        ind.append((TADDR + i * 4, 'jalr', rs))
print(f'  {len(ind)} indirect jumps total')

# For each, walk back up to 24 instrs to see if rs was built from 0x1f80
def built_from_spad(idx, reg, depth=24):
    for k in range(idx - 1, max(0, idx - depth), -1):
        x = w[k]
        op = x >> 26
        # writes to reg?
        if op == 0x0f and ((x >> 16) & 0x1f) == reg:      # lui reg, imm
            return (x & 0xffff) in (0x1f80, 0x9f80)
        if op in (0x09, 0x0d) and ((x >> 16) & 0x1f) == reg:  # addiu/ori reg, rs, imm
            return built_from_spad(k, (x >> 21) & 0x1f, depth - (idx - k))
        if op == 0 and ((x >> 11) & 0x1f) == reg and (x & 0x3f) in (0x20, 0x21, 0x25):
            return (built_from_spad(k, (x >> 21) & 0x1f, depth - (idx - k)) or
                    built_from_spad(k, (x >> 16) & 0x1f, depth - (idx - k)))
        if op in (0x23, 0x24, 0x25, 0x20, 0x21) and ((x >> 16) & 0x1f) == reg:
            return False    # loaded from memory - unknown
    return False

hits = [(a, m, r) for a, m, r in ind if built_from_spad((a - TADDR) // 4, r)]
print(f'  indirect jumps whose target register was built from 0x1F80/0x9F80: {len(hits)}')
for a, m, r in hits:
    print(f'    {a:08x}: {m} ${REGS[r]}')

# 2. DMA to scratchpad: the game writing 0x1f8003xx to DMA MADR, or DMA chain in spad
print()
print('=== stores of a scratchpad *constant* into memory (pointer publication) ===')
cnt = 0
for i, x in enumerate(w):
    if (x >> 26) == 0x0f and (x & 0xffff) == 0x1f80:
        rt = (x >> 16) & 0x1f
        # look ahead for sw rt, off(base)
        for j in range(i + 1, min(i + 8, n)):
            y = w[j]
            if (y >> 26) == 0x2b and ((y >> 16) & 0x1f) == rt:
                cnt += 1
                break
print(f'  {cnt} sites store a scratchpad-derived value to memory')

# 3. Does anything branch/jump INTO the range 0x1F800000? (j target is within same 256MB)
print()
print('=== j / jal targets outside the text segment ===')
odd = set()
for i, x in enumerate(w):
    op = x >> 26
    if op in (2, 3):
        tgt = ((TADDR + i * 4 + 4) & 0xf0000000) | ((x & 0x3ffffff) << 2)
        if not (TADDR <= tgt < TEXT_END):
            odd.add(tgt)
print(f'  {len(odd)} distinct out-of-text j/jal targets')
for t in sorted(odd)[:40]:
    print(f'    {t:08x}')
