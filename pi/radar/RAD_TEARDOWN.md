# Rad receiver teardown guide

**Goal:** find why the tunable receive path never hears a 24 GHz source. The likely causes:
- The MAX2870's output never reaches the mixer.
- A Road Scout control line (multiplier / LNA enable, band select) is left undriven. The Nano drives only EN, RF, SPI and LE.

Second goal: if the stock Cobra controller still works, record the exact synthesiser settings it uses per band. That would give the full frequency plan instead of guesses.

Cobra withheld the schematics, block diagram and "ST55 RF / ST55 LNA" schematics from the FCC filing (FCC ID BBORDCAM). The internal photos are public: <https://fccid.io/BBORDCAM/Internal-Photos/Internal-Photos-4249333> (21 pages).

## Before you start

- **ESD:** ground yourself before touching the RF board. The LNA transistors near the horn die from static.
- **Don't touch the horn and waveguide.** Leave the screws on the horn / waveguide block and any metal shield cans alone. Their spacing is tuned.
- **Power off:** unplug Rad from the Pi's USB and disconnect the module's external 5 V before unplugging anything.
- **Label first:** photograph and label every wire to the Nano before unplugging it.

## Step 1: photos (send these, and I will identify the parts)

1. **Whole assembly, both sides,** in good light, square-on.
2. **Close-ups of every IC with a readable marking,** especially:
   - The **MAX2870** (5 × 5 mm QFN-32, marked MAX2870).
   - Anything between it and the horn: a frequency multiplier or doubler (often a small QFN or a diode pair), the mixer, and the LNA transistors (tiny 4-lead parts at the horn mouth).
   - The IF amplifier / log detector chip, which makes the RSSI voltage. The marking decides how RSSI scales.
   - The laser photodiode and its comparator. That comparator explains why the laser line is on/off only.
3. **The connector between the RF module and the rest:** every pin, with the silkscreen if there is any.
4. **The original Cobra main board,** if you still have it: its MCU marking and the connector that went to the RF module.

## Step 2: map the module's connector (meter, power off)

For each connector pin, record:

| pin | silkscreen | goes to (chip + pin, by continuity) | wired to the Nano? |
|---|---|---|---|

Use continuity mode, one lead on the connector pin and the other on the chip pins. The lines that matter:
- **MAX2870 pins.** RFOUTA± / RFOUTB± go where? CE, RFOUT_EN, MUX, LD.
- **Enables.** Any pin going to a regulator enable, a transistor base / gate, or a multiplier / LNA bias network. These are the candidates for the missing control line.
- **Band select.** Any pin going to an RF switch IC near the horn or mixer.

Any pin that is NOT wired to the Nano is a suspect. Look at what it drives.

## Step 3: powered checks (module on its 5 V, Nano running)

Measure each with the meter against GND:
- **Regulator outputs** on the RF board. Every rail should be present. A dead rail means its enable pin is undriven.
- **The unwired connector pins.** Note which float (meter reads drifting values) and which are pulled.
- **MAX2870 lock.** LD (Nano D3) should read high when Rad says "locked". VTUNE (A2) is the PLL's tuning node and should sit mid-range (roughly 0.5-2.5 V) when locked.

Don't probe RF pins (RFOUT, horn, mixer) with a meter while powered. It detunes them and can damage them.

## Step 4 (best case): sniff the stock settings

If the original Cobra controller still works and can be reconnected to the RF module:
- Clip a cheap USB logic analyzer (any 24 MHz "Saleae-style" one, about $10) on CLK, DATA, LE and the enable lines.
- Run the detector on stock firmware through power-up and each band.
- sigrok on the Pi decodes the SPI writes into MAX2870 register values, and those convert exactly into the LO frequencies per band.
- The enable lines show what the stock firmware switches on that the Nano never does.

That capture is the real "full suite". No public source has it.

## What the public research expects (to check against)

- First LO near 11.56 GHz.
  - X = the fundamental.
  - K = the 2nd harmonic.
  - Ka = the 3rd harmonic.
  - IF near 1 GHz.
- From a MAX2870 that means about 5.78 GHz into a ×2 multiplier, so look for a doubler between the MAX2870 and the mixer.
- K segments: 23.950-24.050, 24.050-24.110, 24.110-24.176, 24.176-24.250 GHz.
- Ka: 33.4-36.0 GHz in seven segments (see BANDS.md).
