---
name: pops-hang-hunt
description: Blueprint for getting live telemetry out of a PS1 game running under POPS on a real PSP -- a USB listener on the PC (usbhostfs_pc), a kernel plugin on the PSP (pslog.prx: log drain, heartbeat, hang watchdog, on-screen beacon, RAM dumps) and a log ring the game itself writes (added with a PPF) -- and the gate-bisection method that uses it to find exactly where a game hangs or kills the PSP. Use when a PS1 game built with pop-fe hangs, freezes, black-screens or powers the PSP off, or whenever you need to see what a game is doing on real hardware.
---

# Telemetry from a PS1 game running under POPS on a real PSP

A game that fails only on real PSP hardware can't be debugged by guessing. Emulators
(DuckStation included) do not reproduce POPS's bugs, so the evidence has to come
off the PSP while the game runs. This skill is the blueprint for building that
channel for **any** game. Part A is the telemetry itself. Part B is the method
that used it to find Mortal Kombat Trilogy's bug: one instruction POPS executes
wrongly, located across ~6,000 instructions in eight hardware runs. B7 is the second
worked case, Eggs of Steel: two independent POPS faults (an MDEC DMA that never
completes, then a CD completion POPS delivers re-entrantly), found with DMA/MDEC
samplers and a CD command/callback log in five runs.

**The rule underneath everything:** build a channel to observe the running system
first, then measure, and only then theorise.

---------------------------------------------------------------------------------
# PART A -- THE TELEMETRY BLUEPRINT
---------------------------------------------------------------------------------

## A1. What you build

```
   PS1 GAME (patched by a PPF)        PSP KERNEL PLUGIN (pslog.prx)        LINUX PC
   ---------------------------        -----------------------------        --------
   hooks in the game's code           drain thread, ~1 ms poll  ------USB----> usbhostfs_pc
     write 16-byte records    ---->   copies new records raw              rootdir = host0:
     into a log ring in       (reads    to host0:/ps1log.bin                ps1log.bin
     dead space of PS1 RAM    PS1 RAM   heartbeat thread, 1/s               pslog.txt
     {'PSLG',head,size,1}     directly) watchdog thread (hang detect)       ram15/ram60.bin
                                        beacon (timer interrupt)            hang.txt, hang_*.bin
                                        dumps on hang                   -> pslog_decode.py
```

- **PC:** `usbhostfs_pc` from psplinkusb. It serves a directory as `host0:` over USB.
- **PSP:** `pslog.prx`, an ARK CFW plugin loaded with POPS. It starts the USB
  host-filesystem driver itself, so no PSPLink is needed. It reads the guest's RAM
  directly: POPS keeps PS1 RAM at PSP address `0x09800000`.
- **Game:** a PPF adds a log ring plus small hook stubs in memory the game never
  uses. The game logs exactly what you choose, at the moment it happens, and the
  plugin ships it out.
- Even with no game-side logging at all, the plugin still gives you a heartbeat,
  healthy RAM snapshots, hang detection, full dumps on hang, and the beacon. Set
  that up first.

## A2. One-time setup

### Prerequisites
- A PSP running **ARK CFW** (any model; on a PSP Go see the `ef0:` note below), a USB cable,
  and a Linux PC with `libusb-1.0` development headers.
- The **pspdev toolchain** (https://github.com/pspdev/pspdev). Here it lives in
  `/data/sahlberg/PSP/pspdev`, and builds run with
  `PATH=/data/sahlberg/PSP/pspdev/bin:$PATH`.
- **psplinkusb** (https://github.com/pspdev/psplinkusb). Here it is checked out at
  `/data/sahlberg/PSP/psplinkusb`.
- **pop-fe** to build EBOOTs, and the `pops-analysis/` tree in this repo.

### PC listener: `usbhostfs_pc`
```
cd psplinkusb/usbhostfs_pc && make          # needs libusb-1.0; pspdev/bin also ships one
sudo cp 50-psplink.rules /etc/udev/rules.d/ && sudo udevadm control --reload
#   rule: SUBSYSTEM=="usb", ATTR{idVendor}=="054c", ATTR{idProduct}=="01c9", MODE="0666"
```
Run it **before** starting the game, in the background, from the directory whose
subdirectory should become `host0:`:
```
cd pops-analysis/pslog && usbhostfs_pc -n host-<game>    # -n: daemon mode, no shell
```
Everything the plugin writes to `host0:/x` lands in `pops-analysis/pslog/host-<game>/x`.

### PSP side: `usbhostfs.prx`
```
cd psplinkusb && make -f Makefile.psp        # builds usbhostfs/usbhostfs.prx (PSP_FW_VERSION=271)
```

### PSP side: `pslog.prx`
The source is `pops-analysis/pslog/main.c` (~1080 lines, v8).
```
cd pops-analysis/pslog && PATH=/data/sahlberg/PSP/pspdev/bin:$PATH make
```
It is a kernel module (`PSP_MODULE_INFO("pslog", 0x1007, 1, 0)`) built with
`USE_KERNEL_LIBC/LIBS` and linked against `pspsystemctrl_kernel` plus the
`*_kernel_660` thread, sysmem and loadcore libraries. Its parts:

| part | what it does | why it is built that way |
|---|---|---|
| USB bring-up (main thread, prio 0x40) | loads `flash0:/kd/usb.prx` if `sceUSB_Driver` is absent; loads `ms0:/seplugins/usbhostfs.prx`; finds `sceUsbStart`/`sceUsbActivate`/`sceUsbGetState` with `sctrlHENFindFunction` (NIDs `0xAE5DE6AF`/`0x586DB82C`/`0xC21645A4`); starts `"USBBusDriver"` and `"USBHostFSDriver"`; activates PID `0x1C9`; retries `sceIoOpen("host0:/pslog.txt")` every 0.5 s until the PC answers | a plugin cannot assume PSPLink; the retry loop means it does not matter which comes first, the PC listener or the game |
| setup log | every step appends to `ms0:/seplugins/pslog_status.txt` | diagnosable without USB: read it first when nothing arrives on the PC |
| ring discovery | scans PS1 RAM (`0x09800000`, 2 MB, any word alignment) for `w0='PSLG'`, `w3=1`, `w2` a power of 2 ≤ 4096, **`w1` (head) ≠ 0**. v8: draining starts at `head − size` (whatever is still in the ring), not at `head` | no addresses are compiled in, so one plugin serves every game. The ring becomes visible with its first record. v7 started at `head`, so a game that logged a burst and then hung before the next scan left `ps1log.bin` empty (EoS run 2) |
| drain thread (prio 0x0C) | whenever head ≠ tail: writes a batch stamp `{0xFE<<24\|batch, PSP µs, head, vcount}` and then the new records **raw** to `host0:/ps1log.bin`; otherwise sleeps 1 ms | no formatting on the PSP. 1 ms latency because a dying PSP takes the unsent tail with it |
| heartbeat (main thread, 1/s) | appends to `pslog.txt`: ms, vcount, a sampled RAM checksum, the PS1 vector words at `0x80000080`, the ring address/head/tail, user threads with status and run clocks | shows the system is alive and the plugin is draining |
| reference dumps | `ram15.bin` (PS1 RAM at 15 s); at 60 s, if no hang yet, `ram60.bin` + `ref_kram.bin` | healthy states to diff a hang against |
| watchdog (prio 0x0A) | arms 25 s after POPS appears; every 250 ms takes a sparse signature of PS1 RAM (every 16th word); if it is unchanged for **4 s**: hang. Paused while a system dialog thread (`SceDialog*`, `ScePafJob`: the HOME menu) exists; the hang handler suspends only non-`Sce*` user threads | a running game changes RAM every frame (stack, pad buffers, ordering tables) |
| hang report | thread snapshots A and B 1 s apart (status, wait object, run clocks, kernel debug status), suspends all user threads (POPS), snapshot C, writes `hang.txt` to host0 only. v8: from the moment a hang is declared, **nothing is written to ms0:** (`g_no_ms0`) | A vs B tells POPS spinning (clocks rise) from blocked (and on what) from gone. Suspending makes the dumps consistent. In v7 the ms0 copy of hang.txt, written after POPS was suspended, blocked forever: beacon blue for minutes, memory-stick LED flashing, no dumps (EoS run 2) |
| hang dumps | `hang_ps1ram.bin` (2 MB), `hang_scratch.bin` (PSP `0x00010000`, 16 KB), `hang_vram.bin`, `hang_kram.bin` (`0x88000000`, 4 MB), `hang_uram.bin` (`0x88800000`, 24 MB), then `hang_dumps.txt` | all copied through a bounce buffer; each region is logged to ms0 **before** it is read, so a crash names its culprit |
| beacon (kernel alarm, 100 ms, interrupt context) | paints a 32×32 square at the top left (pixels 8..39) of the displayed framebuffer, blinking at 1 Hz | timer interrupts outlive threads, USB and the memory stick: the last instrument standing. Only visible once POPS stops repainting |

**Never read PSP `0x88400000..0x88800000`** (the partition POPS locks) or the Slim's high
32 MB. One read there killed the whole PSP.

### Installing on the PSP
- Copy `pslog.prx` and `usbhostfs.prx` to `ms0:/seplugins/`.
- Add this line to ARK's `PSP/SAVEDATA/ARK_01234/PLUGINS.TXT`:
  `pops, ms0:/seplugins/pslog.prx, on`
  On a **PSP Go** the plugin may need to live on `ef0:`. Check both paths, and remember
  that "listed" in the plugin manager is not the same as enabled.
- The plugin loads for **every** PS1 game until that line is removed or set `off`.
  Keep a backup of the original file (here: `pops-analysis/pslog/PLUGINS.TXT.orig`).

### Verify the pipeline with an unpatched game first
1. Start `usbhostfs_pc`, connect the cable, and start any PS1 game. The PSP must **not**
   be in USB mode: mass-storage mode takes the memory stick away from POPS.
2. Within a few seconds `pslog.txt` should start growing with one `hb` line per second.
   At 15 s `ram15.bin` (2 MB) appears.
3. If nothing arrives, read `ms0:/seplugins/pslog_status.txt`. It shows which step failed.
4. Measured on a Slim: bulk writes run at 3–11 MB/s, and a heartbeat write takes 0.2–0.5 ms.
   The game is unaffected.

## A3. Making the game log: the guest side

The game writes records into a ring in its own RAM. Everything is added by a PPF.
A complete, hardware-proven example is `pops-analysis/tools/mkppf_mktpslog.py`
(Mortal Kombat Trilogy). Copy it, then replace its addresses with your game's.
Two smaller compiled-C examples from Eggs of Steel:
- `mkppf_eospslog.py`: a periodic **sampler** of hardware registers (DMA0/1, MDEC1)
  plus a **freeze-on-stall** trap; its mini assembler (`Asm` with `label`/`br`/`done`)
  is self-contained.
- `mkppf_eoscdlog.py`: a **CD command/callback log** for any game using Sony libcd
  (see A3 "Recipe: the libcd CD log"). It is the first thing to build for any CD symptom.

### The contract with the plugin
```
ring+0x00  'PSLG' = 0x474C5350      magic
ring+0x04  head                      records ever published (0 = ring not yet discoverable)
ring+0x08  size                      number of slots, power of 2 (8..16 is plenty at 1 ms)
ring+0x0C  1                         version
ring+0x10  slot[size] of 16 bytes:   w0 = tag<<24 | seq   (seq = head at write time)
                                     w1, w2, w3 = whatever this tag means
```
- The PPF presets the header in the executable image with head 0 and empty slots.
- A record is published by filling its slot **first** and incrementing head
  **last**.
- Tags 1–12 are already used (see A4); 0xFE is reserved for the plugin's batch stamps.
- Total size is `16 + 16*size` bytes. MKT used 8 slots, 144 bytes.

### Where to put the ring and the code: dead space
Everything the PPF adds must go where the game never reads or writes.
- **Best:** library debug strings that only error paths print (Sony libcd/libgpu
  messages such as `"CD timeout: "`). Assert that the bytes really are ASCII text
  before overwriting them. MKT used nine fragments, 215 words, between `0x80099628` and
  `0x80099a84`, with its counters at `0x80099b00`, inside a GPU-timeout string.
- Never treat "zero and unreferenced" or "nothing `jal`s to it" as proof. Functions
  are reached through pointers, and zero-filled areas are often BSS tables
  (MKT: `0x800b4ec8`). Prove a region is dead before parking anything there. Freeze
  probes (`tools/inline_freeze.py`) are written *inline* over code that never
  returns, so they need no cave at all.
- A handful of words for flags and counters: low RAM `0x20..0x5c` was zero and
  unused in every MKT dump (only checked for MKT; verify per game).

### Mapping addresses to disc offsets
For the main executable at sector `LBA` with load address `t_addr` (from the
PS-X EXE header, offset `0x18`), on a MODE2/2352 image:
```
file_off  = va - t_addr + 0x800
image_off = (LBA + file_off // 2048) * 2352 + 24 + file_off % 2048
```
`mkppf_mktprobe14.va_to_image()` does this. Set its `TADDR`/`LBA`/`IMG` for your
game, and find `LBA` by walking the ISO9660 directory (see `tools/lwlpair_scan.py`'s
`iso_files()`). Data written across a sector boundary must be split, and
`records()` handles that. `ppf.encode(path, desc, recs)` writes the PPF.

### Writing one record (the core sequence)
Mask guest interrupts while writing, so an interrupt that also logs cannot race
the head. `$at` holds the old SR. The registers used must be dead at the hook
point (see "register rules" below).
```
    mfc0  $at, $12            # SR
    addiu $t0, $zero, -2      # (fills the mfc0 delay)
    and   $t0, $at, $t0
    mtc0  $t0, $12            # IEc = 0: guest interrupts off
    lui   $t0, %hi(RING)
    addiu $t0, $t0, %lo(RING)
    lw    $t1, 4($t0)         # head
    nop                       # load delay
    andi  $t2, $t1, SIZE-1
    sll   $t2, $t2, 4
    addu  $t2, $t2, $t0       # slot = ring + (head % SIZE)*16; record at slot+16
    sw    <w1>, 20($t2)
    sw    <w2>, 24($t2)
    sw    <w3>, 28($t2)
    lui   $t0, TAG<<8         # TAG<<24
    or    $t0, $t0, $t1       # | seq
    sw    $t0, 16($t2)        # w0
    addiu $t1, $t1, 1
    lui   $t0, %hi(RING)
    addiu $t0, $t0, %lo(RING)
    sw    $t1, 4($t0)         # head++  == publish
    mtc0  $at, $12            # restore SR
```

### Hook types
**1. Call-site breadcrumb** (the workhorse): which call sites ran, and with what arguments.
Replace the game's `jal X` with `jal stub`, keeping its delay slot. The game's own
`jal` sets `$ra = site+8`, which identifies the site for free.
```
stub:    lui   $t4, %hi(X)
         j     mark
         addiu $t4, $t4, %lo(X)     # delay slot
mark:    <record: w1=$ra, w2=$a0, w3=$a1, tag 5>
         jr    $t4                  # tail-call X: it returns straight to the game
         nop
```
For a `jalr $rN` site the stub is `j mark` / `addu $t4,$rN,$zero`. One `mark` routine
serves every site. `pslog_decode.py` prints tag 5 as `MARK <name>`, using a per-game
`MARKS = {site: name}` dictionary.

**2. Exception-vector hook:** every guest interrupt (or every exception) with
`Cause`, `I_STAT` (`0x1F801070`), `EPC` and `$ra`. POPS honours a hook on the
general vector `0x80000080`, as proven on hardware. Install it **at runtime**,
from a hook that runs once, with interrupts masked:
- copy the 4 original vector words into the handler's tail;
- write `j handler` / `nop` at `0x80000080`.
The handler may only use `$k0`/`$k1` freely. Park `$t0`/`$t1` in two dead words and
restore them, log, then fall into the copied original words. To log interrupts only,
test `Cause & 0x7C == 0`. MKT's `MKT_ALLEXC=1` logs everything, so a `break`,
`syscall` or address error shows up.

**3. Mid-function hook:** log local state at an arbitrary instruction, such as a
loader's epilogue. Overwrite one instruction with `j stub`, then in the stub: save
the temporaries, log, restore, execute the **displaced instruction**, and `j back`.
The overwritten word must not be a branch, a delay slot or a branch target.

**3b. Sampler:** hook a call site in the loop that runs *while the game is failing*
(EoS: a callback-driven movie decoder leaves the main thread spinning in a pad-read
loop, so the sampler went on that loop's `jal`). Log every Nth call, and only when a
watched value changed, so a stall makes the log go quiet. EoS run 1 put the sampler
on a loop the failing movie never reached and learned nothing: check from a dump or
trace that the site actually runs in the failure state.

**3c. Freeze-on-stall:** when the game keeps changing RAM during the failure (audio
streaming, vsync counters), pslog's watchdog never fires and you get no dumps. Make
the sampler count consecutive "nothing changed and channel still busy" checks; at a
limit, log the key registers once more, mask interrupts and spin. The guest goes
still, and the watchdog dumps exactly the stuck state.

**4. Flags and counters in dead words:** an *arm* flag set by one hook and tested by
another. This is how you log, or trap, only after a specific event, e.g. "the first
frame of the fight".

### Register rules (where most probe bugs come from)
- **At a call site in compiled C**, `$at`, `$t0..$t9` are dead (caller-saved
  temporaries). `$a0..$a3`, `$v0/$v1`, `$s*` and `$ra` must survive.
- **In hand-written assembly** (MKT's Midway code) nothing can be assumed: globals sat
  in `$t4..$t7`, and `$ra` was used as a temporary. Save whatever you use to dead words
  and restore it in the branch delay slot on every path (see `agate_stub`).
- **Delay slots:** a branch's delay slot always executes. A load's result is not
  available to the next instruction. A stub fragment must never end with its bridging
  `j` inside a branch delay slot (`tools/ppfaudit.py` checks this).
- Never hook the entry of a function an ISR can reach. Hook its call sites instead,
  because entry hooks have hard-locked the PSP. Keep hooks cheap: a probe must not
  dominate the CPU.
- Use the stub assembler `mkppf_mktprobe14.Asm` (labels, `br`, `jmp`) with
  `finish()`/`place()`. It splits stubs across dead fragments only at legal points.

### Verify before it goes on hardware
1. `tools/ppfaudit.py <ppf>`: delay-slot and branch-into-stub defects.
2. Apply the PPF to a copy of the image and **disassemble every patched word**
   (`dd2verify.dis`).
3. Optional: run the patched code in `tools/r3ktrace.py` (Part B).
4. Do **not** use DuckStation as a gate or as evidence. It is a near-exact model of a
   real PS1, so it can never show the POPS inaccuracy being hunted; the user puts
   little value in its results. Reading reference values out of a DuckStation
   savestate (`tools/eos_state.py`) is fine, but say that is where they came from.

### Recipe: the libcd CD log (tags 11 and 12)
Every Sony-libcd game has the same two choke points, so this log is cheap to build:
- **Commands:** find every `jal CdControl` (and `CdControlF`/`CdControlB` if used) and
  replace each with `jal stub_cd`. The stub logs `$ra` (= site+8), `com` (`$a0`) and
  the four parameter bytes at `$a1` (0 if `$a1` is NULL), then tail-calls CdControl.
- **Callbacks:** the CD interrupt handler loads the user callbacks from two globals
  (CdSyncCallback = slot A, CdReadyCallback = slot B; EoS `0x80072FA8`/`0x80072FAC`)
  and calls them with `lbu a0,(sN)` / `jalr v0` / `addiu a1,..` (the result pointer
  in the delay slot). Search for loads of those globals followed by `jalr v0` (EoS has
  8 sites in 4 dispatch functions), and replace each `jalr v0` with `jal stub_cb`. The
  stub logs `$ra`, the interrupt type (`$a0`), the result bytes, and jumps to `$v0`.
- Mind which function each dispatch site is in. EoS had dispatchers in the **ISR**
  (0x8004a5ac) and inside **CdControl's own call tree** (0x800499c0, CD_cw, which polls
  for the answer). A callback logged from the second kind ran *synchronously inside
  CdControl*, which matters (see B7).
- The decoder needs a per-game set of slot-A sites (`CB_SYNC`) to label the slots.


### Decoding
```
python3 pops-analysis/pslog/pslog_decode.py ps1log.bin > decoded.txt
```
- Batch stamps print as `@ <ms>`.
- `LOST n` means the ring overran before a drain. Enlarge the ring or log less.
- `TORN` means a slot was overwritten while it was being copied.
- `N records, 0 lost, 0 torn` means the stream is complete.
- Add a branch for any new tag and a `MARKS` entry for every breadcrumb site.

## A4. Tags already defined in the decoder

| tag | record (w1, w2, w3) | written by |
|---|---|---|
| 1 | frame, CD DMA destination, `0x10000\|words` | CD DMA kick hook (Phantom Menace) |
| 2 | `Cause<<16 \| I_STAT`, EPC, `$ra` | exception-vector hook |
| 3 | `com`, param bytes, caller `$ra` | `CdControl` entry hook |
| 4 | `file<<24 \| size`, destination, caller `$ra` | file-loader epilogue |
| 5 | `$ra` (= site+8), `$a0`, `$a1` | call-site breadcrumbs |
| 6 / 7 | DMA1 (MDEC out) / DMA0 (MDEC in): MADR, BCR, CHCR | EoS sampler |
| 8 | MDEC1 status, game slice word, VSync count | EoS sampler |
| 9 | game CD request: status, channel mask, sectors | EoS sampler/freeze |
| 10 | DPCR, DICR, `I_STAT<<16 \| I_MASK` | EoS freeze |
| 11 | `$ra` (= site+8), `com`, param bytes 0..3 | libcd CdControl call sites |
| 12 | `$ra` (= site+8), interrupt type, result bytes 0..3 | libcd callback `jalr` sites |
| 0xFE | PSP µs, head, vcount | the plugin's batch stamp |

## A5. The hardware run loop

1. **Build** each variant with its own title:
   `pops-analysis/tools/pslog_build.sh <disc.cue> <variant.ppf> "GAME [VARIANT]" <outdir>`
   It patches a copy of the data track, runs pop-fe and retitles `PARAM.SFO`. pop-fe
   builds are **serial**, so never run two at once. Put `<outdir>` under
   `pops-analysis/pslog/builds/`: `/tmp` has a quota, and a 700 MB disc copy fails
   there with EDQUOT.
   A patched image no longer matches the gamedb hash, so pop-fe will not apply the
   game's registered `ppf_fixes`. Fold anything you need from them into your own PPF.
2. **Install** with `pops-analysis/tools/psp_install.sh <EBOOT> <FOLDER>`, with the PSP in USB mode. It
   checks and repairs the stick's FAT before copying (crashes leave it dirty),
   byte-compares the copy, and checks again. Give every variant its own folder.
3. **Run:** the PSP leaves USB mode, the cable stays in, `usbhostfs_pc` is running, and
   the tester plays to the failure point. The HOME menu pauses the guest. pslog v7 and
   later treat that as a deliberate pause, and never suspend system (`Sce*`) threads.
   v6 and earlier fired the watchdog after 4 s in the HOME menu. They then suspended
   the menu's own threads, so the menu froze, a reset never finished, and the PSP had
   to be power-cycled. Keep the game out of its attract/demo mode, which can
   trigger your probes. The tester reports what was on screen, the audio, the beacon
   colours, and whether the PSP powered off.
4. **Collect:** decode, then move every file into an archive directory named for the outcome
   (`run17-gate4-dies/`) so the next run starts clean. Make sure you know which build
   produced a log before reading it.
5. **Repeat** important results. One run is an anecdote.
6. **A run with no hang still has data.** If the game keeps running in a broken state
   (EoS: music loop, no video), the watchdog never fires. The log, `ram15.bin` and
   `ram60.bin` are the evidence; `ram60` is taken while the game is stuck.

### Reading the beacon
| square (top left, 1 Hz) | meaning |
|---|---|
| none, or frozen mid-blink | PSP interrupts are dead: the whole PSP died. It powers itself off later. |
| GREEN | interrupts and the watchdog alive; no hang (yet) |
| BLUE | the watchdog detected a hang and is writing the report and dumps |
| WHITE | everything is written. The run is over: switch off. |
| RED | interrupts alive, but the watchdog thread hasn't run for >1 s: threads are starved |

### Files after a run
| file | contents |
|---|---|
| `ps1log.bin` | raw ring records and batch stamps, for `pslog_decode.py` |
| `pslog.txt` | heartbeat, one line per second |
| `ram15.bin`, `ram60.bin`, `ref_kram.bin` | healthy PS1 RAM at 15 s and 60 s; PSP kernel RAM at 60 s |
| `hang.txt` | `HANG uptime_ms still_ms sig vcount`, modules, thread snapshots A/B/C |
| `hang_ps1ram.bin` | PS1 RAM at the hang, offset = guest address & `0x1FFFFF` |
| `hang_scratch.bin`, `hang_vram.bin`, `hang_kram.bin`, `hang_uram.bin`, `hang_dumps.txt` | the rest of the dumps, and their log |

---------------------------------------------------------------------------------
# PART B -- USING IT TO FIND WHERE A GAME FAILS
---------------------------------------------------------------------------------

## B0. Before any hardware run
- Read `pops-analysis/POPS-PLAYBOOK.md`, section 0.
- Run the scanners in `pops-analysis/tools/` (`README.md` lists them) on the game and
  its sibling releases, not the whole library. **Always include `lwlpair_scan.py`.**
  Each scanner encodes a root cause that cost days to find once.
- Ask: does an older POPS work (a POPS regression)? Does it fail on Vita? What do
  other players report?

## B1. Coarse: baseline and ablations
- Vanilla game, plus exception logging. Learn the signature: does the beacon go
  blue/white (the guest hung, the PSP is alive) or freeze (the PSP died)? What were the
  last records?
- Ablate whole subsystems, one build each: no CD audio, no display list, and so on. A
  failure that persists clears the subsystem.

## B2. Breadcrumbs give a lower bound only
Mark the main loop's call sites. The last mark before death says the failure is
**after** that point, not that it is **in** the next function. Code with no breadcrumb may
run in between. Confirm with gates.

## B3. Arm on an event, trap, gate
- **Arm** a flag at a unique event (MKT: the first fight frame's draw call). Before
  arming nothing changes, so menus and loading run untouched.
- **Trap** = spin forever at a site. With interrupts masked, the guest is frozen solid.
  With them **enabled**, its interrupt handlers and POPS's own background work keep
  running. If the PSP survives an interrupts-on trap, the killer is main-thread
  guest code after the trap.
- A spinning guest stops changing RAM, so **the watchdog dumps memory at exactly the
  trap point** (blue, then white). That dump is your snapshot for offline work.
- A **gate** is a trap at site S that trips the first time S is reached after arming:
  - the PSP **survives**: the killer is **after** S;
  - the PSP **dies**: the killer is **before** S;
  - each run halves the window.
  `mkppf_mktpslog.py` builds gates from the environment: `MKT_GATE=site:target` for C call
  sites, `MKT_AGATE=site:target` for hand-written assembly (it parks `$t0` in a dead
  word).
- **First-hit ambiguity:** a site that runs several times per tick trips on its
  first run. Choose sites whose first execution is where you want to cut.
- **Hardware can take a different path** from your emulator on data-dependent
  branches. When a gate contradicts the trace, find the branch whose input could
  differ, and gate its *other* path, which is only reachable if the hardware went
  that way.

## B4. Offline emulation gives the gates an address map
`pops-analysis/tools/r3ktrace.py` is an R3000 interpreter. It handles load delays,
`lwl`/`lwr`/`swl`/`swr`, the BIOS A0/B0/C0 memcpy/memset/bzero HLE, and it logs CALLs and
named I/O accesses. It stops on GTE, syscall or an unmapped access.
```
python3 r3ktrace.py hang_ps1ram.bin hang_scratch.bin --pc <resume pc> --sp .. --gp .. \
    --reg s0=.. --stop <addr> --max 100000 [--io 0x1f801814=0x1c000000] [--window a:b]
```
- Start it from a trap dump. Take the registers from `tcbregs.py` or from the code at
  the trap site.
- Use the `CALL` timeline to pick gate sites by instruction index.
- `--window a:b` prints every instruction plus every load and store value in that range.
- It models a *correct* CPU, so it cannot show a POPS bug. It shows what *should*
  run, so the gates can find where the hardware departs from it.

## B5. At the culprit: read state, re-execute, discriminate
- `pops-analysis/tools/tcbregs.py hang_ps1ram.bin` prints the guest registers.
  The BIOS saves them in the current TCB (`*(0x80000108)` → regs at +8) on every
  interrupt, so with an interrupts-on gate they are the gate's registers. Cross-check
  against the game's own stack copies.
- A value the real instruction **cannot** produce means POPS executed it wrongly. MKT:
  `0x0000ffff` from a sign-extending `lh`, where memory held 0.
- **Re-execute in the spin path.** The guest never resumes, so every register is free.
  Re-run the suspect loads before spinning and store the results in dead words. The
  dump then shows "what the game got" next to "what memory says" (`MKT_AGATE_PROBE`).
- **Discriminate** with paired candidate fixes whose predictions are opposite. MKT:
  - "re-translate the code every frame" (cures stale code only) failed;
  - "an equivalent instruction sequence" (cures mis-execution only) worked.
  Then build single-feature variants to learn the exact trigger.
- **Generalise:** scan for every instance, patch them in place with a
  semantics-preserving rewrite (check liveness, branch targets and delay slots), and
  verify by emulation: the patched code must make the same stores, calls and I/O.
  Then play-test. Ship as a PPF only, keep the audio, and add the pattern as a new
  scanner in `tools/`.

## B6. Pitfalls that cost real time
- A probe that dominates the CPU, or hooks an ISR-reachable entry, changes or kills the
  thing being measured.
- Never use a counter as a sentinel (0 is a valid count): give each latch its own flag.
- `grep` misses things in disassembly dumps. Search with Python whenever a conclusion
  depends on the result.
- "The last breadcrumb was X" is a lower bound, not a location.
- Stub bridging inside a delay slot makes a loop run once: run `ppfaudit.py` every time.

## B7. Second worked case: Eggs of Steel (SLUS-00751), five runs

Symptom: a black screen after the logos while the FMV's audio plays. Closed unsolved in
September; solved on 2026-12-09 with ten instructions.

1. **Run 1:** sampler on the wrong loop, so nothing was logged. See 3b.
2. **Run 2:** freeze-on-stall fired, but v7's ms0 write blocked the dumps. Hence pslog v8.
3. **Run 3:** the sampler showed DMA1 (MDEC→RAM) busy forever, and the dump showed what
   happened. The game asked for 1440 words (5760 bytes = **7.5** macroblocks: half of
   a 240-line picture column); POPS wrote 6144 bytes (**8** macroblocks) and never
   completed. **POPS moves MDEC output in whole macroblocks.** Fix 1: each slice is a
   whole column (geometry shifts → 0, placement shifts → 0, triple → double buffering
   so the buffers still fit). Always compare **registers + memory against the
   request**: "wrote more than asked and never finished" pins the emulator to the byte.
4. **Run 4, fix 1:** the intro video played, then a hard hang with the CD request at
   status 1 and last command Setmode, while POPS's own CD state was clean. The user
   read this as a regression ("before, at least the audio played"). It was not:
   - **check "vanilla got further" against the disc.** A sector census by subheader
     submode (audio/video/data per channel) showed the intro's request held 1206 video
     sectors and *no* audio. The first audio sector came after the request ended.
     Vanilla's "music" was the drive running away past a game frozen on frame one.
   - A fix that gets further **exposes** the next fault; it doesn't create it.
5. **Run 5, CD log (A3 recipe):** the last events were Setmode → its callback (ISR
   dispatcher) → **Getstat issued from inside that callback** → a callback from the
   dispatcher **inside CdControl** → silence. The game's callback holds a lock
   (request word0 bit31) and sends Getstat as a settle delay if Setmode finished within 3
   vblanks. POPS answers single-phase commands at once, so libcd delivered the Getstat
   completion inline, nested inside the locked callback, which returned without acting.
   Nothing was ever issued again. Two-phase commands (Pause, SeekL) are immune, because
   their completion comes later via the ISR. Which load gets caught varies, because
   the branch is a race with a timestamp store. Fix 2: `sltiu v0,v0,3` → `sltiu v0,v0,0`
   (skip the settle wait). **Signature to recognise:** request stuck "in progress",
   POPS showing nothing un-acked and no error, and the last callback logged from a
   dispatch site inside CdControl's call tree.
6. **Run 6 (fix 1 + fix 2 + log):** video, audio and gameplay all work.

**Porting to sibling releases** (Hello Charlie!!, SLPM-86083): extract both executables
and, for every fixed address, search the other one for the ±12 surrounding words with
`j`/`jal` targets and 16-bit immediates masked. Require exactly one match and the
original word at the site. Then compare per-function counts of each patched
instruction kind, so no extra site is missed.

**Shipping:** `tools/mkppf_words.py <cue> ppf/<ID>-psp.ppf <EXE> "<desc>" ADDR=OLD:NEW ...`
(checks every OLD word). Add a `ppf_fixes` entry in `gamedb.py` keyed by the md5 of
the **pristine data track** with `'ppf-psp'` and `'tags': ['psp']`, and mark ports "located
by pattern, UNTESTED". Then build once with plain `pop-fe.py --psp-dir=..` from the
untouched disc and confirm the log shows `Applying ppf/<ID>-psp.ppf`. Check that the
release words are byte-identical to the build that was tested on hardware.

## Files

| path | role |
|---|---|
| `pops-analysis/pslog/main.c`, `Makefile`, `exports.exp` | `pslog.prx`: USB bring-up, drain, heartbeat, watchdog, beacon, dumps |
| `pops-analysis/pslog/pslog_decode.py` | decoder for `ps1log.bin`; add per-game tags and `MARKS` |
| `pops-analysis/tools/mkppf_mktpslog.py` | complete guest-side example: ring, vector hook, MARK, arm, trap, gates, probes |
| `pops-analysis/tools/mkppf_eospslog.py`, `mkppf_eoscdlog.py` | EoS: DMA/MDEC sampler + freeze-on-stall; libcd CD command/callback log |
| `pops-analysis/tools/mkppf_words.py` | ship a word-replacement fix as a PPF (checks the original words) |
| `pops-analysis/tools/eos_state.py` | read RAM out of a DuckStation savestate (reference values only) |
| `pops-analysis/pslog/host-eos1/run*/` | EoS's archived runs; `run5-*/decoded.txt` is a full CD log |
| `pops-analysis/tools/mkppf_mktprobe14.py` | `Asm` stub assembler, `finish`/`place` (dead-space placement), `va_to_image`, `records` |
| `pops-analysis/tools/ppf.py`, `ppfaudit.py`, `dd2verify.py` | PPF encode/decode, PPF audit, disassembler |
| `pops-analysis/tools/pslog_build.sh`, `psp_install.sh` | build a titled variant; FAT-safe install |
| `pops-analysis/tools/r3ktrace.py`, `tcbregs.py` | offline emulation; guest registers from a dump |
| `pops-analysis/pslog/host-mkt1/run*/` | MKT's 22 archived runs: worked examples of every outcome |
| `/data/sahlberg/PSP/psplinkusb` | `usbhostfs_pc`, `usbhostfs.prx`, udev rule |
