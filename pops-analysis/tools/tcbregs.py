#!/usr/bin/env python3
"""Print the PS1 guest's CPU registers from a RAM dump (hang_ps1ram.bin).

The PS1 BIOS exception handler saves every register of the interrupted thread
into its TCB: *(0x80000108) -> process control block, whose first word points
at the current TCB; registers r0..r31 start at TCB+8, then EPC, HI, LO, SR,
CAUSE.  POPS runs the guest's BIOS, so this works under POPS.

It is the register state at the LAST guest exception.  When the guest is
parked in a spin gate with interrupts enabled, VBlank keeps arriving, so the
saved state is exactly the gate's: every register the game had at the gated
call site (plus $ra = site+8 from the gate's jal).  Measured on MKT
2026-12-09, it is how the impossible a0=0x0000ffff was found.

    python3 tcbregs.py hang_ps1ram.bin
"""
import struct
import sys

R = ['zero', 'at', 'v0', 'v1', 'a0', 'a1', 'a2', 'a3', 't0', 't1', 't2', 't3', 't4', 't5',
     't6', 't7', 's0', 's1', 's2', 's3', 's4', 's5', 's6', 's7', 't8', 't9', 'k0', 'k1',
     'gp', 'sp', 'fp', 'ra']


def main(path):
    r = open(path, 'rb').read()
    W = lambda a: struct.unpack_from('<I', r, a & 0x1FFFFF)[0]
    pcb = W(0x80000108)
    tcb = W(pcb)
    if (tcb & 0x1FFFFFFF) >= 0x200000 or tcb & 3:      # KUSEG/KSEG0/KSEG1 view of RAM
        print(f'no plausible TCB: *(0x108)={pcb:08x} -> {tcb:08x}')
        return 1
    print(f'PCB {pcb:08x} -> TCB {tcb:08x}')
    for i in range(32):
        print(f'{R[i]:>4}={W(tcb + 8 + 4 * i):08x}', end='\n' if i % 8 == 7 else '  ')
    epc, hi, lo, sr, cause = (W(tcb + 8 + 4 * i) for i in range(32, 37))
    print(f' epc={epc:08x}  hi={hi:08x}  lo={lo:08x}  sr={sr:08x}  cause={cause:08x}'
          f'  (ExcCode {(cause >> 2) & 31})')
    sp = W(tcb + 8 + 29 * 4)
    print('stack:', ' '.join(f'{W(sp + 4 * k):08x}' for k in range(-2, 6)), f' (from sp-8)')
    return 0


if __name__ == '__main__':
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
