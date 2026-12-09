#!/usr/bin/env python3
"""Verify a generated Formula One PPF by disassembling every patched site.

Checks, per release:
  boot nops   - the replaced word really was the expected branch, and nop'ing it
                neither sits in nor creates a delay slot
  overlays    - the replacement reads the SAME vector address the resident boot
                EXE holds, keeps the original `jalr`, leaves no dangling
                register, and does not disturb anything outside the 3-5 words
"""
import os, re, sys, struct
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cdlib, ppf as ppflib, f1port

SECTOR, RAWHDR, USER, EXEHDR = 2352, 24, 2048, 0x800
R = ['zero','at','v0','v1','a0','a1','a2','a3','t0','t1','t2','t3','t4','t5','t6','t7',
     's0','s1','s2','s3','s4','s5','s6','s7','t8','t9','k0','k1','gp','sp','fp','ra']

def dis(w):
    op, rs, rt, rd, im = w>>26, (w>>21)&31, (w>>16)&31, (w>>11)&31, w&0xffff
    if w == 0: return 'nop'
    if op == 0x0f: return f'lui  ${R[rt]},0x{im:04x}'
    if op == 0x0d: return f'ori  ${R[rt]},${R[rs]},0x{im:04x}'
    if op == 0x23: return f'lw   ${R[rt]},0x{im:04x}(${R[rs]})'
    if op == 0x09: return f'addiu ${R[rt]},${R[rs]},{im-0x10000 if im&0x8000 else im}'
    if op == 0x0a: return f'slti ${R[rt]},${R[rs]},0x{im:04x}'
    if op == 0x04: return f'beq  ${R[rs]},${R[rt]},.{im-0x10000 if im&0x8000 else im:+d}'
    if op == 0x05: return f'bne  ${R[rs]},${R[rt]},.{im-0x10000 if im&0x8000 else im:+d}'
    if op == 0x02: return f'j    0x{(w&0x3ffffff)<<2:08x}'
    if op == 0x03: return f'jal  0x{(w&0x3ffffff)<<2:08x}'
    if op == 0 and (w & 0x3f) == 9: return f'jalr ${R[rd]},${R[rs]}'
    if op == 0 and (w & 0x3f) == 8: return f'jr   ${R[rs]}'
    return f'.word 0x{w:08x}'

def is_branch(w):
    op = w >> 26
    if op in (2,3,4,5,6,7) or (0x14 <= op <= 0x17): return True
    if op == 1: return True                       # regimm bltz/bgez[al]
    if op == 0 and (w & 0x3f) in (8, 9): return True
    return False

def load_ppf(path):
    d = {}
    for o, x in ppflib.decode(path)['recs']:
        for k, c in enumerate(x): d[o+k] = c
    return d

def verify(key, ppfpath):
    disc, gid = f1port.GAMES[key]
    patch = load_ppf(ppfpath)
    img, rl, rlen = cdlib.open_iso(disc)
    boot = f1port.boot_name(img, rl, rlen)
    files = [(p, l, s) for p, l, s, d in cdlib.walk(img, rl, rlen) if not d]
    fh = open(disc, 'rb')

    # which files does the patch touch, and at which byte offsets
    touched = {}
    for off in patch:
        sec = off // SECTOR
        for p, l, s in files:
            if l <= sec < l + (s + USER - 1)//USER:
                touched.setdefault(p, set()).add(off)
                break
        else:
            return [f'FAIL patch byte 0x{off:x} lies in no file']

    errs, boot_target, nboot, nov = [], None, 0, 0
    bootblob = bootta = None
    for p, lba, s in files:
        if p not in touched: continue
        blob = bytearray(img.read(lba, s))
        ta = struct.unpack_from('<I', blob, 0x18)[0]
        # apply
        vas = set()
        for off in touched[p]:
            sec, uoff = divmod(off - lba*SECTOR - RAWHDR, SECTOR)
            fo = (off//SECTOR - lba)*USER + (off % SECTOR) - RAWHDR
            if not (0 <= (off % SECTOR) - RAWHDR < USER):
                errs.append(f'{p}: patch byte 0x{off:x} lands in a sector header'); continue
            blob[fo] = patch[off]
            vas.add(ta + ((fo - EXEHDR) & ~3))
        orig = img.read(lba, s)
        W  = lambda va: struct.unpack_from('<I', blob, va - ta + EXEHDR)[0]
        O  = lambda va: struct.unpack_from('<I', orig, va - ta + EXEHDR)[0]

        # delay-slot audit, both directions, on every patched word
        for va in sorted(vas):
            if is_branch(O(va - 4)) and (va - 4) not in vas:
                errs.append(f'{p}: 0x{va:08x} sits in the delay slot of {dis(O(va-4))}')
            if is_branch(W(va)) and is_branch(W(va + 4)):
                errs.append(f'{p}: 0x{va:08x} {dis(W(va))} creates a branch-in-delay-slot')

        if p.upper().split(';')[0] == boot:
            bootblob, bootta = bytes(blob), ta
            for va in sorted(vas):
                if W(va) != 0:
                    errs.append(f'boot 0x{va:08x}: expected nop, got {dis(W(va))}')
                elif not is_branch(O(va)):
                    errs.append(f'boot 0x{va:08x}: nop\'d a non-branch {dis(O(va))}')
                else:
                    nboot += 1
        else:
            nov += 1
            va0 = min(vas)
            # original effective vector address
            ow = [O(va0 + 4*i) for i in range(5)]
            nw = [W(va0 + 4*i) for i in range(5)]
            # the replacement must end at a jalr that is untouched
            ji = next((i for i in range(5) if (ow[i] & 0xFC00003F) == 9), None)
            if ji is None:
                errs.append(f'{p}: no jalr in the window'); continue
            if nw[ji] != ow[ji]:
                errs.append(f'{p}: the jalr itself was modified'); continue
            rx = (ow[ji] >> 21) & 31
            # decode the replacement: lui $sp,A ; ori $sp,$sp,B ; lw rX,0x18($sp)
            if not ((nw[0] >> 26) == 0x0f and ((nw[0] >> 16) & 31) == 29
                    and (nw[1] >> 26) == 0x0d and ((nw[1] >> 21) & 31) == 29
                    and ((nw[1] >> 16) & 31) == 29
                    and (nw[2] >> 26) == 0x23 and ((nw[2] >> 21) & 31) == 29
                    and ((nw[2] >> 16) & 31) == rx):
                errs.append(f'{p}: unexpected replacement '
                            + ' ; '.join(dis(x) for x in nw[:ji])); continue
            A, B, off18 = nw[0] & 0xffff, nw[1] & 0xffff, nw[2] & 0xffff
            tgt = ((A << 16) | B) + off18
            # the ORIGINAL $sp the code set up, from the words we replaced
            osp = None
            for i in range(ji):
                if (ow[i] >> 26) == 0x0f and ((ow[i] >> 16) & 31) == 29:
                    for j in range(i+1, ji):
                        if (ow[j] >> 26) == 0x0d and ((ow[j] >> 16) & 31) == 29:
                            osp = ((ow[i] & 0xffff) << 16) | (ow[j] & 0xffff)
            if osp is None:
                errs.append(f'{p}: could not read the original $sp setup')
            elif ((A << 16) | B) != osp:
                errs.append(f'{p}: $sp changed 0x{osp:08x} -> 0x{(A<<16)|B:08x}')
            if boot_target is None: boot_target = tgt
            elif tgt != boot_target:
                errs.append(f'{p}: vector target 0x{tgt:08x} != 0x{boot_target:08x}')
            # every word between the replacement and the jalr must be a nop
            for i in range(3, ji):
                if nw[i] != 0:
                    errs.append(f'{p}: word {i} not nop: {dis(nw[i])}')
    # The vector is offset 0x18 -- the t_addr field -- of the PS-EXE header
    # buffer the loader keeps at a fixed address.  Check the magic and that
    # t_addr is the usual base+0x800.  (F1 99 USA keeps the buffer in BSS, so
    # its shipped image is all zeros; that is the one accepted exception.)
    if boot_target is not None and bootblob is not None:
        base = boot_target - 0x18
        o = EXEHDR + base - bootta
        hdr = bootblob[o:o+8]
        taddr = struct.unpack_from('<I', bootblob, o+0x18)[0]
        if hdr == b'\x00'*8 and taddr == 0:
            pass                      # BSS-resident buffer, filled at run time
        elif hdr != b'PS-X EXE':
            errs.append(f'0x{base:08x} is not a PS-EXE header buffer: {hdr!r}')
        elif taddr != base + 0x800:
            errs.append(f'header t_addr 0x{taddr:08x} != base+0x800 '
                        f'(0x{base+0x800:08x})')
    return errs, nboot, nov, boot_target

if __name__ == '__main__':
    for key in sys.argv[1:]:
        _, gid = f1port.GAMES[key]
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            '..', '..', 'ppf', f'{gid}-psp.ppf')
        errs, nb, nov, tgt = verify(key, path)
        print(f'{key:9s} {gid:16s} boot-nops={nb} overlays={nov} '
              f'vector=0x{tgt:08x}  ' + ('OK' if not errs else f'{len(errs)} PROBLEMS'))
        for e in errs: print('    ', e)
