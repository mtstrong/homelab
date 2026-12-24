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

# First run only, so settings changed later in the launcher or game are kept.
if [ ! -f "$WINEPREFIX/.starcraft-configured" ]; then
    echo "Creating the Wine prefix..."
    wineboot --init
    wine regedit /S /defaults/starcraft.reg
    wineserver --wait
    touch "$WINEPREFIX/.starcraft-configured"
fi

cd "$GAME_DIR"
wine Chaoslauncher.exe
# The game can outlive the launcher.
exec wineserver --wait
