// AI Cyberdeck - UNO Q microcontroller side. Reads the Modulino Thermo and Modulino Movement on the Qwiic connector and serves
// them to Linux over the Arduino Bridge:  read_sensors() -> "temperature,humidity,ax,ay,az,gx,gy,gz,flags"
// flags: bit0 = thermo present, bit1 = movement present. deckd polls this a few times per second (see deckd/sensors.py).
#include <Arduino_RouterBridge.h>
#include <Arduino_Modulino.h>

#define FW_VERSION "0.3"

ModulinoThermo thermo;
ModulinoMovement movement;
static bool haveThermo = false, haveMove = false;
static float t = 0, rh = 0, ax = 0, ay = 0, az = 0, gx = 0, gy = 0, gz = 0;

String read_sensors() {
  char b[128];
  snprintf(b, sizeof b, "%.2f,%.1f,%.3f,%.3f,%.3f,%.1f,%.1f,%.1f,%d", t, rh, ax, ay, az, gx, gy, gz, (haveThermo ? 1 : 0) | (haveMove ? 2 : 0));
  return String(b);
}
String mcu_version() { return String("mcu_sensors " FW_VERSION); }
bool set_led(bool on) { if (on) { pinMode(LED_BUILTIN, OUTPUT); digitalWrite(LED_BUILTIN, HIGH); } else pinMode(LED_BUILTIN, INPUT); return on; }   // the pin is left floating (LED dark) unless asked

static void registerMethods();

void setup() {
  Bridge.begin();
  Modulino.begin();
  haveThermo = thermo.begin();
  haveMove = movement.begin();
  registerMethods();
}

// The microcontroller is running long before Linux and its router are up: each method is offered every 3 s until the router accepts it,
// and never again after that (binding a name twice makes the router drop it).
static bool regSensors = false, regVersion = false, regLed = false;
static void registerMethods() {
  if (!regSensors) regSensors = Bridge.provide("read_sensors", read_sensors);
  if (!regVersion) regVersion = Bridge.provide("mcu_version", mcu_version);
  if (!regLed) regLed = Bridge.provide("set_led", set_led);
}

void loop() {
  static uint32_t lastThermo = 0, lastProbe = 0, lastReg = 0;
  if (!(regSensors && regVersion && regLed) && millis() - lastReg > 3000) { lastReg = millis(); registerMethods(); }
  if (haveMove && movement.update()) {
    ax = movement.getX(); ay = movement.getY(); az = movement.getZ();
    gx = movement.getRoll(); gy = movement.getPitch(); gz = movement.getYaw();          // gyro rates, deg/s
  }
  if (haveThermo && millis() - lastThermo > 1000) { lastThermo = millis(); t = thermo.getTemperature(); rh = thermo.getHumidity(); }
  if (millis() - lastProbe > 5000) {                                                      // hot-plug: retry missing modules
    lastProbe = millis();
    if (!haveThermo) haveThermo = thermo.begin();
    if (!haveMove) haveMove = movement.begin();
  }
  delay(10);
}
