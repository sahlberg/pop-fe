import struct, sys, collections
import os; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dd2verify import dis
TADDR = 0x80010000
def va(i): return TADDR + 4 * i

def load(exe):
    """Point the planner at a PS-X EXE image (header included)."""
    global W, n, TADDR, targets
    assert exe[:8] == b'PS-X EXE', 'not a PS-X EXE'
    TADDR = struct.unpack_from('<I', exe, 0x18)[0]
    n = (len(exe) - 0x800) // 4
    W = [struct.unpack_from('<I', exe, 0x800 + 4 * i)[0] for i in range(n)]
    targets = set()
    for i, x in enumerate(W):
        o = x >> 26
        if o in (1, 4, 5, 6, 7): targets.add(i + 1 + (((x & 0xffff) ^ 0x8000) - 0x8000))
        if o in (2, 3): targets.add(((((x & 0x3ffffff) << 2) | (TADDR & 0xf0000000)) - TADDR) >> 2)
op=lambda x:x>>26; rs=lambda x:(x>>21)&31; rt=lambda x:(x>>16)&31
LOADS={0x20,0x21,0x23,0x24,0x25,0x22,0x26}; STORES={0x28,0x29,0x2b,0x2a,0x2e}
def regs(x):
    o=x>>26; s=rs(x); t=rt(x); d=(x>>11)&31; fn=x&63
    if o==0:
        if fn in (0,2,3): return {t},{d}
        if fn in (4,6,7): return {s,t},{d}
        if fn==8: return {s},set()
        if fn==9: return {s},{d}
        if fn in (0x10,0x12): return set(),{d}
        if fn in (0x11,0x13): return {s},set()
        if fn in (0x18,0x19,0x1a,0x1b): return {s,t},set()
        if fn in (0xc,0xd): return set(),set()
        return {s,t},{d}
    if o==2: return set(),set()
    if o==3: return set(),{31}
    if o in (4,5): return {s,t},set()
    if o in (1,6,7): return {s},set()
    if o in (8,9,10,11,12,13,14): return {s},{t}
    if o==15: return set(),{t}
    if o in LOADS: return ({s,t} if o in (0x22,0x26) else {s}),{t}
    if o in STORES: return {s,t},set()
    if o in (0x10,0x12):                   # COP0/COP2 moves: mf/cf write rt, mt/ct read rt
        if s in (0,2): return set(),{t}
        if s in (4,6): return {t},set()
        return set(),set()                 # cop ops / rfe
    if o in (0x32,0x3a): return {s},set()  # lwc2/swc2
    return None
def is_cti(x):
    o=x>>26
    return o in (1,2,3,4,5,6,7) or (o==0 and (x&63) in (8,9,0xc,0xd))

load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'TRILOGY_EXE.bin'), 'rb').read())

def walk_at(a, seen, reg=1):
    """'ok' if `reg` is written before any read on every path from a.

    For $at (reg 1) a `jr` ends the path as dead and a `jalr` callee is not
    followed: the assembler temporary carries nothing across a call or return.
    Any other register gets no such assumption: jr/jalr fail the proof."""
    for _ in range(400):
        if a in seen: return 'ok'
        seen.add(a)
        k = (a - TADDR) // 4
        if not 0 <= k < n - 1: return f'leaves image at {a:08x}'
        x = W[k]; rr = regs(x)
        if rr is None: return f'unknown insn at {a:08x}'
        if reg != 1 and x >> 26 == 0 and (x & 63) in (0xc, 0xd): return f'syscall/break at {a:08x}'
        if reg in rr[0]: return f'READ at {a:08x} {dis(x, a)}'
        o = x >> 26
        ds = W[k + 1]; r2 = regs(ds)
        if o == 0 and (x & 63) == 8:
            if reg != 1: return f'jr at {a:08x}'
            return f'READ in ds {a+4:08x}' if r2 and reg in r2[0] else 'ok'
        if reg in rr[1]: return 'ok'
        if o == 3 or (o == 0 and (x & 63) == 9) or o == 2 or o in (1, 4, 5, 6, 7):
            if r2 and reg in r2[0]: return f'READ in ds {a+4:08x}'
            if r2 and reg in r2[1]: return 'ok'
        if o == 0 and (x & 63) == 9 and reg != 1: return f'jalr at {a:08x}'
        if o == 3 or (o == 0 and (x & 63) == 9):
            if o == 3:
                res = walk_at((TADDR & 0xf0000000) | ((x & 0x3ffffff) << 2), seen, reg)
                if res != 'ok': return res
            a += 8; continue
        if o == 2: a = (TADDR & 0xf0000000) | ((x & 0x3ffffff) << 2); continue
        if o in (1, 4, 5, 6, 7):
            t = a + 4 + (((x & 0xffff) ^ 0x8000) - 0x8000) * 4
            if (o == 4 and rs(x) == rt(x)) or (o == 1 and rs(x) == 0 and rt(x) == 1):
                a = t; continue
            res = walk_at(t, seen, reg)
            if res != 'ok': return res
            a += 8; continue
        a += 4
    return 'limit'


def plan():
    """POPS mis-executes `lwl r; lwr r; nop; LOAD r,off(r)` (dest == base after a
    one-nop gap; measured on SLUS-00330 2026-12-09).  Returns {va: [words]} for
    in-place patches and a list of sites left alone with the reason."""
    out, skipped = {}, []
    for i in range(1, n - 6):
        a, b, c, d = W[i], W[i+1], W[i+2], W[i+3]
        if not ({op(a), op(b)} == {0x22, 0x26} and rt(a) == rt(b) and c == 0
                and op(d) in LOADS and rs(d) == rt(a) and rt(d) == rt(a)):
            continue
        r = rt(a)
        inside = any(t in targets for t in (i+1, i+2, i+3))
        nx = W[i+4]; rr = regs(nx)
        if (not inside and rs(a) != 1 and rs(b) != 1 and rr is not None
                and r not in rr[0] and walk_at(va(i+4), set()) == 'ok'):
            # rename: the pointer goes to $at, the load keeps its destination
            out[va(i)] = [(a & ~(31 << 16)) | (1 << 16), (b & ~(31 << 16)) | (1 << 16), 0,
                          (d & ~(31 << 21)) | (1 << 21)]
            continue
        # reorder: hoist an independent `ori $at,$zero,K` from i+5 into the nop
        h = W[i+5]
        if (W[i+4] == 0 and op(h) == 0x0d and rs(h) == 0 and rt(h) == 1
                and not any(t in targets for t in (i+3, i+4, i+5))
                and rs(d) != 1):
            out[va(i+2)] = [h, d, 0, 0]
            continue
        # hoist: move the independent instruction after the load into the nop.
        # This is the hardware-tested B-REORDER sequence (run 2026-12-09 at
        # 0x8004df54: `lh ra,0x4a(t7)` moved into the nop cured that site).
        h = W[i+4]; hr = regs(h)
        if (hr is not None and h != 0 and not is_cti(h)
                and (op(h) == 0 and (h & 63) not in (0xc, 0xd) or 8 <= op(h) <= 15 or op(h) in LOADS)
                and r not in hr[0] and r not in hr[1]
                and not any(t in targets for t in (i+3, i+4))
                and not (op(h) in LOADS and hr[1] & (regs(W[i+5]) or ({31},))[0] - {0})):
            out[va(i+2)] = [h, d, 0]
            continue
        # far hoist: an ALU/immediate instruction from i+5..i+12, independent of
        # everything it moves past (no branch targets, jumps or memory between
        # that it could affect; reads nothing written and writes nothing
        # touched in between), moved into the nop; its old slot becomes a nop.
        for k in range(i + 5, min(i + 13, n - 1)):
            h = W[k]; hr = regs(h)
            mid = W[i+3:k]
            if any(t in targets for t in range(i+3, k+1)) or any(is_cti(y) for y in mid) or is_cti(W[k-1]):
                break
            if (hr is None or h == 0 or is_cti(h) or not (op(h) == 0 and (h & 63) not in (0xc, 0xd, 0x10, 0x12)
                                                      or 8 <= op(h) <= 15)):
                continue
            mr = [regs(y) for y in mid]
            if any(m is None for m in mr): break
            touched = set().union(*[m[0] | m[1] for m in mr])
            written = set().union(*[m[1] for m in mr])
            if r in hr[0] or r in hr[1] or hr[0] & written or hr[1] & touched or 0 in hr[1]:
                continue
            out[va(i+2)] = [h, d] + W[i+4:k] + [0]
            break
        if va(i+2) in out:
            continue
        # rename to another register, proven dead without crossing a jr/jalr
        if not inside:
            for x in (2, 3, 8, 9, 10, 11, 12, 13, 14, 15, 24, 25, 4, 5, 6, 7):
                if x in (r, rs(a), rs(b)) or (rr is not None and x in rr[0]):
                    continue
                if walk_at(va(i+4), set(), x) == 'ok':
                    out[va(i)] = [(a & ~(31 << 16)) | (x << 16), (b & ~(31 << 16)) | (x << 16), 0,
                                  (d & ~(31 << 21)) | (x << 21)]
                    break
            else:
                skipped.append((va(i), 'no safe in-place transform'))
            continue
        skipped.append((va(i), 'no safe in-place transform'))
    return out, skipped


if __name__ == '__main__':
    out, skipped = plan()
    for k in sorted(out): print(f'{k:08x}: ' + ' '.join(dis(w, k + 4*j) for j, w in enumerate(out[k])))
    print(len(out), 'patched,', len(skipped), 'skipped', skipped)
