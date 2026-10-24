#!/bin/sh
# displaylink-gadget add|up|del - a USB network (NCM) function on the UNO Q's adb gadget, so the Pi sees the board as a network card too.
# Called by the adbd.service drop-in: add before the gadget is bound, up after, del before the stock reset. Never fails the unit.
G=/sys/kernel/config/usb_gadget/g1
F=$G/functions/ncm.usb0
ADDR=192.168.77.2/24
case "$1" in
  add)
    [ -d "$G/configs/c.1" ] || exit 0
    mkdir -p "$F" || exit 0
    echo 02:de:c0:77:00:01 > "$F/host_addr" 2>/dev/null   # the MAC the Pi sees (its DHCP lease is pinned to it)
    echo 02:de:c0:77:00:02 > "$F/dev_addr" 2>/dev/null
    [ -e "$G/configs/c.1/ncm.usb0" ] || ln -s "$F" "$G/configs/c.1/"
    ;;
  up)
    i=0; IF=""
    while [ $i -lt 20 ]; do
      IF=$(cat "$F/ifname" 2>/dev/null)
      case "$IF" in usb[0-9]*) [ -e "/sys/class/net/$IF" ] && break ;; esac
      sleep 0.5; i=$((i + 1))
    done
    [ -e "/sys/class/net/$IF" ] || { echo "displaylink: no NCM interface" >&2; exit 0; }
    ip addr replace "$ADDR" dev "$IF"
    ip link set "$IF" up
    ;;
  del)
    rm -f "$G/configs/c.1/ncm.usb0" 2>/dev/null
    rmdir "$F" 2>/dev/null
    ;;
esac
exit 0
