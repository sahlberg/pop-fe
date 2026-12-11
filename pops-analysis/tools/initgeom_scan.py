#!/usr/bin/env python3
r"""Scan a PS1 disc for FlushCache in the frame path: InitGeom (or FlushCache
itself) called more than once, from inside a loop, or from a movie decoder.

Motivation: The X-Files (all 24 discs) ran its movies at ~57% speed under POPS.
Each movie decoder called PsyQ InitGeom for EVERY frame.  InitGeom's first step
patches the BIOS exception handler: GetC0Table (B0:56h), compare 6 words at
handler+0x28 with the stock code, copy the patch only if they match -- and then
call FlushCache (A0:44h) whether or not anything was written.  On a PS1 a
redundant FlushCache costs microseconds.  Under POPS it throws away ALL of the
dynarec's translated code (pops_03g 0x8a30 -> 0x7e60), so the whole working
set is recompiled: 8-9 flushes/s and half of the PSP CPU in the recompiler.
See ../../tmp/xfiles/NOTES.md and memory pops-flushcache-is-full-dynarec-flush.

Symptom to run this for: a game or FMV that runs slow on PSP with stuttering or
dropping XA audio, POPS busy, the guest showing idle time.

What it finds, per PS-X EXE on the disc (every one, not just the boot EXE):
  * FlushCache stubs   addiu t2,$0,0xa0 / jr t2 / addiu t1,$0,0x44
  * the InitGeom exception-handler patch routine: GetC0Table followed by a
    jal FlushCache.  "UNCONDITIONAL" = the compare loop's 'differs' branch
    lands on the jal FlushCache (the X-Files variant: every call flushes).
  * InitGeom = the function that calls that routine and then sets SR.CU2
    (mfc0 v0,$12 / lui v1,0x4000 / or / mtc0).
  * every jal to InitGeom and every other jal to a FlushCache stub, each
    classified:
      LOOP   a backward branch later in the same function targets <= the call
      LOOP^1 one level up: a call of the enclosing function sits in a loop
             (X-Files: the decoder 0x800a7bc4 is called from 10 places, one in
             a loop; the loader's DECODE from inside its play loop).  Deeper
             levels flag everything, since all code runs under a main loop.
      MDEC   the calling function reaches MDEC/movie code within 1 call
             (touches 0x1f801820/4 or DMA0/1 0x1f801080..0x1f80109c, directly or
             through a pointer variable as libpress does).  Best effort: an
             unflagged site is not proof it is outside the movie path.
      count  more than one call site for InitGeom is itself unusual
CANDIDATE = UNCONDITIONAL patch routine + a site with (LOOP or LOOP^1) and MDEC:
the X-Files pattern.  Static analysis cannot tell once-per-FRAME from
once-per-MOVIE: X-Files flags both its per-frame decoder (0x800a7bc4, the
culprit) and its per-movie player entry (0x80099d68, 27 callers, harmless).
The output is a LEAD: confirm with a host profile (pslog v14 code-cache
counter: flushes/s during the movie) before patching.

Calibration (2026-12-11, every PS1 disc on this machine).  The UNCONDITIONAL
routine is in essentially every PsyQ libgte -- InitGeom ALWAYS flushes -- so what
matters is only how often it is called.  Working games call it from one place:
  clean      Goofy's Fun House (10 EXEs), Eggs of Steel, Hello Charlie, Groove
             Adventure Rave, Koudelka, PoPoRoGue, Tall - Twins Tower
  check      Family Feud, Prisoner: 2 call sites, one near MDEC, neither looped.
             Family Feud MEASURED on PSP (pslog v14, 193 s of play): 14 flushes
             in total (10 while loading), compiler 0.4%, PSP 43% idle -- not
             the X-Files problem, so a 'check' without a loop is not a hit.
  n/a        Final Fantasy VII: InitGeom not identified
  CANDIDATE  The X-Files: loader, XFILES.EXE and AVIEW.EXE (the culprit)

The fix that shipped for X-Files (tmp/xfiles/mkppf_xfiles_noflush.py): point the
compare loop's 'differs' branch past the jal FlushCache.

    python3 initgeom_scan.py <disc.bin|disc.cue|file.exe> ...
"""
import os, struct, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

A0_44 = (0x240a00a0, 0x01400008, 0x24090044)        # FlushCache stub
GETC0 = (0x24090056, 0x240a00b0, 0x0140f809)        # B0:56h GetC0Table via jalr t2
JR_RA = 0x03e00008
MFC0_V0_SR, LUI_V1_4000 = 0x40026000, 0x3c034000


def exes(path):
    """[(name, bytes)] for every PS-X EXE on the image (any depth), or the file
    itself if it is a bare PS-X EXE."""
    with open(path, 'rb') as f:
        head = f.read(8)
    if head == b'PS-X EXE':
        return [(os.path.basename(path), open(path, 'rb').read())]
    from lwlpair_scan import iso_files
    out = []
    for name, load in iso_files(path):
        up = name.upper()
        if up.endswith(('.STR;1', '.XA;1', '.DA;1', '.WAV;1', '.VB;1', '.TIM;1', '.BS;1')):
            continue
        b = load()
        if b[:8] == b'PS-X EXE' and len(b) < 0x200000:
            out.append((name.lstrip('/').split(';')[0], b))
    return out


class Exe:
    def __init__(self, blob):
        self.t = struct.unpack_from('<I', blob, 0x18)[0]
        n = (len(blob) - 0x800) // 4
        self.W = struct.unpack_from('<%dI' % n, blob, 0x800)
        self.n = n

    def va(self, i): return self.t + 4 * i
    def ix(self, va): return (va - self.t) // 4
    def ok(self, va): return 0 <= self.ix(va) < self.n and va % 4 == 0

    def jal_target(self, i):
        w = self.W[i]
        if w >> 26 != 3: return None
        return (w & 0x3ffffff) << 2 | (self.va(i) & 0xf0000000)

    def callers(self, target):
        enc = 0x0c000000 | ((target & 0x0fffffff) >> 2)
        return [i for i, w in enumerate(self.W) if w == enc]

    def branch_target(self, i):
        w = self.W[i]
        op = w >> 26
        if op == 2:
            return (w & 0x3ffffff) << 2 | (self.va(i) & 0xf0000000)
        if op in (1, 4, 5, 6, 7, 20, 21, 22, 23):
            o = w & 0xffff
            if o & 0x8000: o -= 0x10000
            return self.va(i) + 4 + 4 * o
        return None

    def func_start(self, i):
        """entry of the function containing index i: the nearest jal target at or
        below i, unless a `jr <any>` + delay slot lies between it and i (then the
        first non-nop after that).  jal targets matter: BIOS call stubs end in
        `jr t2` and are followed by literal data, so 'after the previous return'
        alone lands on a stub or a data word (X-Files InitGeom)."""
        if not hasattr(self, '_entries'):
            import bisect
            self._bisect = bisect
            self._entries = sorted({self.ix(t) for k in range(self.n)
                                    for t in [self.jal_target(k)] if t is not None and self.ok(t)})
        p = self._bisect.bisect_right(self._entries, i) - 1
        a = self._entries[p] if p >= 0 else 0
        k = i
        while k >= 2 and k - 2 >= a and (self.W[k - 2] & 0xfc1fffff) != 0x00000008:
            k -= 1
        if k - 2 >= a and k >= 2:           # a jr between the entry and i
            while k < i and self.W[k] == 0:
                k += 1
            return k
        return a

    def func_end(self, i):
        """index just past the last `jr ra` + delay of the function at/after i
        (follows forward branches so early returns do not cut it short)"""
        k, last = i, i
        reach = i
        while k < min(self.n, i + 8000):
            t = self.branch_target(k)
            if t is not None and self.ok(t):
                reach = max(reach, self.ix(t))
            if self.W[k] == JR_RA:
                last = k + 2
                if reach <= k + 1:
                    return last
            k += 1
        return last

    def in_loop(self, site, fs, fe):
        for k in range(site + 1, fe):
            t = self.branch_target(k)
            if t is not None and self.ok(t) and fs <= self.ix(t) <= site:
                return self.va(k)
        return None

    def calls_in(self, fs, fe):
        return {self.jal_target(k) for k in range(fs, fe)} - {None}


MDEC_REGS = {0x1f801820, 0x1f801824} | set(range(0x1f801080, 0x1f8010a0, 4))


def mdec_funcs(e):
    """start indices of functions touching MDEC or MDEC DMA (channels 0/1).
    Two ways in: (a) direct, lui 0x1f80 + an offset 0x1820/0x1824/0x1080..0x109c;
    (b) libpress style, through a pointer variable: a data word holding one of
    those register addresses, loaded with a %hi/%lo pair (lui r,hi ... op x,lo(r))."""
    hits = set()
    for i, w in enumerate(e.W):
        op = w >> 26
        imm = w & 0xffff
        if op in (0x23, 0x2b, 0x09, 0x0d) and (imm in (0x1820, 0x1824) or 0x1080 <= imm <= 0x109c):
            fs = e.func_start(i)
            if any(e.W[k] >> 16 & 0xffe0 == 0x3c00 and e.W[k] & 0xffff == 0x1f80
                   for k in range(fs, min(e.n, i + 1))):
                hits.add(fs)
    ptrs = {e.va(i) for i, w in enumerate(e.W) if w in MDEC_REGS}
    want = {}
    for d in ptrs:
        want.setdefault(((d + 0x8000) >> 16) & 0xffff, set()).add(d & 0xffff)
    for i, w in enumerate(e.W):
        if w >> 21 != 0x1e0 or (w & 0xffff) not in want:      # lui r, hi
            continue
        r, los = (w >> 16) & 31, want[w & 0xffff]
        for k in range(i + 1, min(e.n, i + 10)):
            x = e.W[k]
            if (x >> 21) & 31 == r and (x >> 26) in (0x23, 0x2b, 0x09, 0x0d) and (x & 0xffff) in los:
                hits.add(e.func_start(i))
                break
    return hits


def reaches(e, fs, targets, depth=2, seen=None):
    seen = seen if seen is not None else set()
    if fs in targets:
        return True
    if depth < 0 or fs in seen:
        return False
    seen.add(fs)
    for t in e.calls_in(fs, e.func_end(fs)):
        if e.ok(t) and reaches(e, e.ix(t), targets, depth - 1, seen):
            return True
    return False


def scan_exe(name, blob):
    e = Exe(blob)
    W = e.W
    stubs = [i for i in range(e.n - 2) if W[i:i + 3] == A0_44]
    stub_va = {e.va(i) for i in stubs}
    # patch routines: GetC0Table followed within 40 words by jal FlushCache
    patches = []
    for i in range(e.n - 40):
        if W[i:i + 3] != GETC0:
            continue
        fc = next((k for k in range(i, i + 40) if e.jal_target(k) in stub_va), None)
        if fc is None:
            continue
        # the X-Files variant: a bne whose target is exactly the jal FlushCache
        uncond = any(W[k] >> 26 == 5 and e.branch_target(k) == e.va(fc) for k in range(i, fc))
        patches.append((e.func_start(i), i, fc, uncond))
    # InitGeom: calls a patch routine, then sets SR.CU2
    initgeoms = []
    pstarts = {e.va(p[0]) for p in patches}
    for k in range(e.n - 12):
        if e.jal_target(k) in pstarts and any(
                W[j] == MFC0_V0_SR and W[j + 1] == LUI_V1_4000 for j in range(k, k + 12)):
            initgeoms.append((e.func_start(k), k))
    lines = []
    if not stubs:
        return None
    md = mdec_funcs(e)
    sites = []
    for fs_ig, _ in initgeoms:
        for c in e.callers(e.va(fs_ig)):
            sites.append(('InitGeom', e.va(fs_ig), c))
    patch_fc = {p[2] for p in patches}
    for s in stubs:
        for c in e.callers(e.va(s)):
            if c not in patch_fc:
                sites.append(('FlushCache', e.va(s), c))
    flagged = strong = 0
    out = []
    for kind, tgt, c in sites:
        fs = e.func_start(c)
        fe = e.func_end(fs)
        back = e.in_loop(c, fs, fe)
        # one level up: is a call of the enclosing function inside a loop?
        up = []
        for c2 in e.callers(e.va(fs)):
            f2 = e.func_start(c2)
            if e.in_loop(c2, f2, e.func_end(f2)):
                up.append(e.va(c2))
        mdec = reaches(e, fs, md, depth=1)
        tags = []
        if back: tags.append('LOOP(back at %08x)' % back)
        if up: tags.append('LOOP^1(%s)' % ','.join('%08x' % u for u in up[:3]))
        if mdec: tags.append('MDEC')
        if back or up:
            flagged += 1
            if mdec: strong += 1
        out.append('      jal %-10s %08x at %08x  in func %08x (%d callers)  %s' % (
            kind, tgt, e.va(c), e.va(fs), len(e.callers(e.va(fs))), ' '.join(tags)))
    ig_calls = sum(1 for s in sites if s[0] == 'InitGeom')
    any_uncond = any(p[3] for p in patches)
    verdict = 'clean'
    if not initgeoms and not flagged:
        verdict = 'InitGeom not identified (not analysable for this pattern)'
    elif any_uncond and strong:
        verdict = '*** CANDIDATE: unconditional-flush InitGeom/FlushCache in a looped movie path ***'
    elif any_uncond and flagged:
        verdict = '** check: unconditional-flush InitGeom/FlushCache reachable from a loop **'
    elif any_uncond and ig_calls > 1:
        verdict = 'check: InitGeom called from %d places' % ig_calls
    elif flagged:
        verdict = 'check: FlushCache/InitGeom reachable from a loop (patch is conditional)'
    head = '  %-14s t_addr %08x  FlushCache stub %s  patch %s  InitGeom %s  -> %s' % (
        name, e.t, ','.join('%08x' % e.va(s) for s in stubs) or '-',
        ','.join('%08x%s' % (e.va(p[0]), '(UNCONDITIONAL)' if p[3] else '') for p in patches) or '-',
        ','.join('%08x' % e.va(g[0]) for g in initgeoms) or '-', verdict)
    return head, out, verdict


def scan(path):
    print(os.path.basename(path))
    try:
        files = exes(path)
    except Exception as ex:
        print('  unreadable (%s)' % ex)
        return
    if not files:
        print('  no PS-X EXE found')
    for name, blob in files:
        r = scan_exe(name, blob)
        if r is None:
            print('  %-14s no FlushCache stub (not analysable for this pattern)' % name)
            continue
        head, out, verdict = r
        print(head)
        for l in out:
            print(l)


if __name__ == '__main__':
    for p in sys.argv[1:]:
        scan(p)
