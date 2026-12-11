#!/usr/bin/env bash
set -euo pipefail

state=$1
package=$2
scripts=$(cd -- "$(dirname -- "$0")" && pwd)
share="$state/share"
image=noble-server-cloudimg-amd64.img
image_url=https://cloud-images.ubuntu.com/noble/current
ssh_port=2222
direct_port=21118
forward_port=${PR118_GUEST_FORWARD_PORT:-$direct_port}

fetch_image() {
    curl --fail --silent --show-error --location --retry 3 "$image_url/$image" -o "$state/$image"
    curl --fail --silent --show-error --location --retry 3 "$image_url/SHA256SUMS" -o "$state/SHA256SUMS"
    (cd "$state" && sha256sum --check --ignore-missing SHA256SUMS)
    qemu-img create -q -F qcow2 -b "$state/$image" -f qcow2 "$state/guest.qcow2" 24G
    sha256sum "$state/$image" | awk '{print "guest_image_sha256=" $1}'
}

cloud_init_seed() {
    ssh-keygen -q -t ed25519 -N '' -f "$state/key"
    cat > "$state/user-data" <<EOF
#cloud-config
users:
  - name: e2e
    uid: $(id -u)
    shell: /bin/bash
    groups: [adm, sudo, video, input]
    sudo: ALL=(ALL) NOPASSWD:ALL
    ssh_authorized_keys:
      - $(cat "$state/key.pub")
ssh_pwauth: false
EOF
    printf 'instance-id: pr118\nlocal-hostname: pr118-guest\n' > "$state/meta-data"
    cloud-localds "$state/seed.img" "$state/user-data" "$state/meta-data"
}

start_guest() {
    local -a video=(-vga virtio)
    if [[ "${PR118_CHECKS:-}" == scrollbar ]]; then
        # The headless Flutter engine has a 2400 × 1800 physical viewport.
        video=(-device virtio-vga,xres=3840,yres=2160)
    elif [[ "$PR118_BACKEND" == cosmic-portal ]]; then
        video=(-device virtio-vga,xres=3840,yres=2160 -device qemu-xhci -device usb-tablet
            -qmp "unix:$state/monitor.sock,server=on,wait=off")
    fi
    qemu-system-x86_64 -enable-kvm -cpu host -smp 4 -m 4096 -display none "${video[@]}" \
        -drive "if=virtio,format=qcow2,file=$state/guest.qcow2" \
        -drive "if=virtio,format=raw,file=$state/seed.img,readonly=on" \
        -nic "user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:$ssh_port-:22,hostfwd=tcp:127.0.0.1:$forward_port-:$direct_port" \
        -virtfs "local,path=$share,mount_tag=pr118,security_model=none" \
        -serial "file:$state/guest-console.log" -daemonize -pidfile "$state/qemu.pid"
}

guest() {
    ssh -i "$state/key" -p "$ssh_port" -o BatchMode=yes -o ConnectTimeout=3 \
        -o StrictHostKeyChecking=accept-new -o "UserKnownHostsFile=$state/known_hosts" \
        e2e@127.0.0.1 "$@"
}

diagnose_service() {
    guest sudo bash -s <<'EOF'
set -euo pipefail
systemctl show rustdesk -p ActiveState -p MainPID -p NRestarts
journalctl --no-pager -u rustdesk -n 60
journalctl --no-pager -n 35 _COMM=xdg-desktop-por
shopt -s nullglob
for path in /{root,home/e2e}/.local/share/logs/{RustDesk,rustdesk}/{server,service}/*.log; do
    echo "$path"
    awk 'tolower($0) ~ /error|warn|panic|uinput|wayland|pipewire|portal|--server|--service/' "$path" | tail -60
done
EOF
}

wait_for_ssh() {
    for attempt in {1..90}; do
        if guest true 2>/dev/null; then return; fi
        kill -0 "$(cat "$state/qemu.pid")"
        sleep 2
    done
    echo 'The dedicated Linux guest did not start SSH' >&2
    return 1
}

if [[ "$package" == diagnostics ]]; then
    diagnose_service
    exit
fi

mode=$3
[[ "$mode" == legacy || "$mode" == high-resolution ]]
case "$PR118_BACKEND" in
    installed) desktop=x11 ;;
    installed-wayland) desktop=wayland ;;
    cosmic-portal) desktop=cosmic ;;
    *) echo "Unknown installed guest backend: $PR118_BACKEND" >&2; exit 1 ;;
esac

mkdir -m 700 -p "$state" "$share"
cp "$package" "$share/rustdesk.deb"
cp "$scripts/guest_desktop.sh" "$scripts/portable.py" "$scripts/wheel_probe.py" "$share/"
if [[ "$desktop" == cosmic ]]; then
    cp "$scripts/cosmic_guest.sh" "$share/"
fi
if [[ "$desktop" != x11 ]]; then
    cp "$scripts/portal_probe.py" "$share/"
fi
if [[ -n "${PR118_GUEST_PASSWORD_FILE:-}" ]]; then
    install -m 600 "$PR118_GUEST_PASSWORD_FILE" "$share/password"
else
    (umask 077; python3 -c 'import secrets; print(secrets.token_hex(16), end="")' > "$share/password")
fi
fetch_image
cloud_init_seed
start_guest
wait_for_ssh
guest 'sudo cloud-init status --wait'
guest 'sudo mkdir -p /mnt/pr118 && sudo mount -t 9p -o trans=virtio,version=9p2000.L pr118 /mnt/pr118'
if [[ "$desktop" == cosmic ]]; then
    guest 'bash /mnt/pr118/cosmic_guest.sh'
else
    guest "bash /mnt/pr118/guest_desktop.sh $mode $desktop"
fi
