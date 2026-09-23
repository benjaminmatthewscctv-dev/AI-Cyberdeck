#!/bin/bash
# sd-backup.sh - keeps the SD card a complete, bootable copy of the system running from the NVMe SSD.
#
# deckhub boots and runs from the SSD (BOOT_ORDER 0xf416: SSD, then SD card, then USB). The SD card is only the fallback: when the
# SSD cannot boot, the bootloader starts the SD card instead. This copies the SSD system onto it (sd-backup.timer: daily at 04:30,
# and on the next boot when a run was missed), then points the copy back at the SD card's own partitions, so the fallback is the
# same system as of the last run.
#
#   sudo systemctl start sd-backup      run now          journalctl -u sd-backup     what it did
#   /etc/sd-backup.exclude              extra rsync excludes, one per line (e.g. big model files, should the SD card get too small)
set -euo pipefail

SD=/dev/mmcblk0
MNT=/mnt/sd-backup
EXCLUDES=(--exclude=/dev/* --exclude=/proc/* --exclude=/sys/* --exclude=/run/* --exclude=/tmp/* --exclude=/mnt/*
          --exclude=/media/* --exclude=/lost+found --exclude=/var/swap --exclude=/var/tmp/* --exclude=/boot/firmware)
[ -f /etc/sd-backup.exclude ] && EXCLUDES+=(--exclude-from=/etc/sd-backup.exclude)

log() { echo "$*"; }

root_src=$(findmnt -n -o SOURCE /)
case "$root_src" in /dev/nvme*) ;; *) log "/ is $root_src, not the SSD - nothing to back up (running from the SD card?)"; exit 0;; esac
[ -b ${SD}p2 ] || { log "no SD card"; exit 1; }

cleanup() { umount $MNT/boot/firmware 2>/dev/null || true; umount $MNT 2>/dev/null || true; }
trap cleanup EXIT
mkdir -p $MNT && mount ${SD}p2 $MNT
mkdir -p $MNT/boot/firmware && mount ${SD}p1 $MNT/boot/firmware

used=$(df --output=used -B1 / | tail -1); size=$(df --output=size -B1 $MNT | tail -1)
if [ "$used" -gt $((size * 97 / 100)) ]; then
  log "the SSD system ($((used >> 30)) GB) no longer fits the SD card ($((size >> 30)) GB) - add excludes to /etc/sd-backup.exclude"
  exit 1
fi

sd_id=$(blkid -s PTUUID -o value $SD); nv_id=$(findmnt -n -o PARTUUID / | sed 's/-0[0-9]$//')
log "SSD ($nv_id) -> SD card ($sd_id)"
rsync -aHAXx --numeric-ids --delete "${EXCLUDES[@]}" / $MNT/
rsync -rtx --delete /boot/firmware/ $MNT/boot/firmware/
sed -i "s/PARTUUID=${nv_id}-/PARTUUID=${sd_id}-/g" $MNT/etc/fstab $MNT/boot/firmware/cmdline.txt
grep -q "PARTUUID=${sd_id}-02" $MNT/boot/firmware/cmdline.txt || { log "SD cmdline.txt does not name the SD root - check it"; exit 1; }
date -Is > $MNT/etc/sd-backup.stamp
sync
log "SD card backup done: $(( $(df --output=used -B1 $MNT | tail -1) >> 30 )) GB"
