#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
test -x dist/DeskRelay/DeskRelay
test "$(uname -m)" = x86_64
out="$PWD/dist"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
root="$work/tree"
mkdir -p "$root/opt" "$root/usr/share/applications" "$root/usr/share/icons/hicolor/256x256/apps"
cp -a dist/DeskRelay "$root/opt/deskrelay"
cp packaging/deskrelay.png "$root/usr/share/icons/hicolor/256x256/apps/deskrelay.png"
cat > "$root/usr/share/applications/deskrelay.desktop" <<'ENTRY'
[Desktop Entry]
Type=Application
Name=DeskRelay
Exec=/opt/deskrelay/DeskRelay
Icon=deskrelay
Terminal=false
Categories=Utility;
ENTRY

if command -v dpkg-deb >/dev/null; then
    mkdir "$root/DEBIAN"
    cat > "$root/DEBIAN/control" <<'DEB'
Package: deskrelay-desktop
Version: 2.0.0~beta1
Architecture: amd64
Maintainer: DeskRelay <149262556+ForIntX@users.noreply.github.com>
Depends: libc6 (>= 2.35), libgl1, libegl1, libxkbcommon-x11-0, libxcb-cursor0, libglib2.0-bin, libfontconfig1, libdbus-1-3, libx11-xcb1, libxcb-icccm4, libxcb-keysyms1, libxcb-randr0, libxcb-xfixes0, libxcb-sync1, libxcb-shape0, libstdc++6
Recommends: wmctrl
Description: DeskRelay desktop task monitor and session restorer
DEB
    dpkg-deb --root-owner-group -Zgzip -z5 --build "$root" "$out/DeskRelay-amd64.deb"
    mv "$root/DEBIAN" "$work/control"
fi

if command -v rpmbuild >/dev/null; then
    cat > "$work/deskrelay.spec" <<'RPM'
Name: deskrelay-desktop
Version: 2.0.0
Release: 0.beta1
Summary: DeskRelay desktop task monitor and session restorer
License: LicenseRef-DeskRelay
Requires: glib2, libglvnd-glx, libglvnd-egl, libxkbcommon-x11, xcb-util-cursor, xcb-util-wm, xcb-util-keysyms, libX11-xcb, fontconfig, dbus-libs, libstdc++
Recommends: wmctrl
AutoReqProv: no
%global __os_install_post %{nil}
%global _build_id_links none
%description
DeskRelay desktop task monitor and session restorer.
%install
mkdir -p "%{buildroot}"
cp -a "%{tree}/." "%{buildroot}/"
%files
/opt/deskrelay
/usr/share/applications/deskrelay.desktop
/usr/share/icons/hicolor/256x256/apps/deskrelay.png
RPM
    rpmbuild -bb --define "_tmppath $work" --define "_dbpath $work/rpmdb" --define "_topdir $work/rpm" --define "tree $root" "$work/deskrelay.spec"
    cp "$work"/rpm/RPMS/x86_64/*.rpm "$out/DeskRelay-x86_64.rpm"
fi

if [[ -n "${APPIMAGE_RUNTIME:-}" ]]; then
    sed 's@Exec=/opt/deskrelay/DeskRelay@Exec=DeskRelay@' "$root/usr/share/applications/deskrelay.desktop" > "$root/deskrelay.desktop"
    cp packaging/deskrelay.png "$root/deskrelay.png"
    cat > "$root/AppRun" <<'RUN'
#!/bin/sh
exec "$APPDIR/opt/deskrelay/DeskRelay" "$@"
RUN
    chmod +x "$root/AppRun"
    mksquashfs "$root" "$work/payload" -all-root -noappend -no-progress -comp gzip
    cat "$APPIMAGE_RUNTIME" "$work/payload" > "$out/DeskRelay-x86_64.AppImage"
    chmod +x "$out/DeskRelay-x86_64.AppImage"
fi
