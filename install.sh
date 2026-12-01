#!/bin/sh
set -eu
# The owner explicitly runs this script from the extracted trusted release.
# Do not execute a downloaded installer as part of an unattended login.
exec /usr/bin/python3 -I "$(dirname -- "$0")/install.py" "$@"
