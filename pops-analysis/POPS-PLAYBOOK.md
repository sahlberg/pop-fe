# Debugging a game that fails under POPS

Method distilled from three investigations: Star Wars Episode I: The Phantom
Menace (SOLVED -- POPS large-copy cache bug), Destruction Derby 2 (SOLVED --
unbounded ordering-table index), Mortal Kombat Trilogy (SOLVED -- POPS 3.71+
mis-executes `lwl r; lwr r; nop; LOAD r,off(r)`).  Read this before starting a
fourth.

MKT was parked as "guest side exhausted" for months.  What solved it was a better
instrument, not a better theory: USB telemetry from the running game (a log ring
the PPF adds to the game, a PSP kernel plugin that sends it to the PC, and
RAM dumps at the moment of the hang), followed by gate bisection.  That method
is the `pops-hang-hunt` skill (`.claude/skills/pops-hang-hunt/SKILL.md`).  **Use
it from the start** -- the screen-bar telemetry in section 1 is now the fallback.

The constraint that shapes everything: **POPS cannot be patched.**  The only
deliverable is a PPF against the game's disc.  So every question has to be
reframed from "what is POPS doing wrong" into "what does the game do that
triggers it, and can the game be made not to do it".


## The recurring shape -- check for these markers first

Phantom Menace and DD2 turned out to be structurally almost the same
investigation. Two datapoints is a hypothesis, not a law, so this section is
written as **predictions to test on the next game** rather than as fact. If a
third case fits, start here; if it does not, that is worth recording too.

### The markers

| | Phantom Menace | DD2 |
|---|---|---|
| Signature | guest execution and interrupt servicing stop **together** | vblank ISR stops with the guest |
| Free discriminator | works on Vita -> no real cache -> coherency | works on **no** POPS version -> not a regression |
| Root cause | a scalar threshold: **4096 bytes** | a scalar threshold: **8191 entries** |
| Where the number lived | inside POPS (`sltiu $t5,$s2,0x1001`) | inside the GAME's own constants |
| Guest-side actor | hand-written CD driver bit-banging 0x1F801800 | bytecode opcode-8 handler |
| Fix | chunk DMA into 512-word pieces | halve two GTE Z-scale immediates |
| Patch sites | 2 | 2 |
| Accepted cost | more DMA kicks | coarser depth sorting |
| Rarity explanation | hand-written driver + XA streaming keeping it hot | 29 units of radius slack + large object at the far clip |

### What the shape claims

1. **The CPU stops rather than loops.** In both cases that one observation closed
   the entire "the game is spinning" category and relocated the fault into POPS.
   It was the turning point both times. Measure it early.
2. **A free environment comparison points at the answer before any probing.**
   Vita-vs-PSP, or POPS-version-vs-POPS-version. Neither cost a build.
3. **The root cause is a scalar threshold with an exact number.** Pinning the
   number *exactly* -- not approximately -- was the pivot from "we roughly know"
   to "we can fix it" in both cases.
4. **The fix divides a per-operation quantity at a tiny number of sites** so it
   never crosses the threshold. Two sites each. Neither fix corrects a bug in the
   ordinary sense; both are perturbations keeping the guest out of a bad regime.
5. **You must localise the guest-side actor** that touches the sensitive path,
   because a PPF can only be applied where the game does the dangerous thing.
6. **A specific rarity explanation exists and is findable.** Not a hand-wave --
   a concrete unusual behaviour.
7. **Expect to accept a bounded, imperceptible cost** rather than hold out for a
   free fix.
8. **The fix backports to sibling releases by instruction pattern**, one release
   verified on hardware and the rest derived mechanically.

### The rule that would have saved the most time

**If the threshold might live in POPS, go read it there first.**

That is the one big difference between the two cases and it explains the effort
gap. Phantom Menace's threshold was *readable*: decrypt POPS, find the compare.
DD2's bound was not in POPS at all -- it had to be recovered from the game's own
constants after two failed static hunts, which is what forced the whole
prevention-first bisection campaign.

Corollary: **a POPS-version-dependent failure means the number is in POPS.**
If an older POPS works, the change is in POPS by definition, so diff the two
versions for a changed limit rather than searching the game.

### The inversion worth noticing

Phantom Menace is POPS's bug triggered by legal game behaviour. DD2 is the
game's missing bounds check exposed by an unforgiving emulator. Opposite
attributions of fault -- and yet the fixes are indistinguishable in form, because
the shape is dictated by the **PPF-only constraint**, not by whose bug it is. So
do not let "but this is clearly POPS's fault" (or the reverse) steer the search;
it does not change what the fix will look like.

### MKT: the third case broke the shape

MKT showed markers 1 and 2: the CPU stops rather than loops, and it works on
POPS 3.52 but not later.  This section used to predict that MKT's number was
therefore in POPS and that the next step was a diff of POPS 3.52 against a
failing version.  **That prediction was wrong.**  There was no threshold.  POPS
3.71+ mis-executes one four-instruction pattern -- an unaligned pointer load
(`lwl r; lwr r`), a one-`nop` gap, then a load through that same register --
and the load returns garbage.  In MKT the garbage made a number-display process
leave its wait loop, and the PSP died a few milliseconds later.  The fix renames
the pointer to `$at`, or fills the gap, at 58 sites.

What it changes in this playbook:

- **"Version-dependent" means the change is in POPS, not that it is a limit.**
  It can be a mis-executed instruction sequence.  Markers 3 and 4 (a scalar
  threshold, a fix that divides a quantity) are not universal.
- **"Guest side exhausted" was a statement about the instruments.**  The
  screen probes could not see it; USB telemetry with RAM dumps and gate
  bisection found it in about a day.
- **The rarity explanation was code style**: MKT is hand-written Midway asm with
  an unaligned-load macro (1623 lwl/lwr pairs); 20 other games had zero hits.
  `tools/lwlpair_scan.py` now checks for it in seconds -- run it on every game.


## 0. Cheap discriminators, before any work

Ask these first.  Each can save days.

1. **Does an older/newer POPS work?**  A version that works means a POPS software
   regression, not silicon, and the answer changes which root causes are even
   admissible.  MKT works on POPS 3.52; DD2 works on none.
2. **Does it fail on Vita?**  Vita has no real cache, so PSP-only failure points
   hard at cache coherency.  That is exactly how Phantom Menace was found.
3. **Does it fail on every PSP model?**  If yes, model-specific analysis is
   pointless and you can use whichever generation you can decrypt POPS for.
4. **What do other players report?**  Breadth substitutes for hardware you do not
   have, and it is how "no POPS version works" was established for DD2.
5. **Does a sibling game using the same engine work?**  If yes, code-presence
   scans cannot discriminate and that whole axis is closed.
6. **Run the prep scanners in `tools/` -- always including `lwlpair_scan.py`.**
   It finds `lwl r; lwr r; nop; LOAD r,off(r)`, which POPS 3.71+ mis-executes
   (the load returns garbage).  That was the whole of Mortal Kombat Trilogy, and
   it took a hardware bisection to find; the scanner takes seconds.  Hits mean
   hand-written asm with an unaligned-load macro -- fix in place with
   `tools/mkt_lwlpair.py`.

Then state the rarity constraint out loud: **almost every PS1 game works under
POPS, so the root cause must explain why this one is the exception.**  Any theory
that would break hundreds of games is wrong no matter how well it fits.


## 1. Build a telemetry channel before theorising

Step one of debugging anything opaque is a channel to observe the running system,
not a theory.  On a real PSP the best channel is **USB telemetry** -- the
`pops-hang-hunt` skill: a log ring the game writes (added by the PPF), the
`pslog.prx` kernel plugin that drains it to the PC over `usbhostfs`, a heartbeat,
a hang watchdog, and RAM dumps at the hang.  It is what solved MKT, Monkey Hero
and Eggs of Steel.

Where that is not available, the fallback channel is the screen.  The rules
below are what screen-bar telemetry cost to learn.

- **Paint with GP0(02h) fill-rectangle** straight to the framebuffer.  It ignores
  the game's own draw state, so it works even from inside an interrupt handler.
- **X snaps to a 16-pixel grid** and width rounds up to 16.  Build cells out of
  16s in X.
- **Encode values by VERTICAL position, never by which cell is lit.**  Photographs
  of a PSP panel do not preserve horizontal cell identity reliably; a decoder that
  reads X will disagree with itself between photos of the same build.
- **Paint every cell every frame** (a blanked cell must be actively painted
  black), or you cannot distinguish "zero" from "never ran".
- **Paint both VRAM buffers** -- DD2 double-buffers side by side at (0,0) and
  (320,0).  Never paint at y>=240: that region is sprite storage.
- **Two strips, not three.**  The third row collides with game graphics and its
  residuals form a continuum with no cluster gap.
- Calibrate the decoder on **a shape whose size you painted yourself**, never on
  panel arithmetic.  A 48x36 patch photographing at ~1.32 means near-square
  pixels; reasoning from 480x272-vs-320x240 gave the wrong answer.

If the failure survives with rendering disabled, **disable rendering** -- the
whole framebuffer becomes available for wide telemetry.

Where an emulator can run the game, read counters **numerically out of a
savestate's RAM** instead of eyeballing bars on screen.


## 2. Know what your instruments cannot see

Every probe in these investigations produced at least one overstated conclusion.
The recurring failures:

- A probe that blanks a cell on entry **cannot** distinguish "stopped inside this
  call" from "still looping through calls".
- A counter of function entries **cannot** see a loop *inside* the fatal call.
  "Frozen, not spinning" needs a heartbeat that is independent of the suspect.
- A hook on a swap/VSync path is **blind during loads**.
- **Do not sample transient bits.**  Sample state that persists.
- Probes **perturb**.  A do-nothing three-word detour in DD2's inner loop moved
  the hang.  If added telemetry changes the failure, the target is no longer the
  guest -- that itself is a finding (it is what proved DD2's bug was inside POPS's
  handling, not a guest logic error).
- **Measure in frames, not seconds.**  Heavy builds run at 6 FPS, so "it hung
  later" is unreadable without a frame counter, and prefer the game's own
  per-swap counter over a VSync hook (VSync(-1) is a spun-on query, so counting
  entries measures idle time).


## 3. Prevention first, then bisect -- and mind the asymmetry

Do not start by hunting the faulting instruction.  Start by finding **anything
that prevents the failure**, however crude: ablate a subsystem, skip an
interpreter, cull a draw path.  DD2's first real progress was "skipping the draw
bytecode for a whole race prevents the hang".  That converts an open-ended search
into a bounded one.

Then bisect -- but respect this asymmetry:

> **A half that SURVIVES is unambiguous.  A half that HANGS is not.**

With two reproducible trigger points you cannot assume a hang in a subset is the
*same* trigger you were chasing.  Only survival cleanly excludes.

**Bisect by data, not by code, when the hang is not deterministic.**  Gating on
object/record address ranges (a table-driven gate, constant size regardless of
how many ranges) kept the probe footprint identical across bisection steps, which
is what preserved determinism.  Unrolled comparisons grew the stub and changed
the behaviour being measured.

**Harvest determinism.**  Once two triggers are separately reproducible on demand,
fix one as background so every subsequent step is a single run rather than five.


## 4. Verify patches statically, not on hardware

Hardware runs are the scarce resource.  Never spend one on a patch that a
five-second static check would have rejected.

- **Simulate the stub** (see `tools/dd2sim.py`): walk it with delay-slot
  semantics, check register clobbers and that `$sp` is restored.
- **Register liveness inside a hot handler is not the same as at a prologue.**  A
  clobber checker that ignores temporaries is correct at a function entry and
  catastrophically wrong mid-handler: `$t1/$t2/$t3` at DD2's OT write site held
  the vertex table, bytecode PC and item count.  Corrupting them produced
  "survives" plus total graphics corruption -- a meaningless result.
- **Audit the PPF** (`tools/ppfaudit.py`) for stub-placement defects.  The known
  one: a fragment-bridge `j` landing in a branch's delay slot, so loops ran once.
- **Never trim the discriminating counter** to make a stub fit.  Dropping the
  level-2 acquire counter removed exactly the number that separated the two live
  hypotheses.
- **Do not verify by scanning EBOOT.PBP** -- its ISO is compressed, so neither the
  patched nor the original bytes appear.  Verify the PPF's offsets against the
  source disc instead.


## 5. Turn the unknown into a measurable dial

The technique that finally closed DD2, and the most transferable idea here.

When you need a bound (a table size, a threshold, a limit) and static search for
it fails, **look for a single scalar in the guest that scales the whole quantity**,
then binary-search it on hardware.  The bound stops being a guess and becomes a
measurement.

DD2: the ordering-table index was unbounded across ~42 write sites, and no
allocation for the table could be found in the executable.  But every index came
from `AVSZ3`/`AVSZ4`, and the entire game set their scale factors at exactly two
instructions.  Halving those two immediates divided every index in the game.
Survival at successive divisors bracketed the real bound.

Properties that make a dial worth looking for:
- **One or two patch sites**, so there is no dead-space or liveness risk.
- **Verify uniqueness by scanning** -- count every writer of the register or
  variable and assert there is exactly one.
- **Prefer scaling to clamping.**  Clamping pins every out-of-range value to one
  point (DD2: all geometry collapsed to a single sort position, visibly broken);
  scaling divides, preserving order and merely coarsening it.  Degrade
  gracefully, do not collapse.
- **Check the dial has no second consumer.**  Before trusting a "survives",
  confirm the scaled quantity does not also drive culling or LOD, or the fix may
  be masking the bug rather than fixing it.  DD2's LOD compares an `MVMVA` output,
  not the `AVSZ` result, so scaling was clean.


## 6. Recover the design intent arithmetically

The binary usually knows the answer you are guessing at.  Read the constants and
do the arithmetic.

DD2's far clip is a static 32767 with no writers.  Put it through the two scale
factors:

    ZSF3 = ONE/12, AVSZ3 sums 3 SZ  ->  3*32767/12 = 8191
    ZSF4 = ONE/16, AVSZ4 sums 4 SZ  ->  4*32767/16 = 8191

**Both land on exactly 8191.**  Two independent constants agreeing is not a
coincidence -- it is the design target, and it says the table is 8192 entries and
the intended maximum index is 8191.  That answered "what is the correct bound?"
from the binary alone, after two failed static hunts for the allocation.

Then compute the **slack**.  DD2's cull admits an object on `centre - radius`, so
the design tolerates a bounding radius of only **29 units** before the index
leaves the table.  A single number that explains the entire character of the bug:
latent for the game's whole commercial life on real silicon, fatal under POPS,
and requiring a large object parked exactly at the far clip.  Compute the slack;
it is usually the sentence you want in the commit message.


## 7. Separate "governs the crash" from "governs the visuals"

A wrong prediction taught this.  DD2's ordering table is one shared buffer sliced
per object, so:

    per-object slice length  ->  governs VISUAL correctness
    total buffer size        ->  governs whether POPS DIES

Overrunning a slice corrupts a neighbour's display list -- ugly, harmless.
Leaving the buffer kills POPS.  Predicting a hang from the slice size was wrong
because it was the wrong quantity.  When a structure is nested, be explicit about
which boundary each symptom is bound to.


## 8. Make the fix portable across releases

Locate patch sites by **instruction pattern**, never by address, and let the tool
find the executable through the disc's own ISO9660 directory and `SYSTEM.CNF`.
`tools/dd2port.py` backported DD2 to all three regions with no manual analysis
and reproduced the hardware-tested USA patch byte for byte -- which is what makes
untested regional patches trustworthy.

Confirm the releases really share the bug rather than just the constants: compare
engine fingerprints (GTE command counts, idiom counts, scale-factor values).  All
three DD2 releases matched exactly.

Assert the original word is present at every target disc offset before writing
the PPF.  Register in `gamedb.py` `ppf_fixes` keyed by **track-1 md5**, tagged
`psp`, then verify end to end by building with **no** `--romhacks` and watching
for `Check {...}` / `Patchfile is a PPF3.0 patch`.


## 9. Guest-side elimination is finite -- and running out is informative

For DD2 the guest side was eventually exhausted: every mechanism the game could
be responsible for was eliminated, nothing was in a bad state, and the CPU
stopped rather than looping (the vblank ISR stopped with it, which closes the
entire "the game is spinning" category).

Be careful with "exhausted", though.  MKT was declared exhausted too, on the
evidence of screen probes, and it was wrong: USB telemetry with RAM dumps at the
hang found a corrupt value in a guest register within a day.  "Exhausted" is
only ever exhausted *with the instruments you had*.  Before concluding it, get
the USB channel working.

That is not failure, it is a result: it relocates the bug into POPS and means the
fix must be a *perturbation* that keeps the guest away from the trigger, not a
correction of guest logic.  Both solved cases ended exactly there -- Phantom
Menace chunks its DMA to stay under POPS's 4096-byte copy threshold; DD2 scales
its Z factors to stay inside its own table.  Neither fixes a game bug in the
normal sense.


## 10. Operational notes that cost real time

- `pop-fe.py --psp-dir` **does not create its output directory** -- `mkdir -p
  <dir>/<GAMEID>` first or a five-minute build ends in `FileNotFoundError`.
- **Builds are serial**: `./pop-fe-work` is a fixed path, so two concurrent builds
  silently corrupt each other.
- **Do not pipe a build through `tail -n`** -- it discards the early lines that
  report romhack application, which are the ones you need.
- The user drives the emulator and the hardware.  Ask them to close DuckStation;
  never kill it programmatically.
- **Fixes must preserve audio.**  Silencing a game is a debugging instrument only,
  never a deliverable.
- Cache maintenance from the guest: use **BIOS `FlushCache` A0(44h)**.  The raw
  cop0 `IsC` invalidate idiom writes to real memory under POPS and kills the
  machine.
