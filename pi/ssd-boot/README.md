# deckhub on the NVMe SSD, SD card as the fallback

deckhub (Pi 5) boots and runs everything from the NVMe SSD (Toshiba KBG30ZMV256G, 256 GB): the OS, the services, llama and the
models, the CSI dashboard, all data. The SD card holds a complete copy that is only used when the SSD cannot boot.

| | SSD `nvme0n1` | SD card `mmcblk0` |
|---|---|---|
| p1 | 512 MB FAT32 `NVMEBOOT` -> `/boot/firmware` | 512 MB FAT32 `bootfs` (fallback) |
| p2 | ext4 `nvmeroot` -> `/` (rest of the disk) | ext4 `rootfs` (fallback) |

Each medium's `cmdline.txt` and `/etc/fstab` name its **own** partitions (PARTUUID), so whichever one the bootloader starts runs
entirely from itself - the SSD system never touches the SD card except for the backup, and vice versa.

## Boot order

EEPROM `BOOT_ORDER=0xf416` (read right to left): **6** NVMe, then **1** SD card, then **4** USB, **f** start over.
`PCIE_PROBE=1` makes the bootloader look for the SSD even though the adapter is not a HAT+ that announces itself.

    sudo rpi-eeprom-config                 show it
    findmnt /                              which one is running (/dev/nvme0n1p2 = SSD)

Before the move it was `0xf461` (SD first).

## Keeping the fallback current: sd-backup

`sd-backup.timer` runs `sd-backup.sh` daily at 04:30 (and after boot when a run was missed): rsync of the SSD system onto the SD
card, then the SD copy's `cmdline.txt`/`fstab` are pointed back at the SD partitions. It only runs when `/` is on the SSD.

    sudo systemctl start sd-backup         back up now
    journalctl -u sd-backup                last runs
    cat /mnt/.../etc/sd-backup.stamp       (on the SD card) time of the last backup

The desktop does not mount the SD card (`/etc/udev/rules.d/99-sd-backup-hidden.rules`, UDISKS_IGNORE): it is only touched by
the backup. (A desktop mount also made the first backup fail - the FAT boot partition was mounted as the user.)

The SD card is 29 GB; the SSD 234 GB. When the system outgrows the card the backup stops with a message - list what to leave out
(e.g. `/home/techup-dev0/models/*.gguf`) in `/etc/sd-backup.exclude`.

## Files

- `clone-to-nvme.sh` - the one-time move (run from the SD card system): saves what the SSD held to `~/ssd-archive`, repartitions
  the SSD, copies the system and points it at its own partitions. `--resync` repeats the copy onto an existing clone.
- `sd-backup.sh`, `sd-backup.service`, `sd-backup.timer` - the daily fallback copy (installed to `/usr/local/sbin` and
  `/etc/systemd/system`).

## If the SSD fails

The Pi boots from the SD card by itself (it falls through the boot order), running the system as of the last backup. Check with
`findmnt /`. To rebuild the SSD from there: `sudo ./clone-to-nvme.sh` (it only runs from the SD card).

Old SSD contents (volume "LLM": `bimo/`, `HOME-LLM-v2/`, ~100 MB) are in `~/ssd-archive`.
