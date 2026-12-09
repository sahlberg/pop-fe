"""Locate real MIPS code in RAM dumps by function prologue/epilogue signatures,
and report where code CHANGED between two dumps.

Pointer tables (words of the form 0x80xxxxxx) disassemble as plausible `lb`
instructions, so opcode-validity heuristics are useless here.  Real compiled code
is identified by `jr $ra` (0x03E00008) and `addiu $sp,$sp,-n` (0x27BD8xxx..FFFF),
which data almost never contains.
"""
import os as _os, sys as _sys, struct

PAGE = 0x400
JR_RA = 0x03E00008


def sigs(buf):
    """per-page counts of (jr $ra, addiu $sp,-n, jal)"""
    n = len(buf) // 4
    words = struct.unpack(f'<{n}I', buf[:n * 4])
    pages = len(buf) // PAGE
    out = []
    for p in range(pages):
        lo = p * (PAGE // 4)
        hi = lo + (PAGE // 4)
        jr = sp = jal = 0
        for x in words[lo:hi]:
            if x == JR_RA:
                jr += 1
            elif (x & 0xFFFF8000) == 0x27BD8000:      # addiu $sp,$sp,negative
                sp += 1
            elif (x >> 26) == 3:
                jal += 1
        out.append((jr, sp, jal))
    return out


def main(a_path, b_path):
    a = open(a_path, 'rb').read()
    b = open(b_path, 'rb').read()
    sa, sb = sigs(a), sigs(b)
    print(f'{"page":>10} {"loading (jr/sp/jal)":>22} {"menu (jr/sp/jal)":>20}   verdict')
    changed_code = []
    for p in range(min(len(sa), len(sb))):
        va = 0x80000000 + p * PAGE
        ja, spa, jla = sa[p]
        jb, spb, jlb = sb[p]
        acode = (ja + spa) >= 2
        bcode = (jb + spb) >= 2
        if not acode and not bcode:
            continue
        same = a[p * PAGE:(p + 1) * PAGE] == b[p * PAGE:(p + 1) * PAGE]
        if same:
            continue
        verdict = ('CODE APPEARED' if bcode and not acode else
                   'CODE REMOVED' if acode and not bcode else
                   'CODE CHANGED IN PLACE')
        changed_code.append((va, verdict, (ja, spa, jla), (jb, spb, jlb)))
        print(f'  {va:08x} {ja:>6}/{spa}/{jla:<10} {jb:>6}/{spb}/{jlb:<8}   {verdict}')

    print()
    print(f'{len(changed_code)} code pages differ between the two dumps')
    # summarise contiguous runs
    if changed_code:
        runs = []
        start = prev = None
        for va, v, _, _ in changed_code:
            if start is None:
                start = prev = va
            elif va == prev + PAGE:
                prev = va
            else:
                runs.append((start, prev + PAGE))
                start = prev = va
        runs.append((start, prev + PAGE))
        print('\ncontiguous changed-code ranges:')
        for lo, hi in runs:
            print(f'   {lo:08x}-{hi:08x}   ({hi-lo} bytes)')


if __name__ == '__main__':
    if len(_sys.argv) != 3:
        print(__doc__)
        _sys.exit(1)
    main(_sys.argv[1], _sys.argv[2])
