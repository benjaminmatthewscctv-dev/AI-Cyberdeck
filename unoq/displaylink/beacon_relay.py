#!/usr/bin/env python3
"""display link beacon relay: the display announces itself by UDP broadcast on port 5832, which does not cross from the
UNO Q access point to the Pi. Re-broadcast those beacons on the USB link so every listener on the Pi still finds it.
The beacon carries the display's own address ("ip"), so the Pi connects to the display directly, not to this board."""
import ipaddress, socket, time
PORT = 5832
DISPLAY_NET = ipaddress.ip_network("10.88.0.0/24")
TO = ("192.168.77.255", PORT)

def main():
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    rx.bind(("", PORT))
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    tx.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    while True:
        data, addr = rx.recvfrom(2048)
        try:
            if ipaddress.ip_address(addr[0]) in DISPLAY_NET: tx.sendto(data, TO)
        except OSError: time.sleep(1)                    # USB link down: drop it, the display beacons again in a second

if __name__ == "__main__": main()
