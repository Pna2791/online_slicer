# Headless OrcaSlicer batch slicing (Xvfb + extracted AppImage; no FUSE mount).
FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive \
    DISPLAY=:99 \
    BATCH_SLICE_ROOT=/app \
    GDK_BACKEND=x11 \
    XDG_SESSION_TYPE=x11 \
    XDG_RUNTIME_DIR=/tmp/xdg-runtime \
    LIBGL_ALWAYS_SOFTWARE=1 \
    GALLIUM_DRIVER=llvmpipe \
    QT_QPA_PLATFORM=xcb \
    MPLBACKEND=Agg

ARG ORCASLICER_APPIMAGE_URL=https://github.com/OrcaSlicer/OrcaSlicer/releases/download/v2.2.0/OrcaSlicer_Linux_V2.2.0.AppImage

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    python3 \
    python3-pip \
    python3-venv \
    xvfb \
    libgl1 \
    libgl1-mesa-dri \
    libgl1-mesa-glx \
    libglapi-mesa \
    libgles2-mesa \
    libosmesa6 \
    libnvidia-egl-wayland1 \
    libglew2.2 \
    libglu1-mesa \
    libglib2.0-0 \
    libgtk-3-0 \
    libdbus-1-3 \
    libxkbcommon-x11-0 \
    libxkbcommon0 \
    libnss3 \
    libasound2 \
    libxrandr2 \
    libxi6 \
    libxcursor1 \
    libdrm2 \
    libegl1 \
    libxcomposite1 \
    libxdamage1 \
    libxfixes3 \
    libfontconfig1 \
    libfreetype6 \
    libharfbuzz0b \
    libpango-1.0-0 \
    libcairo2 \
    libgdk-pixbuf-2.0-0 \
    libgstreamer1.0-0 \
    libgstreamer-plugins-base1.0-0 \
    libwebkit2gtk-4.0-37 \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /tmp/xdg-runtime && chmod 700 /tmp/xdg-runtime

WORKDIR /opt/orca
RUN set -eux; \
    curl -fSL "${ORCASLICER_APPIMAGE_URL}" -o OrcaSlicer.AppImage; \
    chmod +x OrcaSlicer.AppImage; \
    ./OrcaSlicer.AppImage --appimage-extract; \
    test -x squashfs-root/AppRun; \
    mv squashfs-root extracted; \
    rm -f OrcaSlicer.AppImage

ENV ORCA_PATH=/opt/orca/extracted/AppRun

WORKDIR /app
EXPOSE 8000
COPY requirements.txt .
RUN pip3 install --no-cache-dir -r requirements.txt

COPY batch_slice.py .
COPY main.py .
COPY slicer/ slicer/
COPY config.docker.yaml ./config.docker.yaml
COPY files/presets/ files/presets/

RUN mkdir -p files/inputs files/outputs

COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

ENTRYPOINT ["/entrypoint.sh"]
CMD []
