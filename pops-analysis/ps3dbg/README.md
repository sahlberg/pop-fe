# ps3dbg: a debugger for PS1 games running on a real PS3

ps3dbg lets you look inside a PS1 game while it runs under the PS3's own PS1
emulator, `ps1_netemu` (the emulator that runs PS1 Classics and the PS3
packages pop-fe makes). Use it when a game misbehaves on the PS3 but works
elsewhere. Those bugs come from ps1_netemu, and only the PS3 shows them.

You can:

- read and write PS1 RAM, disassemble guest code, and search memory;
- watch a RAM range and print it whenever it changes;
- read ps1_netemu's R3000 register file;
- **trace calls**: log every call to up to 24 guest functions, with their
  arguments, the caller, and the first two words `a1` points at. The game
  runs at full speed and never waits for the PC;
- find libcd's CdControl functions in any game that uses libcd, so you can
  trace every CD command it issues.

Nothing is installed on the PS3 except webMAN MOD. The PC talks to webMAN
MOD's PS3MAPI server over the network. Everything else is one Python file,
`ps3dbg.py`.

It was built to find why Bust-a-Move 4 played no music on the PS3 after its
first screen, and it found the cause. That case is the worked example below.

This is a sister of the PSP debugger
(`pops-analysis/psplink/README.pops-debugger`). The PSP one can stop the
game, set breakpoints, and single-step. This one doesn't, for the reasons
under "Why no breakpoints".


## What you need

- A PS3 running CFW or HEN with **webMAN MOD**, with its **PS3MAPI**
  server enabled. Verified on Rebug 4.90 CEX (COBRA), webMAN MOD 1.47.29.
- The PS3 and the PC on the same network.
- On the PC:
  - Python 3;
  - capstone (`pip install capstone`), for disassembly. Without it you
    see raw words.

Any PS1 game works. The game itself is not modified: ps3dbg changes guest RAM
only while it runs, and `untrace` puts every word back.


## Set up the PS3

PS3MAPI listens on TCP port 7887. On webMAN MOD 1.47.29 it only starts at
boot, and only when both of these are set:

1. In webMAN's setup page (`http://<ps3>/setup.ps3`), **PS3MAPI** is
   Enabled. It is next to "DEL CFW SYSCALLS".
2. webMAN's own FTP server is **not** disabled. PS3MAPI is started from the
   FTP code, so a disabled FTP server means no PS3MAPI. If you use another FTP
   server on port 21, move webMAN's FTP to another port instead of disabling
   it.

Save, then restart the PS3. `/netstatus.ps3?start-ps3mapi` does not start it
on this version.

Check from the PC:

    pops-analysis/ps3dbg/ps3dbg.py --ps3 <ps3-ip> info

With no game running it says `no ps1_netemu process`, which already proves
that PS3MAPI answered.


## Run the debugger

    pops-analysis/ps3dbg/ps3dbg.py --ps3 IP                     # interactive
    pops-analysis/ps3dbg/ps3dbg.py --ps3 IP regs                # one command
    pops-analysis/ps3dbg/ps3dbg.py --ps3 IP "dis 0x80010000 8"
    pops-analysis/ps3dbg/ps3dbg.py --ps3 IP "waitboot; trace 0x80016f0c=CdControl; tracelog 600 cd.log"

`PS3_HOST=IP` can replace `--ps3`. Separate several commands with `;`.
`help` lists the commands.

Addresses are PS1 addresses: `0x80016f0c`, `0x00016f0c` and `0xa0016f0c` are
the same RAM word. Numbers take a `0x` prefix for hex.


## Commands

### Memory

- `peek addr [count]`: words of PS1 RAM.
- `poke addr val [val...]`: write words. Code writes work, because
  ps1_netemu retranslates code that changes, so you can try a fix on the
  running game.
- `patch addr old new`: write one word only if it currently holds `old`,
  and show the disassembly before and after. Prefer this to `poke` for code.
- `dump addr [len]`: hex dump.
- `save addr len file`, `save ram file`: PS1 RAM to a local file. All 2 MB
  takes about 5 s.
- `dis addr [count]`: disassemble guest code.
- `find value [mask]`: every word in RAM equal to `value` under `mask`.
- `watch addr [len] [secs] [interval]`: read a range every `interval`
  seconds (0.5 by default) and print it whenever it changes. It only reads,
  so it is the gentlest way to follow a variable.
- `freescan [secs]`: RAM that is zero in two snapshots taken `secs` apart.
  Use it to find a home for the tracer in a game other than Bust-a-Move 4
  (see "Choosing the tracer area").

### Registers

- `regs`: ps1_netemu's R3000 register file: r0..r31, SR, Cause, EPC, HI and
  LO.
  - These are the registers as of the emulator's last sync, not a live
    snapshot.
  - There is no live PC: ps1_netemu doesn't keep one anywhere we have found.
    EPC is the PC of the last exception.
  - To learn where the game is, trace functions instead.
- `biosregs`: the registers the BIOS saved at the last guest exception, from
  its thread control block. They are stale, but they are a consistent set.

### Call tracing

- `trace addr[=name] ...`: hook these functions; this replaces any earlier
  trace.
  - Give each hook a name. Names starting `CdControl` make `tracelog` decode
    the argument as a CD command.
  - Hook the function's first instruction. ps3dbg refuses a branch, and an
    instruction in a branch's delay slot.
  - Names are stored in the guest, so a later session sees them too.
- `tracelog [secs] [file]`: print calls as they arrive, and append them to
  `file`. Identical consecutive lines collapse to `(xN more)`. Ctrl-C stops
  it. The hooks stay in when it ends.
- `untrace`: put back every hooked instruction and the BIOS vector.
- `findlibcd`: finds libcd through its `CD_cw` string, then lists the
  functions that call libcd's command writer and which CD commands their
  callers pass. CdControl, CdControlF and CdControlB are the ones called
  with CD commands; trace those three.
- `info`: the ps1_netemu process, a sanity check that PS1 RAM is where
  ps3dbg expects it, and the tracer's state.

### Boot

- `waitboot [delay]`: wait for the running game to quit, then for a game to
  start, then `delay` seconds more (15 by default). Use it before `trace` in
  a script, so you catch a game from its first screen. Until the delay ends
  it only looks at the process list. See "Cautions".


## How call tracing works

All the tracing code runs inside the PS1, as R3000 code that ps3dbg writes
into guest RAM:

- **The vector.** The BIOS exception vector at `0x80000080` is
  `lui k0,0; addiu k0,k0,0xc80; jr k0; nop`. ps3dbg changes the one word at
  `0x80000084` to `addiu k0,k0,0x10`, so every exception goes to a 4-word
  jump at `0x80000010`, and from there to the handler.
- **The hook.** Each traced instruction is replaced by `break`. ps1_netemu
  sees the code change, retranslates, and takes a Breakpoint exception there
  on the next call.
- **The handler.** It sends every exception that is not a `break` straight on
  to the BIOS at `0xc80`. For a `break` at a traced function it appends one
  32-byte entry to a 256-entry ring: EPC, a0..a3, ra, and `[a1]`, `[a1+4]`
  when a1 is a word-aligned RAM address. It then bumps a counter and returns
  with `rfe`.
- **The return.** It returns through a per-hook trampoline, which runs the
  instruction the `break` displaced and jumps to the function's second
  instruction.

The PC reads the counter twice a second and fetches the ring when it changes.
The game never waits for the PC. If the PC is slow, entries are lost and
`tracelog` says how many. If the PC disconnects, the game keeps running and
logging.

The tracer area holds the handler, the trampolines, the hook table, the
counter and the ring: 0x3000 bytes at `0x801e8000` by default (`--area`).


## Choosing the tracer area

`0x801e8000..0x801eb000` is free in Bust-a-Move 4: zero all game long, above
the EXE's BSS and below the stack. In another game it may not be, and a
tracer area the game uses will crash it, or corrupt the log.

To choose one, run `freescan 60` while playing through the screens you care
about. Then pick a range it reports with these properties:

- it is above the end of the EXE's BSS (`t_addr + t_size` in the PS-EXE
  header, plus the BSS size);
- it is well below the stack (find the stack's initial value in the
  game's code: a `lui sp,...` near the entry point, often `0x801ffff0`);
- it stays zero through loads and screen changes.

Pass it with `--area`.

`trace` refuses an area that holds anything but zeros or its own earlier
tracer. It also refuses when `0x80000010..0x8000001f` holds anything but
zeros or its own jump. Don't override that check: on the PS3,
`0x80000010..0x5f` is free, but `0x80000060` and `0x80000068` are not.


## A worked example: Bust-a-Move 4, music after the first screen

On the PS3 the game (SLUS-00754) played CD music on its first screen only.

1. Start the game, then find libcd:

       ps3dbg> findlibcd
       CD_cw (libcd's command writer) at 8001806c
         80016f0c  called from  14 sites  a0 = Getstat Setloc Play Pause
         80017048  called from   5 sites  a0 = Getstat ReadN Pause
         8001717c  called from  14 sites  a0 = Getstat Play Stop Pause Setmode GetlocP GetTD

2. Trace the three CdControl functions from boot, and play:

       ps3dbg.py --ps3 IP "waitboot; trace 0x80016f0c=CdControl 0x8001717c=CdControlB 0x80017048=CdControlF; tracelog 900 cd.log"

   The log, trimmed:

       14:23:04    197 CdControlB       Setmode   05                ra=8002bbdc
       14:23:04    198 CdControl        Play      08:26:15          ra=8002bce4
       14:23:05    199 CdControlB       GetlocP                     ra=8002b88c
       ...
       14:23:57   1198 CdControl        Play      11:26:32          ra=8002bce4
       14:23:58   1200 CdControl        Play      11:26:32          ra=8002b990
       14:23:58   1202 CdControl        Play      11:26:32          ra=8002b990
       ...                                         (about 30 a second, for good)

   - The music starts with `Setmode 05` (CDDA plus REPORT), then `Play`.
   - A `GetlocP` comes from `8002b88c`, inside the CD ready callback at
     `0x8002b838`, which runs on every REPORT interrupt.
   - On the stage, the same callback (`ra=8002b990`) re-Plays the track it
     has just started, about 30 times a second.

3. Disassembling the callback (`dis 0x8002b838 120`) explained both:
   - On every REPORT interrupt the callback issues a blocking GetlocP.
   - It re-Plays the track when the position is outside the track.
   - Right after Play, ps1_netemu reports a position two frames before the
     requested start, so the callback keeps restarting the track.

4. Experiments with `patch` on the running game, and PPF builds:
   - with Setmode 01 (no REPORT), every screen had music;
   - with REPORT kept and the callback ignoring the reports, every screen
     had music too.

   So REPORT mode was not the problem; the GetlocP inside the callback was.

5. The fix rewrites the callback to take the position from the report itself.
   It is in pop-fe's `gamedb.py` `ppf_fixes` for SLUS00754 and SLES01389,
   tagged `ps3`.

The method is the PSP one (`pops-analysis/POPS-PLAYBOOK.md`):

- observe first;
- prevent before you localise;
- turn each finding into a one-instruction experiment on hardware.


## Turning a finding into a fix

ps1_netemu can't be patched, so every fix is a change to the game:

- **Try it first.** Use `patch` on the running game.
- **Make a PPF.** Make a PPF against the disc image's data track.
- **Wire it in.** Add it to `ppf_fixes` in `gamedb.py` with
  `'tags': ['ps3']`. pop-fe then applies it to PS3 builds only.

Check first whether a ps3config command fixes it without a PPF. The commands
are in `DOCS/`.


## Cautions

- **Never read guest memory while a game is starting.** Polling PS3MAPI
  memory while ps1_netemu was being launched hung a PS3, and it had to be
  power-cycled. `waitboot` only looks at the process list until its delay
  has passed. Use it instead of a loop of your own.
- **One client at a time, and no tight loops.** A burst of PS3MAPI requests
  once made the server stop answering for several seconds. `tracelog` and
  `watch` poll at 0.5 s; don't go much faster.
- **Requests sometimes time out.** A PS3MAPI request now and then gets no
  answer. ps3dbg then reconnects and repeats it, up to three times; every
  request is safe to repeat. If the game was restarted meanwhile, ps3dbg
  stops instead of writing into the new game's RAM.
- **`untrace` before you quit, if you can.** If you forget, nothing breaks:
  the hooks die with the game. But a hooked game runs the handler on every
  traced call.
- **Hook functions, not hot loops.** Every hit is an exception. A function
  called a thousand times a frame slows the game, and changes its timing.
- **The addresses are ps1_netemu's.** PS1 RAM at process address `0x770780`
  and the register file at `0x76c080` were found on Rebug 4.90 CEX. `info`
  checks the first: if it doesn't show the BIOS exception vector, they have
  moved on your firmware. Find PS1 RAM again by searching ps1_netemu's
  memory for a run of words from the game's EXE.
- **Code at kuseg addresses.** The hook compares EPC with the address you
  gave, as a `0x80xxxxxx` address. A game that runs code at `0x00xxxxxx`
  won't match. That is rare; the handler then passes the break to the BIOS,
  and the game crashes.


## Why no breakpoints

A stop-the-world breakpoint was tried first. A handler spun in the guest
until the PC released it, and it worked: the guest stopped, and the register
file showed the registers at the hit.

But when PS3MAPI stalled while the game was stopped, the release came late,
or never came. Twice that left the game frozen, once for five minutes. The
call tracer keeps the PC out of the game's critical path entirely, and it
answered every question the Bust-a-Move 4 case asked.

If you need a stop-the-world breakpoint, build it on the same vector hook,
and make the guest give up after a timeout, so a lost release can't freeze
the game.


## Switching it off

    ps3dbg> untrace

Or quit the game. ps3dbg leaves nothing on the PS3, and nothing in the game's
files.
