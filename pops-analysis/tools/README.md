# Prep scans — run these BEFORE working on a game that fails under POPS

Every one of these encodes a bug that already cost days to find once.  Running
them takes seconds and occasionally hands you the answer before any hardware
run.  Adidas Power Soccer's root cause would have been the first line of output
from `cdreadscan.py`.

**Scope: the game you are about to work on, and its sibling releases.**  Not the
library — 11,000 discs, almost all of which already work.  A sweep would be
noise, and a "clean" result on a game that works tells you nothing.

## Which of my discs have a known issue?

    python3 scan_known_issues.py DIR

walks DIR and reports every disc image with an issue we have fixed: discs listed in
gamedb's `ppf_fixes` (and whether the PPF is already applied), and any disc containing
the same code as a bug we root-caused.  Unlike the scanners below it is meant for a
whole library, so its code signatures are exact.  When a new bug is solved, add its
unpatched instructions to `SIGS` and `CODE` there; include words the fix changes, so
that a patched disc does not match.  Config-only fixes go in `CONFIG_ISSUES`.

## Disc-agnostic — point at any .bin/.cue today

| tool | checks for | came from |
|---|---|---|
| `cdreadscan.py` | **more than one `CdRead` per position command.**  libcd's `CD_read` skips its own reposition on the first attempt, so read #2 only lands correctly if the drive is still where the last position command put it.  Real hardware satisfies that; POPS does not. | Adidas Power Soccer |
| `cdinit_loop_scan.py` | `CdInit()` called inside a loop — the original developer's workaround for a CD disturbance they hit on real hardware, which POPS then breaks differently | Dukes of Hazzard |
| `initgeom_scan.py` | **InitGeom (or FlushCache) in the frame path.**  PsyQ InitGeom's exception-handler patch calls FlushCache on every call, and under POPS a FlushCache throws away all of the dynarec's translated code.  Called once at boot it is free; called per movie frame it halves the speed (slow FMV, starved XA audio).  Flags InitGeom/FlushCache call sites inside a loop, or whose enclosing function is called from a loop, near MDEC code.  Working games call InitGeom from exactly one place.  A lead: confirm with the pslog v14 code-cache flush counter. | The X-Files |
| `findcode.py` | locates real code in a RAM dump and diffs two dumps — finds code that changed under you | Phantom Menace |
| `slipscan.py` | **CD sector slips in a RAM dump** (`slipscan.py disc.bin ram.bin`): finds every disc sector held in RAM and flags any run where a sector is skipped or repeated, at 2048- or 2044-byte spacing (games that strip a per-sector trailer).  The signature of a late CD interrupt under POPS: it moves to the next sector between libcd `CdRead`'s header read and data read, so the header check passes and one slot holds the following sector.  Under a second for a 2 MB dump; take the dump with popsdbg or pslog. | Heart of Darkness |
| `ppfaudit.py` | branch-in-delay-slot and self-branch defects in a shipped PPF | a DD2 probe that silently ran once |
| `apsverify.py` | delay-slot audit **in both directions** plus disassembly of the patched image.  Run this on every build. | six Adidas builds with undefined control flow |
| `dd2sim.py` | simulates a stub with delay-slot semantics: register clobbers, `$sp` restored | DD2 |
| `lwlpair_scan.py` | **`lwl r; lwr r; nop; LOAD r,off(r)`** — an unaligned pointer load followed, after a one-`nop` gap, by a load through it into the same register.  POPS 3.71+ returns garbage for that load.  Walks every file on the disc.  Fix in place with `mkt_lwlpair.py` (rename the pointer to `$at`, or fill the gap).  Comes from hand-written asm macros (Midway), almost never from a C compiler: zero hits in 20 other games. | Mortal Kombat Trilogy |
| `mkppf_mkt_lwlfix.py` | builds the MKT lwl/lwr fix PPF for ANY release from its .cue (finds TRILOGY.EXE / PSX.EXE, plans with `mkt_lwlpair.py`: $at rename, ori reorder, hoist, far hoist, dead-register rename; refuses skips and overlaps; checks every word against the disc). Template for porting an in-place pattern fix across releases. | Mortal Kombat Trilogy |
| `mkppf_words.py` | writes a PPF from `ADDR=OLD:NEW` word replacements in any PS-X EXE on a raw disc (any directory depth); refuses if the disc does not hold OLD. For ablations and one-off tests. | Monkey Hero |
| `mh_linker.S`, `mkppf_mh_linkfix.py` | Monkey Hero fix: a replacement prebuilt-GPU-stream linker that keeps every 3-word GP0 header (A0 upload, 02 fill) inside one DMA packet, placed in the unreferenced FntPrint body. The script finds linker/offsets/FntPrint on any release, proves FntPrint unreferenced, assembles, checks against the disc, writes and reads back the PPF. | Monkey Hero |
| `tcbregs.py` | prints every guest register from a RAM dump, out of the BIOS TCB (`*(0x80000108)` -> regs at +8).  With a spin gate and interrupts on, that is the register state AT the gate. | Mortal Kombat Trilogy |
| `r3ktrace.py` | offline R3000 emulation from a dump: load delays, lwl/lwr, BIOS memcpy HLE, CALL and I/O log, `--window a:b` prints every instruction with load/store values.  `--gte-nop` (GTE ops do nothing instead of stopping), `--watch-value V` / `--watch-addr A` (stop at / log stores), `--poke-at PC=ADDR:VAL` (fake an ISR clearing a busy flag), `--dump-ram`. Cannot reproduce POPS bugs; it is the map of what SHOULD run. | Mortal Kombat Trilogy |
| `pslog_build.sh` / `psp_install.sh` | build a PPF variant with its own XMB title / install it with a FAT check+repair before and after.  The hardware-run loop of the `pops-hang-hunt` skill. | Mortal Kombat Trilogy |
| `f1verify.py` | audits a generated Formula One PPF by disassembly: every nop'd word really was a branch, no delay-slot violation either way, the `jalr` untouched, `$sp` restored, and all overlays agreeing on one vector address that lies inside the resident boot EXE | Formula One 99/2000 |

## Single-game artefacts — need `PM_EXE=` or a small edit

| tool | checks for | came from |
|---|---|---|
| `ioscan.py` | hardware-I/O inventory **including pointer-based access** (`lui 0x1f80` alone sees almost nothing) | Phantom Menace |
| `gtescan.py` | GTE inventory + results read too soon after issue, i.e. reliance on the hardware interlock | DD2 |
| `spinloops.py` | tight busy-waits polling an I/O status bit.  **Verify every hit by disassembly** — it assumes any `lw off(base)` with a plausible offset is an I/O access, and on Brian Lara Cricket 2 of 3 hits were ordinary array loops through a game structure pointer.  The real one there was a DMA-CHCR busy-wait that is bounded by a 0x10000 counter. | Phantom Menace |
| `negoff.py` | negative offsets through a scratchpad base — harmless on hardware, corrupts POPS's own scratchpad | Phantom Menace |
| `exec_check.py` | does the game execute from, or DMA into, the scratchpad | Phantom Menace |
| `classify2.py` | classifies every `lui rt,0x1f80` as scratchpad vs I/O by walking the register forward | Phantom Menace |
| `memmap.py` | RAM usage: static refs, zero holes, heap init — where a stub can safely live | Phantom Menace |

## Scan every executable, not just the boot one

`cdreadscan.py` now walks the whole ISO for `PS-X EXE` magic.  Mortal Kombat
Trilogy's boot executable is a 212 KB **loader** at 0x80100000 with 74 jump
targets down at 0x80040000; the real program is `TRILOGY.EXE`, a separate 700 KB
overlay at 0x80010000.  Scanning only the boot EXE would have missed the entire
game.  Assume overlays until you have checked.

Related trap: the single-game scanners hardcoded `TADDR = 0x80010000`.  MKT
loads at **0x80100000**, so every address they printed would have been 0xF0000
out.  They now read the load address from the PS-EXE header — but check any
scanner you add.

## Read the output honestly

`cdreadscan.py` prints **NOT ANALYSABLE** when it could not run the check, which
is different from finding nothing.  It only recognises the non-blocking
`while (CdReadSync(1,0) > 0)` poll; measured 2026-09-02 across the working
directory, every game there links PSY-Q libcd yet only the three Adidas discs
were analysable.  Anchoring on `CD_read` itself was attempted and abandoned —
the function is locatable, but deriving the public `CdRead` from it by
call-graph shape did not converge (four rules, four wrong answers; see the
docstring).  Get ground truth for two or three more games before retrying.

## Porting a known-good PPF to sibling releases

`f1port.py` is the worked example.  A release family shares a build, so a fix
located by *instruction pattern* rather than by address ports across the whole
family for free — F1 99's four boot branches and 36 overlay-exit vectors were
found in fourteen releases across F1 99, F1 2000, F1 2001 and Formula One
Arcade -- including a Japanese disc, a Russian one and two betas -- of which
only two are hardware-verified.

Two rules it earned:

  * **Regenerate the reference and diff it.**  `f1port.py --verify` rebuilds the
    hand-made, hardware-verified `SLUS-00870.ppf` from scratch.  Read the diff
    carefully rather than by its headline: `only-shipped 0` is the property that
    matters, and the residual differences turned out to prove the shipped patch
    is self-inconsistent about a register nobody reads.  See `../F1.md`.

  * **An encoding that works for the reference may not port.**  PPF-Studio's
    2-word form relies on `B + 0x18 < 0x8000`.  True for F1 99 (`B = 0x2f00`),
    false for F1 2000 (`B = 0xbf00`), where it would sign-extend negative and
    read the wrong address.  Check the constants, do not copy the shape.

  * **Work out what the magic address *is*.**  "A fixed address in the resident
    boot EXE" was good enough to port the patch and wrong enough to mislead.
    Dumping the words around it showed the literal `PS-X EXE` -- it is the
    loader's PS-EXE header buffer, and the vector is its `t_addr` field.  That
    turned a constant into two invariants (`PS-X EXE` magic present,
    `t_addr == base + 0x800`) that `f1verify.py` now checks on every release.
