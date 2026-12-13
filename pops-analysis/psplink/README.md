# psplink for POPS: a debugger for PS1 games on a real PSP

**Using the debugger: see `README.pops-debugger`** (setup, client, every
command). This file is about the fork and how POPS works inside.

A fork of [psplink](https://github.com/pspdev/psplinkusb) (pspdev/psplinkusb at
609e014, BSD licence, see `LICENSE`) that runs inside a PS1 game under POPS.
It gives a shell on the PC, over USB, into the running PSP: threads, modules,
memory, breakpoints and single-step in POPS's own code, exception capture,
screenshots.

**Design rule: the PSP side stays generic, all logic lives on the PC.** The
PSP only moves bytes and runs psplink's stock commands; anything that knows
about POPS or the PS1 (address mapping, disassembly, the BIOS register save,
searching, UI) is Python in `pc/`, where it is easy to change.

- PSP side: `psplink/`, `usbhostfs/` and `libusbhostfs_driver/` from upstream,
  plus `plinkldr/`.
- PC side: `pc/psplink.py` (the psplink protocol, and memory as bytes through
  savemem/loadmem and host0: files: all 2 MB of PS1 RAM in 0.15 s) and
  `pc/popsdbg.py` (the PS1-guest debugger). `pspsh` and `usbhostfs_pc` come
  with the pspdev toolchain unchanged.

## Changes from upstream

- **No `sceKernelExitGame` hook and no UMD activation** (`PSPLINK_POPS` in
  `psplink/main.c`). Stock psplink catches the game's exit and kills the
  calling thread, so Quit in the PS-button menu would hang the PSP.
- **`plinkldr.prx`**: POPS does not load the USB bus driver, and psplink
  imports it, so psplink can't be an ARK plugin itself. The loader loads
  `flash0:/kd/usb.prx`, then `psplink.prx` from its own folder.
- **`hwset REG=value ...`** writes the CPU's hardware debug registers (IBC,
  DBC, IBA, IBAM, DBA, DBAM, DBD, DBDM). psplink had the code, disabled. The
  watchpoints use it.
- **`exprfpu x`** prints the FPU registers as raw words (the float print loses
  NaN and denormal bits); popsregs needs it.
- **`thctx`** (`psplink/thctx.c`): on 6.61 the thread context does not have
  the 2.71 layout, so the register dump was garbage. It now prints only the
  syscall frame (epc, sp, ra, k1, status) of a thread stopped in a syscall.

## Build

    export PATH=<pspdev>/bin:$PATH
    make -C pops-analysis/psplink

## Install (memory stick)

    ms0:/seplugins/psplink/plinkldr.prx
    ms0:/seplugins/psplink/psplink.prx
    ms0:/seplugins/psplink/usbhostfs.prx
    ms0:/seplugins/psplink/psplink.ini      (pluser=0, resetonexit=0)

and in ARK's `PSP/SAVEDATA/ARK_01234/PLUGINS.TXT`:

    pops, ms0:/seplugins/psplink/plinkldr.prx, on

It then loads with every PS1 game: switch the line off when not debugging.
Don't run it together with pslog: both start usbhostfs. The loader writes
`plinkldr.txt` next to itself.

## Use

`popsdbg.py` (needs Python 3; capstone for disassembly). POPS/PS1-specific
commands start with `pops` and take PS1 addresses; everything else is
psplink's, a general PSP debugger (threads, modules, memory, breakpoints)
that works on anything running, and goes to psplink as it is:

    pops-analysis/psplink/pc/popsdbg.py --hostdir DIR          # interactive
    pops-analysis/psplink/pc/popsdbg.py --hostdir DIR popsregs    # one command

| Command | What |
|---|---|
| `popsinfo` | POPS module, PS1 RAM base, guest exception vector, popsmain state |
| `popspeek addr [n]` / `popsdump addr [len]` | words / hex dump of PS1 RAM |
| `popspoke addr val...` | write words: **data only**, POPS's dynarec does not see code writes |
| `popsdis addr [n]` | R3000 disassembly with GTE names (capstone) |
| `popsfind value [mask]` | search PS1 RAM |
| `popsregs` | **live** guest registers and PC: breaks where the dynarec next enters POPS and merges the Allegrex registers, FPU registers and scratchpad slots through POPS's dynarec register table |
| `popsbp ADDR` | guest breakpoint at any instruction in RAM (one in a branch delay slot reports the branch, as on the R3000); BIOS ROM is refused |
| `popswait [SECS]` | wait for a guest breakpoint hit, then show the registers |
| `popsgo` | remove the breakpoint that was hit and let the game continue |
| `popsstep [N]` | from a breakpoint stop, execute N guest instructions (a branch and its delay slot count as one), then show the registers |
| `popsnext [N]` | like popsstep, but a call (`jal`, `jalr`, `bltzal`, `bgezal`) runs to its return |
| `popsbplist`, `popsbpdel ADDR\|all` | list or remove guest breakpoints |
| `popsunhook` | remove every guest breakpoint and our exception hook |
| `popswatch ADDR [w\|r\|rw]` | hardware watchpoint on one guest word (default: writes) |
| `popswatchwait [SECS]` | wait for the watchpoint; shows the host PC, the thread, and the guest load/store that did it |
| `popswatchgo` | continue after a watchpoint hit and re-arm it |
| `popswatchdel` | remove the watchpoint (then `exresume` if POPS is stopped at a hit) |
| `popsbiosregs` | guest registers the BIOS saved at the last guest exception: **stale** |
| `popssave addr len file` / `popssave ram file` | PS1 RAM to a local file |
| `popsstop` / `popscont` | freeze / continue the emulated PS1 (popsmain) |
| `popsdyn` | POPS dynarec state: guest register slots in the scratchpad and the guest PC at the last dynarec exit (partial, see below) |

DIR is the directory usbhostfs_pc serves as host0: (popsdbg writes its
transfer files there).

On the PC, start ONE listener (two listeners fight over the PSP and pspsh
just times out: check with `pgrep -a usbhostfs_pc`):

    cd <dir to serve as host0:> && usbhostfs_pc -n .
    pspsh                       # interactive
    pspsh -e "thlist"           # one command

Useful under POPS: `thlist`, `thinfo @popsmain`, `modinfo @pops`,
`thsusp/thresm @popsmain`, `bpset addr`, `step`, `bpdel n`, `exresume`,
`exprint`, `memdump`, `savemem`, `scrshot host0:/x.bmp`. Thread and module
names take `@`.

## Verified on hardware (PSP-3000, 6.61 ARK, pops_03g, Family Feud)

Shell, thread/module lists, PS1 RAM reads, screenshots, thread
suspend/resume, Quit to the XMB, a planted `break` in POPS caught with full
registers and continued, `bpset`/`step`/`bpdel`/`exresume`, and every
popsdbg command above except `popspoke` and `popssave`.

## Not yet

Guest hi/lo, the full 6.61 thread context, more than one watchpoint. If a
feature needs a new PSP-side primitive, keep it generic (move bytes, flush,
trap) and put the logic in `pc/`.

## How POPS keeps the PS1 CPU (all 6.61 builds; measured on pops_03g)

- **Register table**: 32 bytes in POPS (found by pattern), guest rN -> 0..31
  an Allegrex GPR, 224..254 FPU f(256-v), 255 the scratchpad slot
  0x10120 + 4*N. at=k1, v0-a2=s2-s6, a3=fp, t0/t1=s0/s1, t2-t4=f20-f22, t6=k0,
  s0-s7=f24-f31, sp=s7, ra=f23; t5, t7, t8, t9, k0, k1, gp, fp in slots. All
  pinned registers are callee-saved, so they hold guest values while POPS's
  own code runs.
- **Guest PC**: scratchpad 0x101a0, written at every dynarec block exit.
- **Where to read guest registers**: the event entries, text+0x1a80 (block
  exit with the cycle budget used up) and its twin text+0x1a68 (tight host
  loops; guest PC in v0). Both call the event dispatcher before any POPS code
  touches a register. NOT POPS's frame wait: the functions on the way there
  reuse s0-s2, k0 and fp. Found by pattern from the block lookup
  (`blez t9,EVENT; sw t9,0x1b0(gp); lw a0,0x1a0(gp); lui a2,0x9c0`).
- **Translations**: 0x09C00000 + (guest PC & 0x1FFFFF) holds the PSP address
  of the block's code. Each block starts by checking a sum of the guest code
  words it was built from and retranslates (0x09540000) if they changed.

## Guest breakpoints

POPS runs the guest exception vector at 0x80000080, so popsdbg puts its own
exception handler in guest RAM (0x80000010..0x57, zero in the BIOS) and
points the vector's spare words at it: a `break` jumps there, anything else
goes on to the BIOS (0xc80) as before. The handler stores the guest EPC at
0x80000050 and spins until the PC writes 0x80000054, then returns with
`rfe`. Only guest k0 is clobbered. While it spins the game is frozen but POPS
runs, so `popsregs` shows the guest exactly as the breakpoint left it.

Translated blocks only check their first two guest words, so a word changed
in the middle of a block would never be seen. popsdbg therefore makes POPS
throw away ALL translated code after every code change: POPS flushes
everything when its code-cache write pointer (scratchpad 0x101cc) is past
0x097b0004 at the next translation. With popsmain stopped at the event entry,
the PC sets the pointer past the limit and clears the cached vector
translation (0x101d4) and the table entries of the vector and the next guest
PC, so that translation comes at once. Same code in every 6.61 build. Expect a
short hiccup while POPS retranslates.

Don't break inside the BIOS exception handler. Verified on PSP-3000 /
pops_03g in Family Feud's vsync loop, 3 runs each: at a block start; in the
middle of a block (0x800229c8); in a branch delay slot (0x800229b8 reports
0x800229b4). All hit with correct registers, frozen reads were identical, and
the game ran on after popsgo.

## Single-stepping

Built on the PC from the breakpoint primitives. At a stop, popsdbg reads the
live registers and decodes the instruction (the original word, not our
break). It then computes the exact next PC: fall-through, branch taken or
not, or the `jr`/`jalr` target. A branch runs together with its delay slot, so
a step never stops in one. It plants a one-shot break there, restores the
current word, flushes once and releases the guest. A step takes about 0.2 s.
Refused: a branch to itself, a next PC in BIOS ROM (step over the call with
popsnext), and coprocessor branches (bc0f etc.), whose condition is not
readable. An interrupt taken during a step runs normally, and the step stops
after it. Verified on PSP-3000 / pops_03g, 3 runs through Family Feud's vsync
loop: every value matches the code (lw, addiu +2, slt, bnez taken, popsnext
over VSync), then popsgo.

## Watchpoints

The Allegrex has the NEC VR5432's debug unit (same DR0-DR15, `mtdr`, `dret`;
DRCNTL decodes identically). Its data breakpoint is documented in the
VR5432 User's Manual vol. 2, chapter 20 (bitsavers
`components/nec/mips/Vr5432-um2_200105.pdf`):

| DBC bit | name | |
|---|---|---|
| 0 | BS | match occurred (status) |
| 1 | BEA | break on address match |
| 3 | AINV | **invert the address match. Never set it: every access breaks and the PSP powers off** (learned the hard way, DBC=0xffffffff) |
| 4 | ASIDM | ignore the address-space ID |
| 17 | BED | also require a data match (DBD/DBDM) |
| 20 | BERD | break on loads |
| 21 | BEWR | break on stores |

DBAM/IBAM bits set = not compared. popswatch uses DBC 0x200012 (writes),
0x100012 (reads) or 0x300012, and DBAM 0xC0000003 on the host address of the
guest word, so any segment alias matches. Unlike the VR5432, word-sized store
matches work. The break is taken a few instructions after the access.

It watches the host address, so every CPU writer is caught: translated stores
that POPS emits inline, its load/store helpers, and POPS's own code. On a hit
popsdbg disarms the watchpoint first. For a hit in a helper it follows `ra`
back into translated code. It finds the guest block through the translation
table, decodes the block's loads/stores with the registers at the hit, and
marks the one whose address is the watched word. One watchpoint at a time (one
DBA). psplink must not write the watched word while it is armed, or its own
thread traps; popspoke and popsbp refuse it. Verified on PSP-3000 / pops_03g,
Family Feud, 3x each: a write through POPS's store helper (sw at 0x800229dc),
a read through its load helper (lw at 0x800229bc), and an inline translated
stack store (sw s0 at 0x80067b54). Not yet seen: a write by POPS without a
guest store behind it (DMA), which is reported as "not a guest instruction".
