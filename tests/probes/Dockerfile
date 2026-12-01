# Disposable P0 compatibility fixture, not the production box image.
FROM ubuntu:24.04@sha256:562111b88caa79c71391c0c4d3c2114a7d5c35915c20561fd893cb1e07929e6b
RUN apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=20 -o Acquire::https::Timeout=20 -o APT::Update::Error-Mode=any update && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=20 -o Acquire::https::Timeout=20 install -y --no-install-recommends \
      dbus gnome-keyring libsecret-tools python3 python3-dbus sudo tmux gh \
    && rm -rf /var/lib/apt/lists/* \
    && if id ubuntu >/dev/null 2>&1; then userdel -r ubuntu; fi \
    && useradd --create-home --uid 1000 --shell /bin/bash agy \
    && printf 'agy ALL=(root) NOPASSWD: ALL\n' > /etc/sudoers.d/90-agy-p0 \
    && chmod 0440 /etc/sudoers.d/90-agy-p0 && visudo -c
COPY compatibility.py /opt/probes/compatibility.py
RUN printf 'set -g status off\nset -g set-clipboard off\n' > /opt/probes/tmux.conf
ENV HOME=/home/agy LANG=C.UTF-8 TERM=xterm-256color AGY_BOX_P0=1
USER agy
WORKDIR /home/agy
CMD ["sleep", "infinity"]
