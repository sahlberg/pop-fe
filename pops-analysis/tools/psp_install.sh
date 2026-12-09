#!/bin/bash
# Copy an EBOOT to the PSP memory stick, safely.
#
#   psp_install.sh <EBOOT.PBP> <FOLDER>      -> PSP/GAME/<FOLDER>/EBOOT.PBP
#
# The PSP must be in USB mode.  Crashes and power-offs mid-test leave the
# stick's FAT dirty, so: check (and repair if needed) BEFORE copying, copy,
# byte-compare, unmount, check again.  No sudo: everything goes through
# udisks over D-Bus.  Use a distinct FOLDER per variant so the user's normal
# install, and earlier variants, stay on the stick.
#
# PSP_DEV overrides the partition (default /dev/sdb1).
P=$1; DIR=$2; DEV=${PSP_DEV:-/dev/sdb1}
[ -n "$P" ] && [ -n "$DIR" ] || { echo "usage: $0 <EBOOT.PBP> <FOLDER>"; exit 2; }
[ -b "$DEV" ] || { echo "PSP stick not present (not in USB mode) - nothing done"; exit 1; }
O=/org/freedesktop/UDisks2/block_devices/$(basename "$DEV")
fsck() { gdbus call --system --dest org.freedesktop.UDisks2 --object-path "$O" \
         --method org.freedesktop.UDisks2.Filesystem."$1" "{}"; }
sync; mount | grep -q "^$DEV " && udisksctl unmount -b "$DEV"
R=$(fsck Check); echo "check=$R"
if [ "$R" != "(true,)" ]; then
    echo "repair=$(fsck Repair)"; R=$(fsck Check); echo "recheck=$R"
    [ "$R" = "(true,)" ] || { echo "stick still dirty - not copying"; exit 1; }
fi
MP=$(udisksctl mount -b "$DEV" | sed -E 's/.* at (.*)$/\1/' | sed 's/\.$//')
[ -d "$MP" ] || { echo "mount failed"; exit 1; }
mkdir -p "$MP/PSP/GAME/$DIR" && cp "$P" "$MP/PSP/GAME/$DIR/EBOOT.PBP" \
    && cmp "$P" "$MP/PSP/GAME/$DIR/EBOOT.PBP" && echo copy-ok || { echo COPY FAILED; RC=1; }
sync; udisksctl unmount -b "$DEV"; echo "post=$(fsck Check)"
exit ${RC:-0}
