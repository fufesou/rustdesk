FROM ubuntu:24.04 AS runtime

RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    dbus-x11 fonts-dejavu-core gstreamer1.0-pipewire iproute2 libasound2t64 libayatana-appindicator3-1 \
    libegl1 libgl1-mesa-dri libgtk-3-0t64 libgstreamer1.0-0 libgstreamer-plugins-base1.0-0 \
    libpulse0 libunwind8 libva-drm2 libva-x11-2 libva2 libvdpau1 libxcb-randr0 libxcb-shape0 libxcb-xfixes0 \
    libxdo3 libxfixes3 openbox pulseaudio python3 xauth xdotool xterm xvfb \
    && apt-get clean

FROM runtime
ARG PACKAGE
COPY ${PACKAGE} /stage/rustdesk.deb
RUN dpkg-deb -x /stage/rustdesk.deb / && useradd --create-home fixture
USER fixture
ENV DISPLAY=:99 XDG_SESSION_TYPE=x11 LIBGL_ALWAYS_SOFTWARE=1
CMD ["sleep", "infinity"]
