# StarCraft: Brood War under Wine, played in the browser with sound (noVNC + PulseAudio).
# Web UI on 5800, plain VNC (no sound) on 5900.
#
# The game itself is not in the image: it is read from /config/bw, which must be writable by UID 1000.
# kubernetes/starcraft fills it from the old ageo24/sc-bw-vnc:1.0 image.
FROM jlesage/baseimage-gui:ubuntu-24.04-v4.15.4

ARG WINE_VERSION=11.0.0.0~noble-1

RUN dpkg --add-architecture i386 && \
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
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

COPY --chmod=755 startapp.sh /startapp.sh
COPY starcraft.reg /defaults/starcraft.reg
COPY main-window-selection.xml /etc/openbox/main-window-selection.xml

RUN set-cont-env APP_NAME "StarCraft"

# The game runs in a 640x480 window, so a small desktop makes it larger in the browser.
ENV WEB_AUDIO=1 \
    KEEP_APP_RUNNING=1 \
    DISPLAY_WIDTH=800 \
    DISPLAY_HEIGHT=600
