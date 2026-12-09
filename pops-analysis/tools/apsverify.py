r"""Apply a PPF to the SCUS-94502 disc image and disassemble the patched code,
so a patch is checked against what the CPU will actually execute rather than
against what the generator meant.  Also audits every touched word for the known
stub-placement defect: a jump landing in a branch's delay slot.

    python3 apsverify.py ../../ppf/SCUS-94502-psp-probe.ppf
"""
import os, sys, struct
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import ppf as ppflib
from capstone import *

TADDR, EXEHDR, SECTOR, RAWHDR, USER, LBA = 0x80010000, 0x800, 2352, 24, 2048, 23
DISC = ('/data/sahlberg/pop-fe/Adidas Power Soccer [SCUS94502]/'
        'Adidas Power Soccer (USA) (Track 1).bin')
EXE = os.path.join(HERE, '..', 'aps', 'SCUS_945.02')

md = Cs(CS_ARCH_MIPS, CS_MODE_MIPS32 + CS_MODE_LITTLE_ENDIAN)

def img_off_to_va(off):
    lba, rem = divmod(off, SECTOR)
    uoff = rem - RAWHDR
    if not (0 <= uoff < USER): return None
    return TADDR + (lba - LBA) * USER + uoff - EXEHDR

def is_branch(w):
    op = w >> 26
    return op in (1, 2, 3, 4, 5, 6, 7) or (op == 0 and (w & 0x3F) in (0x08, 0x09))

def main(path):
    orig = bytearray(open(EXE, 'rb').read())
    patched = bytearray(orig)
    touched = set()
    p = ppflib.decode(path)
    print(p['desc'].strip())
    for off, data in p['recs']:
        for k, b in enumerate(data):
            va = img_off_to_va(off + k)
            assert va is not None, 'record at %d lands in a sector header' % (off + k)
            fo = va - TADDR + EXEHDR
            assert 0 <= fo < len(orig), 'record outside the executable'
            patched[fo] = b
            touched.add(va & ~3)
    print(f'{len(p["recs"])} records touch {len(touched)} words\n')

    # delay-slot audit, both directions.
    #
    #  (a) a patched word must not SIT IN the delay slot of a branch we left alone
    #  (b) if we wrote a branch/jump at va, then va+4 is now ITS delay slot, and a
    #      branch there is undefined on R3000.  Missing (b) put a `j` with
    #      `jal CdReadSync` in its delay slot into five hardware builds.
    bad_in, bad_out = [], []
    def w(va): return struct.unpack_from('<I', patched, va - TADDR + EXEHDR)[0]
    for va in sorted(touched):
        if is_branch(w(va - 4)) and (va - 4) not in touched:
            bad_in.append(va)
        if is_branch(w(va)) and is_branch(w(va + 4)):
            bad_out.append(va)
    print('delay-slot audit (patched word inside a branch delay slot):',
          'CLEAN' if not bad_in else 'FAIL at ' + ' '.join('%08x' % v for v in bad_in))
    print('delay-slot audit (branch written into a new delay slot):   ',
          'CLEAN' if not bad_out else 'FAIL at ' + ' '.join('%08x' % v for v in bad_out))
    bad = bad_in + bad_out

    def dis(lo, hi, mark):
        print(f'\n--- {lo:08x}..{hi:08x} ---')
        buf = bytes(patched[lo - TADDR + EXEHDR: hi - TADDR + EXEHDR])
        ref = bytes(orig[lo - TADDR + EXEHDR: hi - TADDR + EXEHDR])
        for ins in md.disasm(buf, lo):
            chg = buf[ins.address-lo:ins.address-lo+4] != ref[ins.address-lo:ins.address-lo+4]
            print(f'{"*" if chg else " "} {ins.address:08x}  {ins.mnemonic:<9s} {ins.op_str}')

    lo = min(touched) & ~3
    groups, cur = [], [sorted(touched)[0]]
    for va in sorted(touched)[1:]:
        if va - cur[-1] > 0x40: groups.append(cur); cur = []
        cur.append(va)
    groups.append(cur)
    for g in groups:
        dis(g[0] - 0x10, g[-1] + 0x40, g)

if __name__ == '__main__':
    main(sys.argv[1])
