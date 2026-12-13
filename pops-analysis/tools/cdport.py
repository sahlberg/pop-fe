"""Port the SLUS-00884 CD-DMA chunking fix to any Phantom Menace release.

Background: POPS copies into guest RAM through a routine that switches between
two implementations at a 4096-byte boundary, and the large-copy path mishandles
cache coherency on real PSP silicon (see ../README.md). The fix is to chunk the
game's device->RAM DMA so every copy stays under that threshold, and to wait
(bounded) for each piece. A pslog run later saw no kick above 512 words, so the
synchronous wait may be what actually helps; the fix works either way.

`mkppf_cdchunk.py` hardcodes the USA rev 1.1 addresses. This finds them instead,
so the same fix can be built for every regional release:

  * locate the boot EXE from SYSTEM.CNF and read its LBA (PPF offsets need it)
  * find the DMA ch3 pointer words (0x1F8010B0/B4/B8) in the data segment
  * follow lui/lw pairs to find which register holds each pointer, then find the
    stores through them -- that names the CHCR kick sites and, from the MADR and
    BCR stores just before, which registers carry the destination and the word
    count
  * verify those two registers are still live at the kick
  * prove which scratch registers are dead where each hook rejoins the game
  * put one shared stub over a run of strings nothing references (read-only
    data: the game never writes there, so the stub can't be overwritten)
  * carry any existing Vita PPF records through verbatim

Earlier versions put the stub in "the largest zero hole that no instruction
references". In these EXEs every zero run is a zero-initialised buffer, and a
sign-extension bug let the scan miss `lui+ori` references: the stub landed on
a list the game writes at run time (pop-fe issue #313).

    python3 cdport.py <dir|cue>                     # analyse only
    python3 cdport.py <dir|cue> --out X.ppf [--vita V.ppf] [--chunk 512]
"""
import os, sys, struct, glob

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import cdlib
import ppf as ppflib

SECTOR, RAWHDR, USER, EXEHDR = 2352, 24, 2048, 0x800
MADR, BCR, CHCR = 0x1F8010B0, 0x1F8010B4, 0x1F8010B8
KIND = {MADR: 'MADR', BCR: 'BCR', CHCR: 'CHCR'}

zero, sp = 0, 29
def u16(x): return x & 0xFFFF
def sx(v):  return v - 0x10000 if v & 0x8000 else v
def LUI(rt,i):      return 0x3C000000|(rt<<16)|u16(i)
def ORI(rt,rs,i):   return 0x34000000|(rs<<21)|(rt<<16)|u16(i)
def ANDI(rt,rs,i):  return 0x30000000|(rs<<21)|(rt<<16)|u16(i)
def ADDIU(rt,rs,i): return 0x24000000|(rs<<21)|(rt<<16)|u16(i)
def LW(rt,o,rs):    return 0x8C000000|(rs<<21)|(rt<<16)|u16(o)
def SW(rt,o,rs):    return 0xAC000000|(rs<<21)|(rt<<16)|u16(o)
def OR(rd,rs,rt):   return (rs<<21)|(rt<<16)|(rd<<11)|0x25
def AND(rd,rs,rt):  return (rs<<21)|(rt<<16)|(rd<<11)|0x24
def ADDU(rd,rs,rt): return (rs<<21)|(rt<<16)|(rd<<11)|0x21
def SUBU(rd,rs,rt): return (rs<<21)|(rt<<16)|(rd<<11)|0x23
def SLTU(rd,rs,rt): return (rs<<21)|(rt<<16)|(rd<<11)|0x2B
def SLL(rd,rt,sa):  return (rt<<16)|(rd<<11)|((sa&31)<<6)
def J(t):           return 0x08000000|((t&0x0FFFFFFF)>>2)
def JR(rs):         return (rs<<21)|0x08
def BEQ(rs,rt,c,t): return 0x10000000|(rs<<21)|(rt<<16)|u16((t-(c+4))>>2)
def BNE(rs,rt,c,t): return 0x14000000|(rs<<21)|(rt<<16)|u16((t-(c+4))>>2)
NOP = 0


# ----------------------------------------------------------------- disc
def find_bin(path):
    if os.path.isdir(path):
        c = glob.glob(os.path.join(glob.escape(path), '*.bin'))
        if not c: raise SystemExit(f'no .bin in {path}')
        return max(c, key=os.path.getsize)
    if path.lower().endswith('.cue'):
        for line in open(path, encoding='latin-1'):
            if line.strip().upper().startswith('FILE'):
                name = line.split('"')[1]
                return os.path.join(os.path.dirname(path), name)
    return path


class Disc:
    def __init__(self, path):
        self.bin = find_bin(path)
        img, rl, rlen = cdlib.open_iso(self.bin)
        files = {p: (lba, sz) for p, lba, sz, d in cdlib.walk(img, rl, rlen) if not d}
        cnf_lba, cnf_sz = files['/SYSTEM.CNF']
        cnf = img.read(cnf_lba, cnf_sz).decode('latin-1')
        boot = [l for l in cnf.splitlines() if 'BOOT' in l.upper()][0]
        name = boot.split('cdrom')[1].lstrip(':\\').split(';')[0].strip()
        self.exe_name = '/' + name
        self.exe_lba, self.exe_size = files[self.exe_name]
        self.data = img.read(self.exe_lba, self.exe_size)
        self.disc_id = name.replace('_', '-').replace('.', '', 1)
        (self.pc0, self.gp0, self.taddr, self.tsize) = \
            struct.unpack_from('<IIII', self.data, 0x10)
        self.n = (len(self.data) - EXEHDR) // 4
        self.w = struct.unpack_from(f'<{self.n}I', self.data, EXEHDR)

    def insn(self, va):  return self.w[(va - self.taddr) // 4]
    def va(self, i):     return self.taddr + i * 4
    @property
    def text_end(self):  return self.taddr + self.tsize

    def va_to_image(self, va):
        fo = va - self.taddr + EXEHDR
        lba, uoff = divmod(fo, USER)
        return (self.exe_lba + lba) * SECTOR + RAWHDR + uoff, uoff


# ------------------------------------------------------- instruction facts
def writes_reg(x):
    """Destination register of `x`, or None."""
    op = x >> 26
    if op == 0:                                   # SPECIAL
        f = x & 0x3F
        if f in (0x08,):        return None       # jr
        if f in (0x09,):        return (x >> 11) & 31 or 31
        if f in (0x10, 0x12):   return (x >> 11) & 31
        if f in (0x11, 0x13, 0x18, 0x19, 0x1A, 0x1B): return None
        return (x >> 11) & 31
    if op == 1:                 return 31 if ((x >> 16) & 31) in (0x10, 0x11) else None
    if op in (2, 3):            return 31 if op == 3 else None
    if op in (4, 5, 6, 7):      return None       # branches
    if op in (0x28, 0x29, 0x2A, 0x2B, 0x2E):      return None   # stores
    if op == 0x2F:              return None
    return (x >> 16) & 31                         # I-type -> rt


def is_branch(x):
    op = x >> 26
    return op in (1, 2, 3, 4, 5, 6, 7) or (op == 0 and (x & 0x3F) in (0x08, 0x09))


def reads_regs(x):
    """Registers `x` reads (MIPS I + the cop0/cop2 moves)."""
    op, rs, rt = x >> 26, (x >> 21) & 31, (x >> 16) & 31
    if op == 0:
        f = x & 0x3F
        if f in (0x00, 0x02, 0x03):   return {rt}
        if f in (0x0C, 0x0D, 0x10, 0x12): return set()
        if f in (0x08, 0x09, 0x11, 0x13): return {rs}
        return {rs, rt}
    if op in (1, 6, 7):               return {rs}
    if op in (2, 3, 0x0F):            return set()
    if op in (4, 5):                  return {rs, rt}
    if op in (0x10, 0x12):            return {rt} if rs in (4, 6) else set()
    if op in (0x22, 0x26):            return {rs, rt}        # lwl/lwr merge into rt
    if 0x28 <= op <= 0x2E:            return {rs, rt}
    return {rs}


def branch_targets(d):
    t = set()
    for i, x in enumerate(d.w):
        op = x >> 26; a = d.va(i)
        if op in (2, 3):
            t.add((a & 0xF0000000) | ((x & 0x03FFFFFF) << 2))
        elif op in (1, 4, 5, 6, 7):
            t.add(a + 4 + sx(x & 0xffff) * 4)
    return t


# --------------------------------------------------------- find the kicks
def pointer_words(d):
    """{data vaddr: 'MADR'|'BCR'|'CHCR'} for the DMA ch3 register pointers."""
    return {d.va(i): KIND[v] for i, v in enumerate(d.w) if v in KIND}


def find_kicks(d, expire=16):
    """Locate CD DMA CHCR stores and the registers feeding the transfer.

    Returns [{kick, chcr_reg, dest_reg, words_reg, madr_at, bcr_at}].
    """
    ptrs = pointer_words(d)
    luival, ptr, age = {}, {}, {}
    stores = []                                   # (va, kind, value_reg)
    for i, x in enumerate(d.w):
        va = d.va(i)
        for r in list(age):                       # expire stale tracking
            age[r] -= 1
            if age[r] <= 0: ptr.pop(r, None); luival.pop(r, None); age.pop(r)
        op = x >> 26
        if op == 0x0F:                            # lui
            rt = (x >> 16) & 31
            luival[rt] = x & 0xffff; age[rt] = expire; ptr.pop(rt, None)
        elif op == 0x23:                          # lw
            rt, base = (x >> 16) & 31, (x >> 21) & 31
            addr = ((luival.get(base, 0) << 16) + sx(x & 0xffff)) & 0xFFFFFFFF
            if base in luival and addr in ptrs:
                ptr[rt] = ptrs[addr]; age[rt] = expire
            else:
                ptr.pop(rt, None)
            luival.pop(rt, None)
        elif op == 0x2B:                          # sw
            rt, base = (x >> 16) & 31, (x >> 21) & 31
            if base in ptr and (x & 0xffff) == 0:
                stores.append((va, ptr[base], rt))
        else:
            wr = writes_reg(x)
            if wr is not None:
                ptr.pop(wr, None); luival.pop(wr, None); age.pop(wr, None)

    out = []
    for k, (va, kind, vreg) in enumerate(stores):
        if kind != 'CHCR':
            continue
        madr = bcr = None
        for j in range(k - 1, max(-1, k - 6), -1):
            if stores[j][1] == 'BCR'  and bcr  is None: bcr  = stores[j]
            if stores[j][1] == 'MADR' and madr is None: madr = stores[j]
        if not (madr and bcr):
            continue
        # each register must survive from ITS OWN store to the kick.  Checking
        # both from the MADR store is wrong: the `or rX,rX,1<<16` that builds the
        # BCR value sits between them and is the write that PRODUCES it.
        def survives(reg, frm):
            return not any(writes_reg(d.insn(a)) == reg
                           for a in range(frm + 4, va, 4))
        live = survives(madr[2], madr[0]) and survives(bcr[2], bcr[0])
        out.append(dict(kick=va, chcr_reg=vreg, dest_reg=madr[2], words_reg=bcr[2],
                        madr_at=madr[0], bcr_at=bcr[0], live=live))
    return out


# ------------------------------------------------------------- free space
LOADSTORE = (0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x28, 0x29, 0x2A, 0x2B, 0x2E)

def imm_value(x):
    """The immediate as the instruction uses it: ori/andi/xori zero-extend, the rest sign-extend."""
    return x & 0xFFFF if (x >> 26) in (0x0C, 0x0D, 0x0E) else sx(x & 0xFFFF)


def referenced_addresses(d):
    """Every address the code forms, or the EXE stores as a pointer.

    * lui rX,hi followed by addiu/ori/load/store on rX (ori zero-extends: getting
      that wrong once let a stub land on a live buffer, pop-fe issue #313)
    * gp-relative loads, stores and addiu, for every value the code puts in gp
    * words in the EXE whose value is a RAM address (pointer tables)
    A static scan still cannot see an address computed from a far base plus a
    large offset. That is why free_holes only offers read-only data (strings):
    even if something did read one, nothing writes there.
    """
    refs, luival, gps = set(), {}, set()
    for i, x in enumerate(d.w):
        op = x >> 26
        if op == 0x0F:
            luival[(x >> 16) & 31] = x & 0xFFFF
            continue
        base = (x >> 21) & 31
        if base in luival and op in (0x08, 0x09, 0x0D) + LOADSTORE:
            a = ((luival[base] << 16) + imm_value(x)) & 0xFFFFFFFF
            refs.add(a)
            if op in (0x08, 0x09, 0x0D) and (x >> 16) & 31 == 28:
                gps.add(a)
        wr = writes_reg(x)
        if wr is not None: luival.pop(wr, None)
    for g in gps:
        for x in d.w:
            if (x >> 21) & 31 == 28 and (x >> 26) in (0x08, 0x09) + LOADSTORE:
                refs.add((g + sx(x & 0xFFFF)) & 0xFFFFFFFF)
    lo, hi = d.taddr, d.taddr + 4 * d.n
    refs.update(x for x in d.w if lo <= x < hi + 0x200000)
    return refs


def strings(d):
    """[(start, end)] of every NUL-terminated, word-padded printable string."""
    raw = d.data[EXEHDR:]
    ok = lambda c: 0x20 <= c < 0x7F or c in (9, 10, 13)
    out, i, n = [], 0, len(raw) & ~3
    while i < n:
        j = i
        while j < n and ok(raw[j]): j += 1
        if j - i >= 4 and j < n and raw[j] == 0:
            k = (j + 4) & ~3
            if raw[j:k] == bytes(k - j):
                out.append((d.taddr + i, d.taddr + k))
                i = k
                continue
        i += 4
    return out


def bss_start(d):
    """Lowest gp value the code sets: .sdata/.sbss/.bss start there and the boot
    code may clear from there, so a stub must end below it."""
    gps = [((d.w[i] & 0xFFFF) << 16) + sx(d.w[i + 1] & 0xFFFF)
           for i in range(d.n - 1)
           if d.w[i] >> 16 == 0x3C1C and d.w[i + 1] >> 16 == 0x279C]
    return min(gps) if gps else d.text_end


def free_holes(d, need):
    """Runs of adjacent strings that no code or pointer refers to, at least
    `need` bytes, below the BSS. A string is free only if nothing points
    anywhere inside it. Overwriting read-only data nothing names is safe: the
    game never writes there, and nothing reads it."""
    refs = referenced_addresses(d)
    top = bss_start(d)
    runs = []
    for a, b in strings(d):
        if b > top or any(r in refs for r in range(a, b)):
            continue
        if runs and runs[-1][1] == a: runs[-1] = (runs[-1][0], b)
        else: runs.append((a, b))
    return [(a, b) for a, b in runs if b - a >= need]


# ----------------------------------------------------- register liveness
def rejoin_reads(d, rejoin, limit=64):
    """Registers read between `rejoin` and the function's return.

    The window runs from the rejoin to the first `jr ra` and its delay slot.
    Anything not read there is dead: past the return every caller-saved
    register is the caller's to assume clobbered. Refuses a window that calls
    out, jumps away, or branches outside itself, where the reasoning fails.
    """
    reads, a = set(), rejoin
    for _ in range(limit):
        x = d.insn(a)
        op = x >> 26
        if op in (2, 3) or (op == 0 and (x & 0x3F) == 0x09):
            raise SystemExit(f'  {a:08x}: call or jump after the rejoin at {rejoin:08x}')
        reads |= reads_regs(x)
        if x == 0x03E00008:
            reads |= reads_regs(d.insn(a + 4))
            end = a + 8
            break
        a += 4
    else:
        raise SystemExit(f'  no jr ra within {limit} words of the rejoin at {rejoin:08x}')
    for b in range(rejoin, end, 4):
        x = d.insn(b)
        if (x >> 26) in (1, 4, 5, 6, 7):
            t = b + 4 + sx(x & 0xFFFF) * 4
            if not rejoin <= t < end:
                raise SystemExit(f'  {b:08x} branches out of the rejoin window')
    return reads - {0}


# ------------------------------------------------------------- the stub
SCRATCH = [8, 9, 10, 11, 12, 13, 14, 15, 24, 25]     # $t0..$t7, $t8, $t9
RETREG = [7, 6]                                       # $a3, $a2

def pick_regs(kicks, reads):
    """Ten scratch registers and a return-address register, all dead at every
    rejoin and none of them an input of any kick."""
    busy = set().union(*reads)
    for k in kicks:
        busy |= {k['chcr_reg'], k['dest_reg'], k['words_reg']}
    free = [r for r in SCRATCH if r not in busy]
    ret = [r for r in RETREG + SCRATCH if r not in busy and r not in free[:10]]
    if len(free) < 10 or not ret:
        raise SystemExit(f'  not enough dead scratch registers (busy: {sorted(busy)})')
    return free[:10], ret[0]


def chunk_stub(d, base, kicks, chunk, regs, ret):
    """One body for every kick: issue the pending CD DMA as `chunk`-word pieces,
    each waited for (bounded), then jump back to the kick's rejoin.

    Returns (words, {kick va: entry va}).
    """
    tb, pm, pb, pc, left, addr, n, tmp, tmp2, val = regs
    cnt = tb                                           # the lui base is dead after the loads
    ptrs = {v: a for a, v in pointer_words(d).items()}
    HI = (ptrs['MADR'] + 0x8000) >> 16
    def off(kind):
        delta = ptrs[kind] - (HI << 16)
        assert -0x8000 <= delta < 0x8000, f'{kind} pointer out of lui range'
        return delta
    a = lambda i: base + i * 4
    b, entries, to_body = [], {}, []
    for k in kicks:                                    # entry: this kick's registers -> the body's
        r = k['kick'] + 4
        entries[k['kick']] = a(len(b))
        b += [OR(val, k['chcr_reg'], zero), OR(addr, k['dest_reg'], zero),
              ANDI(left, k['words_reg'], 0xFFFF), LUI(ret, r >> 16)]
        to_body.append(len(b))
        b += [0, ORI(ret, ret, r & 0xFFFF)]            # b body ; (delay slot) low half
    BODY = len(b)
    for i in to_body:
        b[i] = BEQ(zero, zero, a(i), a(BODY))
    b += [LUI(tb, HI), LW(pm, off('MADR'), tb), LW(pb, off('BCR'), tb), LW(pc, off('CHCR'), tb)]
    LOOP = len(b)
    b += [ADDIU(n, zero, chunk), SLTU(tmp, left, n), 0, NOP, OR(n, left, zero)]
    b[LOOP + 2] = BEQ(tmp, zero, a(LOOP + 2), a(len(b)))
    b += [SW(addr, 0, pm), LUI(tmp2, 1), OR(tmp2, tmp2, n), SW(tmp2, 0, pb),
          SW(val, 0, pc), LUI(cnt, 0x0010)]
    WAIT = len(b)
    b += [LW(tmp2, 0, pc), ADDIU(cnt, cnt, -1), 0, LUI(tmp, 0x0100), AND(tmp2, tmp2, tmp), 0, NOP]
    b[WAIT + 5] = BNE(tmp2, zero, a(WAIT + 5), a(WAIT))
    b[WAIT + 2] = BEQ(cnt, zero, a(WAIT + 2), a(len(b)))
    b += [SLL(tmp2, n, 2), ADDU(addr, addr, tmp2), SUBU(left, left, n), 0, NOP]
    b[len(b) - 2] = BNE(left, zero, a(len(b) - 2), a(LOOP))
    b += [JR(ret), NOP]
    return b, entries


# --------------------------------------------------- the Vita KSEG0 fix
VITA_ADD, VITA_LW = 0x00701820, 0x8C630004      # add $v1,$v1,$s0 ; lw $v1,4($v1)

def find_vita_site(d):
    """The renderer's scratchpad pointer add, which can come out KSEG0-mirrored.

    Unique in every Phantom Menace release checked, and matches the sites the
    shipped SLUS-00884 rev1.1 / SLES-02034 Vita PPFs patch.
    """
    hits = [d.va(i) for i in range(d.n - 1)
            if d.w[i] == VITA_ADD and d.w[i+1] == VITA_LW]
    return hits[0] if len(hits) == 1 else None


def vita_stub(base, hook):
    """Wrap a KSEG0 scratchpad pointer back into KUSEG, then do the original load."""
    t8, v1 = 24, 3
    return [LUI(t8, 0x8000),
            SLTU(t8, t8, v1),                      # v1 > 0x80000000 ?
            BEQ(t8, zero, base + 8, base + 20),    # no -> skip the wrap
            LUI(t8, 0x8000),                       # (delay slot)
            ADDU(v1, v1, t8),
            J(hook + 8),
            LW(v1, 4, v1),                         # (delay slot) the original load
            NOP]


# ----------------------------------------------------------------- output
def records(d, table):
    out = []
    for va, wl in sorted(table.items()):
        data = b''.join(struct.pack('<I', x) for x in wl)
        for k, byte in enumerate(data):
            o, uoff = d.va_to_image(va + k)
            if out and out[-1][0] + len(out[-1][1]) == o and uoff != 0:
                out[-1] = (out[-1][0], out[-1][1] + bytes([byte]))
            else:
                out.append((o, bytes([byte])))
    return out


def build(path, out=None, vita=None, chunk=512, quiet=False, stub=None,
          port_vita=False):
    d = Disc(path)
    say = (lambda *a: None) if quiet else print
    say(f'{os.path.basename(d.bin)}')
    say(f'  boot {d.exe_name}  lba {d.exe_lba}  t_addr 0x{d.taddr:08x} '
        f'text_end 0x{d.text_end:08x}')

    kicks = [k for k in find_kicks(d)]
    for k in kicks:
        say(f'  kick {k["kick"]:08x}  chcr=r{k["chcr_reg"]} dest=r{k["dest_reg"]} '
            f'words=r{k["words_reg"]}  madr@{k["madr_at"]:08x} bcr@{k["bcr_at"]:08x}'
            f'{"" if k["live"] else "   *** regs not live ***"}')
    usable = [k for k in kicks if k['live']]
    if not usable:
        raise SystemExit('  no usable CD DMA kick found')

    bt = branch_targets(d)
    patches, probes = {}, {}
    reads = []
    for k in usable:
        r = rejoin_reads(d, k['kick'] + 4)
        reads.append(r)
        say(f'  rejoin {k["kick"]+4:08x} reads {sorted(r)} before returning')
    regs, ret = pick_regs(usable, reads)
    say(f'  scratch r{regs}  return address in r{ret}')
    words, _ = chunk_stub(d, 0, usable, chunk, regs, ret)
    need = 4 * len(words) + (8 * 4 if port_vita else 0)
    holes = free_holes(d, need)
    if not holes:
        raise SystemExit(f'  no unreferenced string run >= {need} bytes')
    hole = max(holes, key=lambda h: h[1] - h[0])
    if stub is not None:                       # pinned
        hole = (stub, next(h for h in holes if h[0] <= stub < h[1])[1])
    say(f'  stub area 0x{hole[0]:08x}-0x{hole[1]:08x} '
        f'({hole[1]-hole[0]} bytes of unreferenced strings, need {need})')

    addr = hole[0]
    for k in usable:
        site = k['kick'] - 4
        assert not is_branch(d.insn(site)),      f'{site:08x} delay-slot insn is a branch'
        assert not is_branch(d.insn(site - 4)),  f'{site:08x} is itself a delay slot'
        assert k['kick'] not in bt,              f'{k["kick"]:08x} is a branch target'
    words, entries = chunk_stub(d, addr, usable, chunk, regs, ret)
    probes[addr] = words
    for k in usable:
        site = k['kick'] - 4
        patches[site] = [J(entries[k['kick']]), d.insn(site)]
        say(f'  patch {site:08x} -> entry 0x{entries[k["kick"]]:08x}, rejoin {k["kick"]+4:08x}')
    addr += len(words) * 4
    if port_vita:
        vh = find_vita_site(d)
        assert vh, 'Vita hook pattern not found (or not unique)'
        assert vh not in bt and (vh + 4) not in bt, 'Vita hook site is a branch target'
        probes[addr] = vita_stub(addr, vh)
        patches[vh] = [J(addr), VITA_ADD]
        say(f'  vita  {vh:08x} -> stub 0x{addr:08x}, rejoin {vh+8:08x}')
        addr += 8 * 4
    assert addr <= hole[1], 'stub overflowed the hole'

    table = {}
    carried = 0
    if vita and os.path.exists(vita):
        for o, data in ppflib.decode(vita)['recs']:
            carried += len(data)
    recs = records(d, {**patches, **probes})
    if vita and os.path.exists(vita):
        vrecs = ppflib.decode(vita)['recs']
        # a byte written by both patches would mean the two fixes collide
        vmap = {o+k: b for o, dd in vrecs for k, b in enumerate(dd)}
        nmap = {o+k: b for o, dd in recs  for k, b in enumerate(dd)}
        clash = {o for o in vmap.keys() & nmap.keys() if vmap[o] != nmap[o]}
        assert not clash, ('Vita and CD-DMA patches overlap at '
                           + ' '.join(hex(o) for o in sorted(clash)[:8]))
        recs = vrecs + recs
        recs.sort(key=lambda r: r[0])
        say(f'  carried {carried} bytes of existing Vita records from '
            f'{os.path.basename(vita)}')

    if out:
        size = ppflib.encode(out, f'{d.disc_id} PSP: CD DMA chunked to {chunk} words',
                             recs)
        say(f'  wrote {out} ({size} bytes, {len(recs)} records)')
    return d, recs


if __name__ == '__main__':
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    opt = {a.split('=')[0]: a.split('=')[1] for a in sys.argv[1:] if '=' in a and a.startswith('--')}
    build(args[0], out=opt.get('--out'), vita=opt.get('--vita'),
          chunk=int(opt.get('--chunk', 512)),
          stub=int(opt['--stub'], 0) if '--stub' in opt else None,
          port_vita='--port-vita' in sys.argv)
