FROM linuxmintd/mint22.3-amd64

ENV DEBIAN_FRONTEND=noninteractive
ENV LANG=en_US.UTF-8
ENV LC_ALL=en_US.UTF-8

RUN apt-get update && apt-get install -y --no-install-recommends \
    locales \
    ca-certificates \
    curl \
    sudo \
    procps \
    && locale-gen en_US.UTF-8 \
    && update-locale LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8 \
    && apt-get install -y --no-install-recommends \
    cinnamon \
    cinnamon-settings-daemon \
    nemo \
    xed \
    gnome-terminal \
    mint-themes \
    mint-y-icons \
    firefox \
    dconf-cli \
    libglib2.0-bin \
    libgtk-3-bin \
    adwaita-icon-theme \
    fonts-dejavu-core \
    fonts-noto-core \
    xvfb \
    dbus-x11 \
    x11-utils \
    mesa-utils \
    libgl1-mesa-dri \
    libglx-mesa0 \
    scrot \
    imagemagick \
    wmctrl \
    xdotool \
    x11vnc \
    novnc \
    websockify \
    python3 \
    python3-pip \
    python3-gi \
    python3-gi-cairo \
    gir1.2-gtk-3.0 \
    python3-pil \
    python3-pytest \
    && (apt-get install -y --no-install-recommends chromium || true) \
    && rm -rf /var/lib/apt/lists/*

# Create non-root Mint user at UID/GID 1000 (replacing Ubuntu's default uid 1000 user if present)
RUN existing_user="$(getent passwd 1000 | cut -d: -f1 || true)"; \
    if [ -n "$existing_user" ] && [ "$existing_user" != "mint" ]; then userdel -r "$existing_user" 2>/dev/null || true; fi; \
    existing_group="$(getent group 1000 | cut -d: -f1 || true)"; \
    if [ -n "$existing_group" ] && [ "$existing_group" != "mint" ]; then groupdel "$existing_group" 2>/dev/null || true; fi; \
    groupadd -g 1000 mint 2>/dev/null || true; \
    useradd -m -u 1000 -g 1000 -s /bin/bash mint \
    && echo "mint ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/mint-nopasswd \
    && chmod 0440 /etc/sudoers.d/mint-nopasswd

# Prepare Chromium/Helium/Chrome managed policy directories and policy helper for container tests
RUN mkdir -p /etc/chromium/policies/managed /etc/helium/policies/managed /etc/opt/chrome/policies/managed \
    && chmod 0755 /etc/chromium/policies/managed /etc/helium/policies/managed /etc/opt/chrome/policies/managed

COPY scripts/pigmint-browser-policy /usr/local/bin/pigmint-browser-policy
COPY docker/entrypoint.sh /usr/local/bin/pigmint-container-entrypoint
COPY data/pigmint.desktop /usr/share/applications/pigmint.desktop
COPY favicon.svg /usr/share/icons/hicolor/scalable/apps/pigmint.svg
RUN gtk-update-icon-cache -f -t /usr/share/icons/hicolor >/dev/null 2>&1 || true \
    && printf '#!/usr/bin/env bash\nPYTHONPATH=/workspace exec python3 -m pigmint "$@"\n' > /usr/local/bin/pigmint \
    && printf '#!/usr/bin/env bash\nPYTHONPATH=/workspace exec python3 -m pigmint gui "$@"\n' > /usr/local/bin/pigmint-gui \
    && chmod 0755 /usr/local/bin/pigmint /usr/local/bin/pigmint-gui /usr/local/bin/pigmint-browser-policy /usr/local/bin/pigmint-container-entrypoint

WORKDIR /workspace
USER mint

EXPOSE 5900 6080

ENTRYPOINT ["/usr/local/bin/pigmint-container-entrypoint"]
CMD ["--vnc"]
