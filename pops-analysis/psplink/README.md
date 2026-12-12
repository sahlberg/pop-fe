# psplink for POPS: a debugger for PS1 games on a real PSP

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
| `popsregs` | guest registers the BIOS saved at the last guest exception: **stale** |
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

Complete live guest registers: POPS keeps guest rN at scratchpad
0x10120+4*N and the guest PC at 0x101a0 (pops_03g), but the dynarec pins
some guest registers in Allegrex registers (s7 looked like guest sp); guest
code writes and guest breakpoints (need a dynarec flush), the full 6.61
thread context. If a feature needs a new PSP-side primitive, keep it generic
(move bytes, flush, trap) and put the logic in `pc/`.
