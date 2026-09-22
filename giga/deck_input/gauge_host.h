// USB host driver for the DiaGauge display (CDC-ACM, 0483:5740) on the GIGA's USB-A port, directly or through a hub.
// Only this device is claimed; anything else on the hub (the UNO Q drawing power, for instance) is ignored.
#pragma once
#include <Arduino_USBHostMbed5.h>

class GaugeHost : public IUSBEnumerator {
public:
  bool connect() {
    host = USBHost::getHostInst();
    if (dev) {
      for (uint8_t i = 0; i < MAX_DEVICE_CONNECTED; i++) if (host->getDevice(i) == dev) return true;
      dev = NULL; bulk_in = bulk_out = NULL;                       // unplugged
    }
    if (millis() < retryAt) return false;                         // a device that fails to enumerate costs seconds per try: back off
    seen[0] = 0;
    for (uint8_t i = 0; i < MAX_DEVICE_CONNECTED; i++) {
      USBDeviceConnected *d = host->getDevice(i);
      if (!d) continue;
      match = false; found = false; lastVid = lastPid = 0;
      int er = host->enumerate(d, this);
      { char t[24]; if (er) snprintf(t, sizeof t, " %04x:%04x!e%d", lastVid, lastPid, er); else snprintf(t, sizeof t, " %04x:%04x%s", lastVid, lastPid, (match && !found) ? "?nocdc" : ""); strncat(seen, t, sizeof seen - strlen(seen) - 1); }
      if (er) { retryAt = millis() + 20000; continue; }
      if (!match || !found) continue;
      bulk_in = d->getEndpoint(intf, BULK_ENDPOINT, IN); bulk_out = d->getEndpoint(intf, BULK_ENDPOINT, OUT);
      if (!bulk_in || !bulk_out) { bulk_in = bulk_out = NULL; continue; }
      dev = d; head = tail = 0;
      d->setName("DiaGauge", intf);
      host->controlWrite(dev, 0x21, 0x22, 0x0003, 0, NULL, 0);     // SET_CONTROL_LINE_STATE: DTR + RTS, the gauge treats this as "port open"
      size_in = bulk_in->getSize(); if (size_in > sizeof rxbuf) size_in = sizeof rxbuf;
      bulk_in->attach(this, &GaugeHost::rxHandler); pending = false;
      return true;
    }
    return false;
  }
  bool connected() { return dev != NULL; }
  bool write(const uint8_t *data, uint32_t len) {                  // blocking; large buffers go out as back-to-back packets
    if (!dev) return false;
    while (len) {
      uint32_t n = len > 4096 ? 4096 : len;
      // keep dev: connect() drops it once the gauge is really gone. Clearing it here made connect() enumerate the still-present
      // device again, and every enumeration allocates endpoints the host stack never frees.
      if (host->bulkWrite(dev, bulk_out, (uint8_t *)data, n) != USB_TYPE_OK) return false;
      data += n; len -= n;
    }
    return true;
  }
  char seen[96] = "";                                              // diagnostics: every device the host enumerated, "!" = failed
  // A pending IN transfer makes the STM32 host controller interrupt on every NAK (thousands per second while the device has nothing to
  // say), which starves the UI and the UARTs. So the read is armed only when a reply is actually expected.
  void armRead() { if (dev && bulk_in && !pending) { pending = true; host->bulkRead(dev, bulk_in, rxbuf, size_in, false); } }
  int read() { if (head == tail) return -1; uint8_t c = ring[tail]; tail = (tail + 1) % sizeof ring; return c; }
  void flushInput() { tail = head; }

protected:
  virtual void setVidPid(uint16_t vid, uint16_t pid) { lastVid = vid; lastPid = pid; match = vid == 0x0483 && pid == 0x5740; }
  virtual bool parseInterface(uint8_t intf_nb, uint8_t cls, uint8_t sub, uint8_t proto) {
    if (match && !found && cls == 0x0A) { intf = intf_nb; found = true; return true; }     // CDC data interface
    return false;
  }
  virtual bool useEndpoint(uint8_t intf_nb, ENDPOINT_TYPE type, ENDPOINT_DIRECTION dir) { return found && intf_nb == intf && type == BULK_ENDPOINT; }

private:
  void rxHandler() {
    if (!bulk_in || !dev) return;
    int len = bulk_in->getLengthTransferred();
    if (bulk_in->getState() == USB_TYPE_IDLE) {
      for (int i = 0; i < len; i++) { uint32_t nh = (head + 1) % sizeof ring; if (nh != tail) { ring[head] = rxbuf[i]; head = nh; } }
      pending = false;
    }
  }
  USBHost *host = NULL; USBDeviceConnected *dev = NULL; USBEndpoint *bulk_in = NULL, *bulk_out = NULL;
  uint16_t lastVid = 0, lastPid = 0; uint32_t retryAt = 0;
  volatile bool pending = false;
  bool match = false, found = false; uint8_t intf = 0; uint32_t size_in = 64;
  uint8_t rxbuf[64]; uint8_t ring[256]; volatile uint32_t head = 0, tail = 0;
};
