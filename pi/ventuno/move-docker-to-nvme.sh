#!/bin/bash
# Move Docker's data off the VENTUNO Q's nearly full eMMC onto the NVMe (/mnt/llm). Run on the board:
#   sudo ./move-docker-to-nvme.sh            copy both stores to the NVMe and switch over; the old copies are kept
#   sudo ./move-docker-to-nvme.sh finish     once everything works: delete the old copies (this is what frees the eMMC)
#   sudo ./move-docker-to-nvme.sh undo       go back to the eMMC
#
# Docker 29 keeps images in containerd's store, so there are two directories to move: /var/lib/docker and
# /var/lib/containerd. Each is bind-mounted from the NVMe (two lines in /etc/fstab), so no Docker or containerd setting
# changes. Both services are told not to start unless those mounts are there: without the NVMe they stay down instead
# of starting on an empty directory. Stopping Docker stops every running container; the ones that were running are
# started again at the end.
set -euo pipefail
NV=/mnt/llm; DIRS="docker containerd"; TAG="# docker on the NVMe (move-docker-to-nvme.sh)"
die() { echo "STOP: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run it with sudo"
dropin() { echo "/etc/systemd/system/$1.service.d/nvme.conf"; }
busy() { grep -cE " /var/lib/(docker|containerd)/| /run/containerd/io.containerd" /proc/mounts || true; }
stop_all() {
    systemctl stop docker.socket docker.service; systemctl stop containerd.service
    [ "$(busy)" = 0 ] || die "containers still hold mounts after the stop; nothing was changed. Reboot and run this again."
}
start_all() { systemctl daemon-reload; systemctl start containerd.service docker.service docker.socket; }

case "${1:-move}" in
move)
    mountpoint -q "$NV" || die "$NV is not mounted"
    [ "$(findmnt -n -o FSTYPE "$NV")" = ext4 ] || die "$NV is not ext4"
    for d in $DIRS; do
        mountpoint -q /var/lib/$d && die "/var/lib/$d is already a mount: this was done before"
        [ -e "$NV/$d" ] && die "$NV/$d already exists: move it away first"
        [ -e /var/lib/$d.old ] && die "/var/lib/$d.old exists from an earlier run: run 'finish' or 'undo' first"
        [ -d /var/lib/$d ] || die "/var/lib/$d is missing"
    done
    need=$(du -sxm /var/lib/docker /var/lib/containerd | awk '{s += $1} END {print s}')
    free=$(df -BM --output=avail "$NV" | tail -1 | tr -dc 0-9)
    [ "$free" -gt $((need + 5000)) ] || die "needs $need MB on $NV, only $free MB free"
    echo "moving $need MB to $NV ($free MB free there)"
    running=$(docker ps --format '{{.Names}}'); echo "running now: $(echo $running)"
    stop_all
    cp -p /etc/fstab "/etc/fstab.bak-$(date +%Y%m%d-%H%M%S)"
    for d in $DIRS; do
        echo "copying /var/lib/$d ..."
        rsync -aHAXS --numeric-ids /var/lib/$d/ "$NV/$d/"
        mv /var/lib/$d /var/lib/$d.old
        install -d -m "$(stat -c %a /var/lib/$d.old)" /var/lib/$d
        echo "$NV/$d /var/lib/$d none bind,nofail,x-systemd.requires-mounts-for=$NV 0 0 $TAG" >> /etc/fstab
        mkdir -p "$(dirname "$(dropin $d)")"
        printf '[Unit]\nRequiresMountsFor=/var/lib/docker /var/lib/containerd\nConditionPathIsMountPoint=/var/lib/%s\n' "$d" > "$(dropin $d)"
    done
    systemctl daemon-reload
    for d in $DIRS; do mount /var/lib/$d; mountpoint -q /var/lib/$d || die "/var/lib/$d did not mount: run 'undo'"; done
    start_all
    for c in $running; do                                           # a --rm container is gone: the service that made it makes it again
        [ "$(docker inspect -f '{{.State.Running}}' "$c" 2>/dev/null)" = false ] && docker start "$c" >/dev/null && echo "started $c again"
    done
    echo; docker info 2>/dev/null | grep -E "Root Dir|Images:"; findmnt -n -o SOURCE,TARGET /var/lib/docker /var/lib/containerd
    echo; docker ps --format '{{.Names}}  {{.Status}}'
    echo; echo "Moved. Check that everything you use works (reboot once to be sure), then free the eMMC with:  sudo $0 finish"
    ;;
finish)
    for d in $DIRS; do mountpoint -q /var/lib/$d || die "/var/lib/$d is not on the NVMe: nothing to finish"; done
    docker info >/dev/null 2>&1 || die "Docker is not answering: fix that, or run 'undo', before deleting the old copies"
    for d in $DIRS; do [ -d /var/lib/$d.old ] && { echo "deleting /var/lib/$d.old ..."; rm -rf --one-file-system /var/lib/$d.old; }; done
    df -h / | tail -1
    ;;
undo)
    stop_all
    for d in $DIRS; do
        mountpoint -q /var/lib/$d && umount /var/lib/$d
        rm -f "$(dropin $d)"
        if [ -d /var/lib/$d.old ]; then rmdir /var/lib/$d 2>/dev/null || true; [ -e /var/lib/$d ] || mv /var/lib/$d.old /var/lib/$d
        elif [ -d "$NV/$d" ]; then echo "copying $NV/$d back ..."; rsync -aHAXS --numeric-ids "$NV/$d/" /var/lib/$d/
        fi
    done
    sed -i "\|$TAG|d" /etc/fstab
    start_all; docker info 2>/dev/null | grep "Root Dir"
    echo "Back on the eMMC. The copies on the NVMe ($NV/docker, $NV/containerd) are still there: delete them when you are sure."
    ;;
*) die "use: sudo $0 [move|finish|undo]" ;;
esac
