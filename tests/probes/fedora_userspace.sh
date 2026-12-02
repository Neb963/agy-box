#!/bin/bash
# Fedora-native userspace checks only; the real Fedora VM proves host MAC,
# systemd, Btrfs and the installed runtime. Never mount the Docker socket.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
[[ ${GITHUB_SHA:-} =~ ^[0-9a-f]{40}$ ]]
test "$(git rev-parse HEAD)" = "$GITHUB_SHA"
source_image=registry.fedoraproject.org/fedora:43
tag="agybox-fedora-userspace-ci:$GITHUB_SHA"
tmp=$(mktemp -d)
cleanup() {
  status=$?
  trap - EXIT
  docker image rm "$tag" >/dev/null 2>&1 || :
  rm -rf -- "$tmp"
  exit "$status"
}
trap cleanup EXIT
# Export only tracked source from the exact commit, not .git or credentials.
mkdir "$tmp/source"
git archive "$GITHUB_SHA" | tar -xf - -C "$tmp/source"
docker pull "$source_image"
base=$(docker image inspect --format '{{index .RepoDigests 0}}' "$source_image")
[[ $base =~ ^registry\.fedoraproject\.org/fedora@sha256:[0-9a-f]{64}$ ]]
printf 'Fedora userspace commit=%s base=%s\n' "$GITHUB_SHA" "$base"
# Only the disposable package-preparation image needs network access.
docker build --tag "$tag" --build-arg "FEDORA_BASE=$base" - <<'DOCKERFILE'
ARG FEDORA_BASE=registry.fedoraproject.org/fedora:43
FROM ${FEDORA_BASE}
RUN dnf -y --setopt=install_weak_deps=False install python3 python3-gobject gtk3 gtk4 vte291 gobject-introspection xorg-x11-server-Xvfb xorg-x11-xauth weston dbus-daemon procps-ng shadow-utils dejavu-sans-mono-fonts rsync git-core && \
    dnf clean all && dbus-uuidgen > /etc/machine-id && \
    dbus-uuidgen --ensure=/etc/machine-id && \
    useradd --uid 20001 --create-home --shell /bin/bash agyci
DOCKERFILE
# No host network, privileged mode, host credentials or host runtime socket.
# The read-only export is the sole host mount. Use the real Fedora Python/GTK/VTE.
docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges \
  --user agyci --workdir /src --mount "type=bind,src=$tmp/source,dst=/src,readonly" \
  --env HOME=/home/agyci --env PYTHONDONTWRITEBYTECODE=1 --env LC_ALL=C.UTF-8 \
  "$tag" /bin/bash -euc '
    . /etc/os-release
    test "$ID" = fedora && test "$VERSION_ID" = 43
    test "$(id -u)" = 20001
    test ! -S /var/run/docker.sock
    grep -qxE "[0-9a-f]{32}" /etc/machine-id
    echo "PASS: disposable D-Bus machine identity initialized"
    python3 --version
    rpm -q python3 python3-gobject gtk3 gtk4 vte291 gobject-introspection xorg-x11-server-Xvfb dbus-daemon
    rpm -qf /usr/lib64/girepository-1.0/xlib-2.0.typelib
    python3 -B -m unittest discover -s tests/unit -p "test_*.py" -v
    python3 -B -m unittest discover -s tests/probes -p "test_*.py" -v
    mkdir -m 0700 /tmp/agy-ci-runtime
    export XDG_RUNTIME_DIR=/tmp/agy-ci-runtime
    GDK_BACKEND=x11 xvfb-run -a dbus-run-session -- python3 -B tests/integration/cold_gui_ci.py
    xvfb-run -a dbus-run-session -- python3 -B -m unittest discover -s tests/integration -p "test_gui_ci.py" -v
    dbus-run-session -- bash tests/probes/fedora_wayland.sh
    echo "PASS: Fedora 43 userspace deterministic suites and real GTK/VTE on X11 and native Wayland; not host kernel acceptance"
  '
