#!/bin/sh
# Started by the base image as the unprivileged app user, with HOME=/config.
set -eu

GAME_DIR=/config/bw
export WINEPREFIX=/config/wine
export WINEDEBUG="${WINEDEBUG:--all}"
# Neither the launcher nor the game needs .NET or an HTML engine; this skips the installer prompts.
export WINEDLLOVERRIDES="mscoree,mshtml="

if [ ! -f "$GAME_DIR/Chaoslauncher.exe" ]; then
    echo "No game files in $GAME_DIR (Chaoslauncher.exe is missing)." >&2
    exit 1
fi

# Storm.dll 1.16.1 generates its drawing code at run time. The loop in SBltROP3 keeps that code's address
# only in ebx, but under some Wine and library versions the generated code uses ebx as scratch, and the
# game crashes at address 0 as soon as it draws. This makes the loop jump through its saved copy instead:
#   0x36339  jmp ebx  ->  jmp 0x36321
#   0x36321  (unreachable padding)  ->  jmp [ebp-0x4c]
bytes_at() { od -An -v -tx1 -j "$1" -N "$2" "$STORM" | tr -d ' \n'; }
STORM=$(find "$GAME_DIR" -maxdepth 1 -iname storm.dll | head -n 1)
if [ -n "$STORM" ] && [ "$(bytes_at 0x36321 3)$(bytes_at 0x36330 11)" = "eb0d8d4a7408037db00375b8ffe3" ]; then
    echo "Patching the drawing crash in $STORM..."
    cp "$STORM" "$STORM.tmp"
    printf '\377\145\264' | dd of="$STORM.tmp" bs=1 seek=$((0x36321)) conv=notrunc status=none
    printf '\353\346' | dd of="$STORM.tmp" bs=1 seek=$((0x36339)) conv=notrunc status=none
    [ -e "$STORM.orig" ] || cp "$STORM" "$STORM.orig"
    mv "$STORM.tmp" "$STORM"
fi
# First run only, so settings changed later in the launcher or game are kept.
if [ ! -f "$WINEPREFIX/.starcraft-configured" ]; then
    echo "Creating the Wine prefix..."
    wineboot --init
    wine regedit /S /defaults/starcraft.reg
    wineserver --wait
    touch "$WINEPREFIX/.starcraft-configured"
fi

# Volumes set up before 2.1 have the windowed-mode plugin on. Turned off once, so it can be ticked again.
if [ ! -f "$WINEPREFIX/.starcraft-fullscreen" ]; then
    wine reg add 'HKCU\Software\Chaoslauncher\PluginsEnabled' /v 'W-MODE 1.02' /d 0 /f
    wineserver --wait
    touch "$WINEPREFIX/.starcraft-fullscreen"
fi

cd "$GAME_DIR"
wine Chaoslauncher.exe
# The game can outlive the launcher.
exec wineserver --wait
