#!/bin/bash
# clone-to-nvme.sh - copies the running SD-card system onto the NVMe SSD so deckhub can boot and run from it.
#
#   sudo ./clone-to-nvme.sh            full clone: repartition the SSD, copy everything, point it at itself
#   sudo ./clone-to-nvme.sh --resync   second pass onto an existing clone (catch what changed while the first ran)
#
# The SSD gets the same layout as the SD card: a 512 MB FAT32 boot partition and an ext4 root filling the rest. Its own
# cmdline.txt and fstab name its own partitions (PARTUUID), so each medium boots itself: with BOOT_ORDER 0xf416 the Pi tries the
# SSD first and falls back to the SD card, which stays a complete, bootable system (kept current by sd-backup, see README).
#
# Whatever the SSD held before is copied to ~/ssd-archive on the new root first (it was a 234 GB ext4 volume "LLM" with ~100 MB
# of old bimo / HOME-LLM-v2 files, 2026-09-23).
set -euo pipefail

DEV=/dev/nvme0n1
BOOT=${DEV}p1 ROOT=${DEV}p2
MNT=/mnt/nvme-clone
USER_HOME=/home/techup-dev0
EXCLUDES=(--exclude=/dev/* --exclude=/proc/* --exclude=/sys/* --exclude=/run/* --exclude=/tmp/* --exclude=/mnt/*
          --exclude=/media/* --exclude=/lost+found --exclude=/var/swap --exclude=/var/tmp/* --exclude=/boot/firmware)

[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
[ "$(findmnt -n -o SOURCE /)" = /dev/mmcblk0p2 ] || { echo "/ is not the SD card - this clones FROM the SD card"; exit 1; }

log() { echo "[$(date +%T)] $*"; }

copy_system() {
  mkdir -p $MNT && mountpoint -q $MNT || mount $ROOT $MNT
  mkdir -p $MNT/boot/firmware && (mountpoint -q $MNT/boot/firmware || mount $BOOT $MNT/boot/firmware)
  log "copying / (this takes a while)"
  rsync -aHAXx --numeric-ids --delete --info=progress2 "${EXCLUDES[@]}" / $MNT/
  log "copying /boot/firmware"
  rsync -rtx --delete --info=progress2 /boot/firmware/ $MNT/boot/firmware/

  # point the copy at its own partitions
  local sd_id nv_id
  sd_id=$(blkid -s PTUUID -o value /dev/mmcblk0); nv_id=$(blkid -s PTUUID -o value $DEV)
  sed -i "s/PARTUUID=${sd_id}-/PARTUUID=${nv_id}-/g" $MNT/etc/fstab $MNT/boot/firmware/cmdline.txt
  log "SSD fstab / cmdline now use PARTUUID=${nv_id}-0x:"
  grep PARTUUID $MNT/etc/fstab; cat $MNT/boot/firmware/cmdline.txt
  mkdir -p $MNT/dev $MNT/proc $MNT/sys $MNT/run $MNT/tmp $MNT/mnt $MNT/media && chmod 1777 $MNT/tmp
  sync
  umount $MNT/boot/firmware $MNT
}

if [ "${1:-}" = --resync ]; then
  copy_system; log "resync done"; exit 0
fi

# 1. keep what the SSD held (copied into ~/ssd-archive, which then goes onto the new root with everything else)
if [ -b ${DEV}p1 ] && [ "$(blkid -s LABEL -o value ${DEV}p1 || true)" = LLM ]; then
  log "saving the old SSD contents to $USER_HOME/ssd-archive"
  mkdir -p /mnt/nvme-old && mount -o ro ${DEV}p1 /mnt/nvme-old
  mkdir -p $USER_HOME/ssd-archive && rsync -aHAX --exclude=/lost+found /mnt/nvme-old/ $USER_HOME/ssd-archive/
  chown techup-dev0:techup-dev0 $USER_HOME/ssd-archive
  umount /mnt/nvme-old
fi

# 2. partition like the SD card: 512 MB FAT32 boot, ext4 root for the rest
log "partitioning $DEV"
wipefs -a -q $DEV
sfdisk -q $DEV <<EOF
label: dos
start=16384, size=1048576, type=c
start=1064960, type=83
EOF
partprobe $DEV; udevadm settle
mkfs.vfat -F 32 -n NVMEBOOT $BOOT >/dev/null
mkfs.ext4 -F -q -L nvmeroot $ROOT

# 3. copy
copy_system
log "clone done - run sd-backup/nvme-boot steps from the README next"
