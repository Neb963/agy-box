# The immutable base digest was exercised by P0 compatibility CI.
FROM ubuntu:24.04@sha256:562111b88caa79c71391c0c4d3c2114a7d5c35915c20561fd893cb1e07929e6b
LABEL io.agy-box.image="true"
RUN apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=20 -o Acquire::https::Timeout=20 -o APT::Update::Error-Mode=any update && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=20 -o Acquire::https::Timeout=20 install -y --no-install-recommends \
      ca-certificates curl git gh tmux python3 python3-venv python3-pip \
      nodejs npm build-essential pkg-config sudo dbus python3-dbus \
      gnome-keyring libsecret-tools iproute2 procps \
    && rm -rf /var/lib/apt/lists/* \
    && if id ubuntu >/dev/null 2>&1; then userdel -r ubuntu; fi \
    && groupadd --gid 1000 agy \
    && useradd --uid 1000 --gid 1000 --create-home --shell /bin/bash agy \
    && install -d -m 0700 -o 1000 -g 1000 /workspace \
    && printf 'agy ALL=(root) NOPASSWD: ALL\n' > /etc/sudoers.d/90-agy-box \
    && chmod 0440 /etc/sudoers.d/90-agy-box && visudo -c \
    && git config --system --add credential.https://github.com.helper '' \
    && git config --system --add credential.https://github.com.helper '/usr/bin/gh auth git-credential' \
    && git config --system --add include.path '/home/agy/.config/agy-box/git-identity.gitconfig' \
    && install -d -m 0755 /usr/share/agy-box \
    && dpkg-query -W -f='${binary:Package}\t${Version}\n' | LC_ALL=C sort > /usr/share/agy-box/packages.tsv
COPY --chown=0:0 --chmod=0555 container/auth_session.py /usr/local/lib/agy-box/auth_session.py
COPY container/parser.py /usr/local/lib/agy-box/parser.py
COPY --chown=0:0 --chmod=0555 container/listing.py /usr/local/lib/agy-box/listing.py
COPY --chown=0:0 --chmod=0555 container/terminal.py /usr/local/lib/agy-box/terminal.py
COPY --chown=0:0 --chmod=0444 container/tmux.conf /etc/agy-box/tmux.conf
ENV HOME=/home/agy LANG=C.UTF-8 TERM=xterm-256color
USER 1000:1000
WORKDIR /workspace
CMD ["/usr/bin/sleep", "infinity"]
