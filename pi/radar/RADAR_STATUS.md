# Rad status and training plan (2026-10-19)

## Where each sensor stands

| Part | Working | Not working / unknown |
|---|---|---|
| Laser (gun) line | Logic output (0.1 V rest, 3.6 V fired). Fast capture (`+fast3`) times flashes in either polarity. | The amplitude alert fires on bench sources: 175 laser alerts at 15:00 today. |
| Lidar (scanner) alert | Adaptive gate v2, no daylight false alerts. | Off. An amplitude gate cannot tell BIMO's lidar from a police gun. |
| Radar RSSI path | Hears strong signals: 8 radar alerts on 10-18. | Every alert is "untuned". The tunable receive path does not respond to a 24 GHz source anywhere the synth was swept (1-6 GHz, 2 MHz steps, 10-16). |
| HMMD as K-band source | Real 24.00-24.25 GHz FMCW source, 11 dBm EIRP. Heard within about 3 ft as direct pickup. | No documented command turns its transmitter off, so on/off tests need its power switched. |
| GIGA D10 IR array | Pulse generator works (GIGA 0.36). | The detector never counts LED pulses as flashes. At 1 kHz the array desensitises the detector instead. |

### What caused today's laser alerts

- **BIMO's RPLIDAR C1** was scanning at the bench (about 3,500 points/s, read from his status). The 15:47 waveform shows irregular bursts every 5.4-7.7 ms with pulses 150-750 us apart. That is a 5 kHz ranging laser seen in scattered reflections as the head turns.
- **Room lighting** at 15:02: bursts exactly every 8.3 ms, which is 120 Hz mains flicker.

## Public facts found

**Road Scout (FCC ID BBORDCAM, granted 2019-04-23):**
- Receive bands: 10.425-10.575, 24.000-24.250 and 33.4-36.0 GHz. BLE and WiFi are also in the grant.
- The block diagram, theory of operation, RF schematics and "ST55 LNA" schematics are confidential. "ST55" is probably the RF module's name.
- The emissions test report scanned only 11.7-12.2 GHz and shows ambient noise, so no LO frequency is published.
- The manual lists the narrow segments:
  - K: 23.950-24.050, 24.050-24.110, 24.110-24.176, 24.176-24.250 GHz.
  - Ka: 33.4-33.7, 33.7-33.9, 33.9-34.6, 34.6-34.8, 34.8-35.4, 35.4-35.6, 35.6-36.0 GHz.

**Detector receiver architecture (patents US7579976, US5315302):**
- A swept first LO near 11.56 GHz: its fundamental serves X, the 2nd harmonic K and the 3rd harmonic Ka, with an IF near 1 GHz.
- For a MAX2870, about 5.78 GHz ×2 = 11.56 GHz gives the whole plan: ×4 for K, ×6 for Ka.
- The October sweep covered 5.78 GHz and K still did not respond. That points at hardware: the LO doesn't reach the mixer, or a doubler / LNA enable line is not driven (the sketch drives only EN and RF). It is not a tuning problem that another sweep can fix.

**HMMD:**
- Chip S3KM1110, 24.00-24.25 GHz FMCW, 1 transmit and 1 receive antenna, 11 dBm EIRP.
- Debug mode gives 20 Doppler × 16 range gates.
- No RF-off, sleep or frequency command is documented.
- With one receive antenna it cannot tell direction.

**Laser pulse rates (published):**
- Kustom ProLaser III/4: 200 pps. ProLaser II: 238. Original ProLaser: 381.
- Stalker LZ-1 family: 130 pps.
- LTI UltraLyte: 100-125 pps. TruSpeed: about 200 pps. TruSpeed S: 4,000 pps.
- RPLIDAR C1: 905 nm, 1.4 ns pulses, 5 kHz, spinning 8-12 Hz.

So a gun is a steady train of 100-400 pps (or 4 kHz for the TruSpeed S) held for about 0.3 s. A spinning lidar is 5 kHz pulses arriving in bursts. A lamp is bursts locked to 120 Hz.

## Next steps (proposed order)

1. **Laser verdict v4 (firmware, no hardware).**
   - Classify on the published rates: gun = steady 90-450 pps or about 4 kHz held across the capture; spinning lidar = 4-6 kHz pulses in bursts; lamp = bursts locked to 120 Hz (±2 %).
   - Then make laser and lidar alerts require the verdict instead of amplitude. This stops BIMO and room lights from alerting.
2. **HMMD power switch (small hardware).**
   - A logic-level MOSFET or load switch on the HMMD's supply, driven by a free GIGA pin.
   - This gives real K-band on/off control, so every radar test can be an automatic before-and-after comparison.
3. **BIMO lidar as a controlled source (his code, needs your OK).**
   - Add scan pause and resume to his lidar service (the C1's stop and start-scan commands), only while he is parked.
   - Then the trainer can switch the 905 nm source on and off.
4. **Training dashboard: a TRAIN tab in the deck window plus a trainer service on the Pi.**
   - Sources panel: HMMD power, IR array patterns, BIMO lidar pause, and manual tags for lamp, sun, car and outdoors.
   - Session runner: scripted on/off steps, N Rad captures each, every frame labelled with the source state.
   - Live view: Rad RSSI, laser verdicts and alerts while a session runs.
   - Results: a verdict table per source (what each source was called), radar RSSI with the source on versus off, and the false-alert count per condition.
   - Tuning: suggested thresholds (radar sensitivity per slot, laser trigger, verdict limits) with Apply and Revert, written to Rad's saved settings.
   - Data: saved into labels.jsonl and the frame dataset that radar_dataset.py already builds.
5. **Radar band bench work (the board in hand).**
   - Look at the FCC internal photos for the ST55 RF module, find its other control lines, and check whether the MAX2870 output reaches the mixer.
   - Once K responds, sweep around 5.3-6.0 GHz with the HMMD switched by the trainer to find the K slot. X needs an X source, such as a door opener. Ka needs a tester.
6. **Optional: a real fake gun.** A pulsed 905 nm laser diode with a nanosecond driver at 200 pps. The GPIO-driven IR array cannot do this.

## Decisions needed

- Do you have a MOSFET or load-switch module for the HMMD's power, and which GIGA pin?
- May I add a scan pause to BIMO's lidar service, used only while he is parked?
- Should the Road Scout RF board come out for bench probing, or stay as is with radar alerts untuned for now?
- Order: verdict v4 and the dashboard first (software only), or hardware first?
