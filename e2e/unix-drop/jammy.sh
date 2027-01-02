#!/usr/bin/env bash
# Use a separate kernel even if the runner itself is on a newer Azure image.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
lab=$(mktemp -d "$RUNNER_TEMP/jammy-XXXXXXXX")
root="$lab/rootfs"

prepare_guest() {
    docker run --name drop-jammy -i ubuntu:22.04 bash -eu <<'IMAGE'
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
image=$(apt-cache depends linux-image-generic | sed -nE 's/^ *Depends: (linux-image-5\.15\..*-generic)$/\1/p')
[[ "$image" == linux-image-5.15.*-generic ]]
echo "Installing $image"
apt-get install -y --no-install-recommends "$image" initramfs-tools systemd-sysv kmod udev \
    dbus-x11 fuse3 xauth xdotool xvfb x11-utils nautilus python3-gi gir1.2-atspi-2.0 \
    at-spi2-core gir1.2-gtk-3.0 libgdk-pixbuf2.0-bin libsodium23 fonts-dejavu-core openbox
useradd --create-home probe
test -s "/boot/initrd.img-${image#linux-image-}"
mkdir -p /opt/drop
cat >/etc/systemd/system/drop-test.service <<'SERVICE'
[Unit]
Requires=dbus.service
After=dbus.service
SuccessAction=poweroff
FailureAction=poweroff
[Service]
Type=oneshot
User=probe
WorkingDirectory=/opt/drop
ExecStart=/bin/bash test.sh
Environment=GITHUB_ACTIONS=true LC_ALL=C.UTF-8
TimeoutStartSec=14min
StandardOutput=tty
StandardError=inherit
TTYPath=/dev/ttyS0
SERVICE
IMAGE
}

stage_test() {
    mkdir "$root"
    # With the container marker systemd ignores systemd.unit on the VM command line.
    docker export drop-jammy | sudo tar --numeric-owner --exclude=.dockerenv -x -C "$root"
    [[ ! -e "$root/.dockerenv" ]]
    local app="$root/opt/drop"
    sudo install -D target/debug/examples/preview_drop "$app/target/debug/examples/preview_drop"
    sudo install -d "$app/e2e/unix-drop"
    sudo install -m 644 e2e/unix-drop/x11{,_kio,_preview,_review,_session}.py "$app/e2e/unix-drop/"
    sudo tee "$app/test.sh" >/dev/null <<'TEST'
set -euo pipefail
echo "Guest Linux $(uname -r), test uid $(id -u)"
[[ $(uname -r) == 5.15.*-generic && $(id -u) != 0 ]]
dpkg-query -W nautilus libglib2.0-0
ls -l /dev/fuse
[[ -r /dev/fuse && -w /dev/fuse ]]
failed=0
for sample in newtxt new600000; do
    echo "Testing nautilus with $sample"
    desktop=$(mktemp -d)
    HOME="$desktop" XDG_RUNTIME_DIR="$desktop" XDG_SESSION_TYPE=x11 GDK_BACKEND=x11 \
        timeout 380s xvfb-run -a dbus-run-session -- bash -ec '
            openbox >/dev/null 2>&1 &
            /usr/bin/python3 -u e2e/unix-drop/x11_kio.py nautilus "$1"
        ' check "$sample" || failed=1
done
echo "Guest drop failures=$failed"
exit "$failed"
TEST
    sudo install -m 644 "$root"/boot/vmlinuz-5.15.*-generic "$lab/kernel"
    sudo install -m 644 "$root"/boot/initrd.img-5.15.*-generic "$lab/initrd"
    sudo mkfs.ext4 -q -d "$root" "$lab/guest.img" 4G
}

boot_guest() {
    # No network, shared directories or runner credentials in the guest.
    sudo -n runuser -u "$(id -un)" -g kvm -- timeout 15m qemu-system-x86_64 \
        -enable-kvm -m 3072 -smp 2 -nic none -display none -monitor none -serial stdio -no-reboot \
        -kernel "$lab/kernel" -initrd "$lab/initrd" \
        -drive "file=$lab/guest.img,format=raw,if=virtio,snapshot=on" \
        -append 'root=/dev/vda rw console=ttyS0 quiet systemd.unit=drop-test.service' \
        | stdbuf -oL tr -d '\r' | tee "$lab/serial.log"
    grep -Fx 'Guest drop failures=0' "$lab/serial.log"
}

prepare_guest
stage_test
boot_guest
