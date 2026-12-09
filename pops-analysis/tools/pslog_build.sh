#!/bin/bash
# Build a PSP EBOOT of a PS1 disc with a PPF applied, under its own title.
#
#   pslog_build.sh <disc.cue> <patch.ppf> "<TITLE SHOWN IN XMB>" <outdir>
#
# The pristine disc is never touched: its data track (the first FILE in the
# cue) is copied to <outdir>/disc, patched there, and the other tracks are
# symlinked.  pop-fe writes <outdir>/PSP/GAME/<GAMEID>/EBOOT.PBP; its log is
# <outdir>/build.log.  The PARAM.SFO TITLE is then rewritten so every variant
# is recognisable on the PSP ("MORTAL KOMBAT TRILOGY [GATE 5]").
#
# Because the patched track's hash no longer matches the gamedb, pop-fe will
# NOT apply any registered ppf_fixes entry for this disc -- put anything you
# need from it into your own PPF.
#
# pop-fe builds are SERIAL (./pop-fe-work is fixed): never run two at once.
set -e
CUE=$(readlink -f "$1"); PPF=$(readlink -f "$2"); TITLE=$3; OUT=$(readlink -m "$4")
HERE=$(dirname "$(readlink -f "$0")"); POPFE=$(readlink -f "$HERE/../..")
SRC=$(dirname "$CUE")
mapfile -t FILES < <(grep -i '^ *FILE' "$CUE" | sed -E 's/^ *FILE +"([^"]+)".*/\1/')
DATA=${FILES[0]}
rm -rf "$OUT"; mkdir -p "$OUT/disc" "$OUT/PSP/GAME"
cp "$SRC/$DATA" "$OUT/disc/"
for f in "${FILES[@]:1}"; do ln -s "$SRC/$f" "$OUT/disc/$f"; done
cp "$CUE" "$OUT/disc/"
(cd "$HERE" && python3 - "$OUT/disc/$DATA" "$PPF" <<'EOF'
import sys, ppf as P
r = P.decode(sys.argv[2]); f = open(sys.argv[1], 'r+b')
for off, data in r['recs']:
    f.seek(off); f.write(data)
print('applied', len(r['recs']), 'PPF records')
EOF
)
(cd "$POPFE" && ./pop-fe.py --psp-dir="$OUT" "$OUT/disc/$(basename "$CUE")" > "$OUT/build.log" 2>&1) \
    || { echo "pop-fe failed, see $OUT/build.log"; exit 1; }
EBOOT=$(ls "$OUT"/PSP/GAME/*/EBOOT.PBP | head -1)
python3 - "$EBOOT" "$TITLE" <<'EOF'
import sys, struct
f = open(sys.argv[1], 'r+b'); h = f.read(0x28); sfo = struct.unpack_from('<I', h, 8)[0]
f.seek(sfo); s = f.read(0x1000); kt, dt, n = struct.unpack_from('<III', s, 8)
for i in range(n):
    ko, fmt, ln, mx, do = struct.unpack_from('<HHIII', s, 0x14 + 16 * i)
    if s[kt + ko:s.index(b'\0', kt + ko)] == b'TITLE':
        new = sys.argv[2].encode() + b'\0'
        f.seek(sfo + dt + do); f.write(new.ljust(mx, b'\0'))
        f.seek(sfo + 0x14 + 16 * i + 4); f.write(struct.pack('<I', len(new)))
        print('retitled', sys.argv[2])
EOF
echo "$EBOOT"
