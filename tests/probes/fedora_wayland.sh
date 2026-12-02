#!/bin/bash
# Seatless synthetic compositor, not a claim of KDE desktop acceptance.
# No host display or credentials; this runs inside the unprivileged Fedora container.
set -euo pipefail
test "$(id -u)" = 20001
test ! -S /var/run/docker.sock
test -n "$XDG_RUNTIME_DIR"
unset DISPLAY WAYLAND_DISPLAY
export GDK_BACKEND=wayland
export WAYLAND_DISPLAY=agy-ci-wayland
log=$(mktemp)
weston --version
weston --backend=headless --renderer=pixman --shell=kiosk --no-config \
  --width=1440 --height=900 --idle-time=0 --socket="$WAYLAND_DISPLAY" --log="$log" &
compositor=$!
cleanup() {
  result=$?
  trap - EXIT
  if [[ $result != 0 ]]; then tail -30 "$log" >&2; fi
  kill "$compositor" 2>/dev/null || :
  wait "$compositor" 2>/dev/null || :
  rm -f "$log"
  exit "$result"
}
trap cleanup EXIT
for attempt in $(seq 1 100); do
  kill -0 "$compositor"
  if [[ -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ]]; then break; fi
  sleep .1
done
test -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY"
python3 -B -c 'import gi; gi.require_version("Gtk","3.0"); gi.require_version("Gdk","3.0"); from gi.repository import Gtk,Gdk; d=Gdk.Display.get_default(); assert d is not None and d.__gtype__.name == "GdkWaylandDisplay"; print("Native GTK backend:", d.__gtype__.name)'
python3 -B tests/integration/cold_gui_ci.py
# Xvfb retains the full suite including real clipboard ownership. A
# seatless compositor cannot prove interactive keyboard/clipboard behavior.
PYTHONPATH=/src/tests/integration:/src python3 -B -m unittest -v \
  test_gui_ci.GuiTests.test_metadata_views_load_only_when_visible \
  test_gui_ci.GuiTests.test_actual_vte_spawn_and_stale_startup_controls \
  test_gui_ci.GuiTests.test_resource_controls_available_for_stopped_box \
  test_gui_ci.GuiTests.test_partial_outcome_visible_without_reopening_operations
kill -0 "$compositor"
echo "PASS: actual Fedora native Wayland GTK/VTE, no X11 fallback"
