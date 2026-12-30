#!/usr/bin/env python3
"""World Cup 98: commentary cuts off after about a second under POPS.

    mkppf_wc98_ringfix.py DISC.bin OUT.ppf

Same engine and same bug as Need for Speed III (nfs3fix11.py).  Commentary
(ZPBP.STR) streams through an ADPCM ring in SPU RAM.  The driver stamps Loop
Start on the ring's first block and Loop End on its last, and never sets the
voice's loop address (its SpuSetVoiceAttr mask is 0xff93, no LSAX): it relies on
the SPU to latch the loop address from the Loop Start flag.  POPS does not, so
the voice plays the ring once and then loops silence.

The fix hooks the KON write in SpuSetKey: every voice keyed on whose start
address lies inside the ring gets loop address = start address.  Other voices
are untouched.  The stub replaces SpuPitch2Note, which nothing on the disc
references; SpuSetKey is a C leaf function, so it may use $t1-$t6 freely.

A second fix, in F98WC_FE.BIN (the menus), stops an intermittent hang on the team
line-up screen.  Before a match the menus switch off their timer interrupt and then
load f98wc_bl.bin.  That load waits for a CD tick run by a small scheduler, and the
scheduler skips its run if the clock has not moved since the last one.  With the
clock off, the load only gets through if a timer interrupt landed between the last
run and the switch-off.  The fix removes the skip.  The tick is the only job the
menus register, and it has no interval, so nothing else changes.

Everything is located by instruction pattern in F98WC_BE.BIN (the match overlay)
and the patched code is run in a small simulator before the PPF is written.
"""
import os, struct, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ppf

RAW, HDR, USR = 2352, 24, 2048
t1, t2, t3, t4, t5, t6 = 9, 10, 11, 12, 13, 14
v1, a1 = 3, 5
I = lambda op, rs, rt, im: op << 26 | rs << 21 | rt << 16 | im & 0xffff
R = lambda rs, rt, rd, sh, fn: rs << 21 | rt << 16 | rd << 11 | sh << 6 | fn
J = lambda a: 0x08000000 | (a >> 2) & 0x3ffffff


def files(f):
    def rd(lba, n):
        f.seek(lba * RAW)
        b = f.read((n + USR - 1) // USR * RAW)
        return b''.join(b[i + HDR:i + HDR + USR] for i in range(0, len(b), RAW))[:n]
    pvd = rd(16, USR)
    root = rd(*struct.unpack_from('<I4xI', pvd, 158))
    o, out = 0, {}
    while o < len(root):
        n = root[o]
        if not n:
            o = (o // USR + 1) * USR
            continue
        name = root[o + 33:o + 33 + root[o + 32]].decode('latin-1').split(';')[0]
        out[name] = struct.unpack_from('<I4xI', root, o + 2)
        o += n
    return out, rd


def find(w, pat):
    """indexes where the (value, mask) pattern matches"""
    return [i for i in range(len(w) - len(pat))
            if all(w[i + k] & m == v for k, (v, m) in enumerate(pat))]


def one(name, hits):
    if len(hits) != 1:
        sys.exit('%s: %d matches, need 1' % (name, len(hits)))
    return hits[0]


def simulate(stub, base_va, mem, regs, stop):
    """Runs the stub; mem maps address -> halfword.  Returns the stores."""
    r, pc, npc, st = dict(regs), base_va, base_va + 4, []
    g = lambda n: r.get(n, 0xdead0000 | n) if n else 0
    pend = None
    for _ in range(2000):
        if pc == stop:
            return st
        x = stub[(pc - base_va) // 4]
        op, rs, rt, rd = x >> 26, x >> 21 & 31, x >> 16 & 31, x >> 11 & 31
        im = (x & 0xffff) - (x << 1 & 0x10000)
        nxt, load = npc + 4, None
        used = {rs, rt} if op in (0, 4, 5, 0x29) else {rs}
        assert not (pend and pend[0] in used), 'load delay at %08x' % pc
        out = None
        if op == 0:
            fn, sh = x & 63, x >> 6 & 31
            out = {0: g(rt) << sh, 2: g(rt) >> sh, 0x21: g(rs) + g(rt),
                   0x23: g(rs) - g(rt), 0x2b: int(g(rs) < g(rt))}[fn], rd
        elif op == 2:
            nxt = pc & 0xf0000000 | (x & 0x3ffffff) << 2
        elif op in (4, 5):
            if (g(rs) == g(rt)) == (op == 4):
                nxt = pc + 4 + im * 4
        elif op == 1 and rt == 0:
            if g(rs) & 0x80000000:
                nxt = pc + 4 + im * 4
        elif op == 9:
            out = g(rs) + im, rt
        elif op == 0xc:
            out = g(rs) & x & 0xffff, rt
        elif op == 0xf:
            out = (x & 0xffff) << 16, rt
        elif op in (0x23, 0x25, 0x21):
            a = g(rs) + im & 0xffffffff
            load = (rt, mem[a] | (mem[a + 2] << 16 if op == 0x23 else 0))
        elif op == 0x29:
            st.append((g(rs) + im & 0xffffffff, g(rt) & 0xffff))
        else:
            raise SystemExit('simulator: unknown op %08x' % x)
        if pend:
            r[pend[0]] = pend[1]
        pend = load
        if out and out[1]:
            r[out[1]] = out[0] & 0xffffffff
        pc, npc = npc, nxt
    raise SystemExit('stub does not terminate')


def main(disc, dest):
    f = open(disc, 'rb')
    fs, rd = files(f)
    lba, size = fs['F98WC_BE.BIN']
    be = rd(lba, size)
    w = struct.unpack('<%dI' % (size // 4), be[:size // 4 * 4])
    X = lambda v: (v, 0xffffffff)
    # Europe/France/Germany/Italy/Spain: sh a2,0x188(v1); sh a3,0x18a(v1); j X; nop
    # Japan (newer libspu):              sh a1,0x188(v1); j X; sh a2,0x18a(v1)
    west = find(w, [X(0xa4660188), X(0xa467018a), (0x08000000, 0xfc000000), X(0)])
    japan = find(w, [X(0xa4650188), (0x08000000, 0xfc000000), X(0xa466018a)])
    kon = one('KON write', west + japan)
    kon_lo, kon_hi, jump, dist = ((w[kon], w[kon + 1], w[kon + 2], 0xec) if west else
                                  (w[kon], w[kon + 2], w[kon + 1], 0xd4))
    ret = 0x80000000 | (jump & 0x3ffffff) << 2
    # X is "lui at; sw v0,..(at); jr ra", dist bytes on; v0 is live across the hook
    assert w[kon + dist // 4 + 2] == 0x03e00008
    base = ret - (kon * 4 + dist)
    # buffer-retire ISR: lui/addiu a2,&ring; lw a0,0(a2); lui/lhu v1,slots; ...
    isr = one('ring ISR', find(w, [(0x3c060000, 0xffff0000), (0x24c60000, 0xffff0000), X(0x8cc40000),
                                   (0x3c030000, 0xffff0000), (0x94630000, 0xffff0000),
                                   X(0x00441023), X(0x2442000f), X(0x00022a82)]))
    ring_hi, ring_lo, sl_hi, sl_lo = (w[isr + k] & 0xffff for k in (0, 1, 3, 4))
    s16 = lambda v: v - (v << 1 & 0x10000)
    ring, slots = (ring_hi << 16) + s16(ring_lo), (sl_hi << 16) + s16(sl_lo)
    # SpuPitch2Note: move t8,a0; move a0,a2; nor a2,zero,a2; move v1,zero; li t2,15
    # Japan: andi v0,a2,0xffff; sltiu v0,v0,0x4000; bnez v0; move t3,zero; li a2,0x3fff
    dead = one('SpuPitch2Note',
               find(w, [X(0x0080c021), X(0x00c02021), X(0x00063027), X(0x00001821), X(0x240a000f)]) +
               find(w, [X(0x30c2ffff), X(0x2c424000), (0x14400000, 0xffff0000), X(0x00005821), X(0x24063fff)]))
    dva, room = base + dead * 4, w.index(0x03e00008, dead) + 2 - dead
    for n, (l, s) in fs.items():
        if not n.startswith(('F98WC', 'SL')):
            continue
        d = rd(l, s)
        for a in range(dva, dva + room * 4, 4):
            for enc in (0x0c000000 | a >> 2 & 0x3ffffff, a):
                # the overlays are flat images, so only aligned words count; a CPE's chunks are not aligned
                key, at = struct.pack('<I', enc), -1
                while (at := d.find(key, at + 1)) >= 0:
                    if n.endswith('.CPE') or at % 4 == 0:
                        sys.exit('%s refers to %08x: stub area is not dead' % (n, a))

    c = [I(0x0f, 0, t2, ring_hi), I(0x23, t2, t2, ring_lo),     # t2 = ring base (bytes)
         I(0x0f, 0, t6, sl_hi), I(0x21, t6, t6, sl_lo)]         # t6 = slots per channel
    c += [I(1, t2, 0, 0),                                       # no ring yet (-1): skip
          R(0, t6, t6, 11, 0),                                  # t6 = ring size
          R(a1, 0, t1, 0, 0x21), R(v1, 0, t3, 0, 0x21)]         # t1 = voices, t3 = SPU regs
    skip_at = 4
    loop = len(c)
    c += [I(0x0c, t1, t4, 1), I(4, t4, 0, 0), I(0x25, t3, t5, 6), 0,
          R(0, t5, t4, 3, 0), R(t4, t2, t4, 0, 0x23), R(t4, t6, t4, 0, 0x2b),
          I(4, t4, 0, 0), 0, I(0x29, t3, t5, 14)]
    nxt = len(c)
    c += [R(0, t1, t1, 1, 2), I(5, t1, 0, loop - (nxt + 2)), I(9, t3, t3, 16)]
    done = len(c)
    c += [kon_lo, kon_hi, J(ret), 0]
    c[skip_at] |= done - skip_at - 1
    c[loop + 1] |= nxt - loop - 2
    c[loop + 7] |= nxt - loop - 8
    assert len(c) <= room, (len(c), room)

    # ring at 0x5000, 8 KB (4 slots): both channels, an effect either side, no key-on
    SPU, sv = 0x1f801c00, {}
    starts = {1: 0x4ff8, 2: 0x5000, 3: 0x6000, 4: 0x7000, 5: 0x5000}
    for v in range(24):
        sv[SPU + v * 16 + 6] = starts.get(v, 0x1010) >> 3
    for rb, want in ((0x5000, [2, 3]), (0xffffffff, [])):
        mem = dict(sv)
        mem.update({ring: rb & 0xffff, ring + 2: rb >> 16, slots: 4})
        keys = 0x80001e & ~(1 << 5)
        st = simulate(c, dva, mem, {v1: SPU, a1: keys, 6: keys if west else keys >> 16, 7: keys >> 16}, ret)
        exp = [(SPU + v * 16 + 14, starts[v] >> 3) for v in want]
        exp += [(SPU + 0x188, keys & 0xffff), (SPU + 0x18a, keys >> 16)]
        assert st == exp, (st, exp)

    recs = []
    def put(idx, words, lba=lba):
        for k, x in enumerate(words):
            o = (idx + k) * 4
            recs.append(((lba + o // USR) * RAW + HDR + o % USR, struct.pack('<I', x)))
    put(kon, [J(dva), 0])
    put(dead, c)

    # menu scheduler: beq last,clock,out -> nop (its delay slot, sw s0, runs either way)
    felba, fesize = fs['F98WC_FE.BIN']
    fe = rd(felba, fesize)
    fw = struct.unpack('<%dI' % (fesize // 4), fe[:fesize // 4 * 4])
    H = lambda v: (v, 0xffff0000)
    sched = one('menu scheduler', find(fw, [
        H(0x3c030000), H(0x8c630000), H(0x3c020000), H(0x8c420000), X(0x27bdffd0), X(0xafb40020), X(0x0080a021),
        X(0xafb3001c), X(0x00009821), X(0xafbf002c), X(0xafb60028), X(0xafb50024), X(0xafb20018), X(0xafb10014),
        H(0x10620000), X(0xafb00010)]))
    # the table insert is 0x144 bytes before it; every caller must pass the CD tick
    insert, jobs = base + sched * 4 - 0x144, set()
    tick = base + 4 * one('CD tick', find(fw, [H(0x8f820000), X(0x27bdffe8), X(0xafbf0010), H(0xaf800000), H(0x10400000)]))
    for i, x in enumerate(fw):
        if x == 0x0c000000 | insert >> 2 & 0x3ffffff:
            k = max(j for j in range(i - 14, i) if fw[j] >> 16 == 0x2484)
            hi = max(j for j in range(k - 14, k) if fw[j] >> 16 == 0x3c04)
            jobs.add(((fw[hi] & 0xffff) << 16) + s16(fw[k] & 0xffff))
    assert jobs == {tick}, [hex(j) for j in jobs]
    put(sched + 14, [0], felba)
    merged = []
    for a, b in recs:
        if merged and merged[-1][0] + len(merged[-1][1]) == a:
            merged[-1] = (merged[-1][0], merged[-1][1] + b)
        else:
            merged.append((a, b))
    ppf.encode(dest, 'World Cup 98: commentary and match start hang', merged)
    print('menu scheduler %08x  CD tick %08x' % (base + sched * 4 + 56, tick))
    print('base %08x  KON %08x  ring %08x  slots %08x  stub %08x (%d of %d words)  %d records -> %s' %
          (base, base + kon * 4, ring, slots, dva, len(c), room, len(merged), dest))


if __name__ == '__main__':
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])
