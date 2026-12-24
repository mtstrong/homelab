#!/bin/bash
# Boots the image with the real game and checks that it starts and makes sound.
# Usage: smoke-test.sh IMAGE [OUTPUT_DIR]
set -euo pipefail

image=$1
out=${2:-/tmp/scbw-test}
game_image=docker.io/ageo24/sc-bw-vnc:1.0
name=scbw-test

mkdir -p "$out/config"

fail() {
    # One line, so it shows up as a GitHub annotation
    echo "::error title=scbw smoke test::$1 | windows: $(windows | paste -sd';') | log: $(docker logs --tail 25 $name 2>&1 | paste -sd'~' | cut -c1-2500)"
    screenshot failure
    exit 1
}
in_app() { docker exec -u 1000 -e DISPLAY=:0 -e HOME=/config -e WINEPREFIX=/config/wine -e WINEDEBUG=-all "$name" "$@"; }
windows() { in_app sh -c 'for w in $(xdotool search --onlyvisible --name . 2>/dev/null); do xdotool getwindowname $w; done' 2>/dev/null || true; }
screenshot() { in_app import -window root png:- > "$out/$1.png" 2>/dev/null || true; }
wait_window() {
    for _ in $(seq 1 "$2"); do
        windows | grep -qi "$1" && return 0
        sleep 2
    done
    return 1
}

echo "== Copying the game out of $game_image"
docker create --name scbw-game "$game_image" > /dev/null
docker cp -q scbw-game:/root/bw "$out/config/bw"
docker rm scbw-game > /dev/null
sudo chown -R 1000:1000 "$out/config"

echo "== Starting $image"
docker run -d --name "$name" --security-opt no-new-privileges -p 5800:5800 -v "$out/config:/config" "$image" > /dev/null
docker exec "$name" add-pkg xdotool imagemagick pulseaudio-utils > "$out/add-pkg.log" 2>&1 ||
    fail "test tools did not install: $(tail -n 8 "$out/add-pkg.log" | paste -sd'~')"

wait_window chaoslauncher 90 || fail "launcher window never appeared"
curl -fsS -o /dev/null http://127.0.0.1:5800/ || fail "web UI not answering"
screenshot launcher

echo "== Restarting with the game set to start by itself"
in_app wine reg add 'HKCU\Software\Chaoslauncher\Launcher' /v RunScOnStartup /d 1 /f > /dev/null
# Looks like a volume from before 2.1, which should be switched to full screen
in_app wine reg add 'HKCU\Software\Chaoslauncher\PluginsEnabled' /v 'W-MODE 1.02' /d 1 /f > /dev/null
in_app rm /config/wine/.starcraft-fullscreen
in_app wineserver --kill || true # also saves the registry
docker restart "$name" > /dev/null
wait_window 'brood war\|^starcraft' 60 || fail "game window never appeared"
for _ in $(seq 1 10); do
    size=$(in_app xdotool getdisplaygeometry || true)
    [ "$size" = "640 480" ] && break
    sleep 1
done
[ "$size" = "640 480" ] || fail "game is not full screen (desktop is $size)"

echo "== Asking for another desktop size, as a browser in remote resizing mode does"
python3 - "$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$name")" <<'EOF'
import socket, struct, sys, time
s = socket.create_connection((sys.argv[1], 5900), 10)
f = s.makefile('rb')
f.read(12); s.sendall(b'RFB 003.008\n')
f.read(f.read(1)[0]); s.sendall(b'\x01')  # no password
assert f.read(4) == b'\0\0\0\0', 'VNC handshake refused'
s.sendall(b'\x01')  # shared
f.read(20); f.read(struct.unpack('>I', f.read(4))[0])
s.sendall(struct.pack('>BxH2i', 2, 2, 0, -308))  # raw + ExtendedDesktopSize
s.sendall(struct.pack('>BBHHHH', 3, 0, 0, 0, 16, 16))
time.sleep(1)
s.sendall(struct.pack('>BxHHBxIHHHHI', 251, 1706, 898, 1, 0, 0, 0, 1706, 898, 0))
time.sleep(3)
EOF
size=$(in_app xdotool getdisplaygeometry || true)
[ "$size" = "640 480" ] || fail "a viewer resized the desktop to $size"

echo "== Listening for sound"
peak=0
for _ in $(seq 1 6); do
    # The game mutes itself when it isn't the active window
    in_app xdotool search --onlyvisible --name 'Brood War|^Starcraft' windowactivate > /dev/null 2>&1 || true
    peak=$(in_app sh -c '
        export PULSE_SERVER=unix:/tmp/pulseaudio.sock
        for p in /proc/[0-9]*/environ; do
            cookie=$(tr "\0" "\n" < "$p" 2>/dev/null | sed -n "s/^PULSE_COOKIE=//p")
            [ -n "$cookie" ] && export PULSE_COOKIE="$cookie" && break
        done
        timeout 5 parec -d "$(pactl get-default-sink).monitor" --format=s16le --channels=1 --rate=8000 || true' \
        | od -An -v -t d2 | awk '{for (i = 1; i <= NF; i++) {v = $i < 0 ? -$i : $i; if (v > m) m = v}} END {print m + 0}') || true
    [ "${peak:-0}" -gt 200 ] && break
done
screenshot game
[ "${peak:-0}" -gt 200 ] || fail "game is running but silent (peak ${peak:-none})"

echo "::notice title=scbw smoke test::game running with sound, peak $peak of 32767 | windows: $(windows | paste -sd';')"
docker rm -f "$name" > /dev/null
