#!/usr/bin/env bash
# Run only in a disposable distro container with /packages mounted read-only.
set -euo pipefail
if command -v apt-get >/dev/null; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y --no-install-recommends /packages/*.deb xvfb xauth fonts-dejavu-core desktop-file-utils
    remove=(apt-get remove -y deskrelay-desktop)
else
    dnf install -y --setopt=install_weak_deps=False /packages/*.rpm xorg-x11-server-Xvfb xorg-x11-xauth dejavu-sans-fonts desktop-file-utils
    remove=(dnf remove -y deskrelay-desktop)
fi
entry=/usr/share/applications/deskrelay.desktop
desktop-file-validate "$entry"
grep -Fx 'Exec=/opt/deskrelay/DeskRelay' "$entry"
Xvfb :99 -screen 0 1280x800x24 -nolisten tcp &
server=$!
trap 'kill "$server" || true' EXIT
for i in {1..50}; do
    [[ -S /tmp/.X11-unix/X99 ]] && break
    sleep 0.1
done
DISPLAY=:99 QT_QPA_PLATFORM=xcb timeout 60 /opt/deskrelay/DeskRelay --smoke-test
"${remove[@]}"
test ! -e /opt/deskrelay/DeskRelay
test ! -e "$entry"
