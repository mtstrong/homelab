# StarCraft: Brood War under Wine, played in the browser with sound (noVNC + PulseAudio).
# Web UI on 5800, plain VNC (no sound) on 5900.
#
# The game itself is not in the image: it is read from /config/bw, which must be writable by UID 1000.
# kubernetes/starcraft fills it from the old ageo24/sc-bw-vnc:1.0 image.
FROM jlesage/baseimage-gui:ubuntu-24.04-v4.15.4

ARG WINE_VERSION=11.0.0.0~noble-1

# The base image has no user database or log folder at build time, which breaks package install scripts.
# init_env creates temporary ones, as its add-pkg helper does (add-pkg itself skips recommended packages).
RUN . /opt/base/bin/cmn-pkg && \
    init_env && \
    dpkg --add-architecture i386 && \
    apt-get update && \
    apt-get install -y --no-install-recommends ca-certificates wget && \
    wget -qO /etc/apt/keyrings/winehq-archive.key https://dl.winehq.org/wine-builds/winehq.key && \
    wget -qP /etc/apt/sources.list.d/ https://dl.winehq.org/wine-builds/ubuntu/dists/noble/winehq-noble.sources && \
    apt-get update && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --install-recommends \
        winehq-stable=${WINE_VERSION} \
        wine-stable=${WINE_VERSION} \
        wine-stable-amd64=${WINE_VERSION} \
        wine-stable-i386=${WINE_VERSION} && \
    # These rules name groups that cleanup_env discards, and dpkg refuses to run with unknown ones
    : > /var/lib/dpkg/statoverride && \
    cleanup_env

COPY --chmod=755 startapp.sh /startapp.sh
COPY starcraft.reg /defaults/starcraft.reg
COPY main-window-selection.xml /etc/openbox/main-window-selection.xml

RUN set-cont-env APP_NAME "StarCraft"

# Always enlarge the picture to fit the browser, and never let a browser resize the desktop: it is shared,
# and the full-screen game needs it to stay 640x480. XVNC_SERVER_CUSTOM_PARAMS below also
# makes the server refuse, for pages opened before an update.
# The new ?v= makes browsers and Cloudflare drop their cached copy of the script.
RUN cd /opt/noVNC && \
    sed -i "s/let resize = 'remote';/let resize = 'scale';/; \
        s/scaleViewport = UI.getSetting('resize') === 'scale'/scaleViewport = UI.getSetting('resize') !== 'off'/; \
        s/resizeSession = UI.getSetting('resize') === 'remote'/resizeSession = false/" app/ui.js && \
    [ "$(grep -cE "let resize = 'scale'|scaleViewport = .* !== 'off'|resizeSession = false" app/ui.js)" = 5 ] && \
    grep -q 'app/ui\.js?v=' index.html && sed -i 's/app\/ui\.js?v=/&fit-/' index.html

# WINEARCH=wow64 runs 32-bit programs through 64-bit system calls. Without it, Wine dies with "socket :
# Function not implemented" where the container's seccomp profile blocks the 32-bit socketcall.
# The game switches the desktop to 640x480 while it runs; this size is for the launcher.
ENV WINEARCH=wow64 \
    XVNC_SERVER_CUSTOM_PARAMS=-AcceptSetDesktopSize=0 \
    WEB_AUDIO=1 \
    KEEP_APP_RUNNING=1 \
    DISPLAY_WIDTH=800 \
    DISPLAY_HEIGHT=600
