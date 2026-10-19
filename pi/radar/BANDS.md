# Police radar and lidar: the public band facts Rad is tuned against

The frequencies are regulated and published (FCC Part 90.103 for the US; the NHTSA / IACP Conforming Product List tests
radar guns on these bands), so they are a safe public reference for naming what Rad hears. There is no public dataset of
detector alerts with frequencies - every detector maker keeps its own - so the labelled set the deck builds (`labels.jsonl`,
`radar_dataset.py`) is the training data, and these bands are the vocabulary.

| Band | Centre | Range in use | Where it is seen | Notes |
|---|---|---|---|---|
| X | 10.525 GHz | 10.500 - 10.550 GHz | old police radar (rare in the US now), door openers, some traffic sensors | most X alerts in town are false |
| Ku | 13.450 GHz | 13.400 - 13.500 GHz | Europe only | not used by US police |
| K | 24.150 GHz | 24.050 - 24.250 GHz | the common police band in the US; also blind-spot monitors on cars, automatic doors, speed signs | the main source of false alerts: K-band radar on nearby vehicles |
| Ka | 34.700 GHz | 33.400 - 36.000 GHz | current US police radar; the common guns sit at 33.8, 34.7 and 35.5 GHz | few false sources: a Ka alert is almost always real |
| Laser (lidar) | 904 nm | 800 - 1000 nm | police lidar guns; some driver-assist lidar | a laser alert is already a measurement in progress |

## What the deck's logs can and cannot say

Rad's front end is the Cobra Road Scout's receiver driven by a MAX2870 synthesiser. A frame says which **slot** the
synthesiser was parked on (`synth` in MHz) and the receive strength (`rssi_v`, `rssi_max_v`). Until a slot is tied to a band
(the sketch's `sf <slot> <MHz> <name>`), every alert is **untuned**: the deck knows *that* a strong signal arrived, its
strength over the quiet floor, how long it lasted, its pulse count and where the deck was - but not its frequency, and a single
antenna gives no direction. `radar_analyze.py` extracts exactly that from the logs, and nothing more is claimed.

## Tying slots to bands (the "untuned" fix)

1. Put Rad near a known source: a K-band source is the easiest (an automatic door, a car with blind-spot radar, a K-band
   radar gun); Ka needs a Ka gun or a detector tester.
2. On Rad's console: `sweep <from MHz> <to MHz> <step>` while the source is on, and watch `rssi_max_v` per synth setting
   (`radar-cap start sweep_k` records every frame). The setting with the peak is that band's slot: `sf <slot> <MHz> K`, then
   `save`.
3. Repeat per band. The synthesiser frequency that maps to a band depends on the Road Scout's mixer plan, which is not
   published - so the sweep is the only honest way; the standard centres above are the targets, not the synth values.

Once slots are named, Rad reports the band in every frame, the bridge shows its centre frequency, the RADAR page lights
the band and the labels carry a real band instead of "untuned".

## Calibration log

**2026-10-15/16, K band: NOT yet calibrated (a first attempt was withdrawn).** Source: a Waveshare HMMD 24 GHz presence
sensor (K band, FMCW 24.0 to 24.25 GHz). What was learned, in order:
- At a foot or two the sensor is heard with the LO parked ANYWHERE (3000 to 5800 MHz all about 33 %): direct pickup
  into the detector, no tuning involved. Calibrate at a few feet, never closer.
- A long park run (30 s per 250 MHz step, sensor on, a few feet away): alerts only with the LO at 1000 to 1250 MHz,
  nothing from 1500 up. A 2 MHz sweep found a sharp line at 1206 MHz (LO x 20 = 24.12 GHz) and slot 0 was tied to it.
- Then the control: with the sensor UNPLUGGED the same line is still there, 1206 to 1208 MHz at 1.8 to 2.0 V, in two
  sweeps and in a 14 s park. The line is the receiver's own (a synthesiser harmonic landing in its K path), not the
  source. Slot 0 was deleted and the save repeated; alerts are "untuned" again.
- Open question: whether the Road Scout's K path uses the synthesiser at all (a fixed K channel would explain an alert
  that ignores the LO). Next test: the sensor at 5 to 6 feet, Rad and everything around it motionless, the long park run
  with and without the sensor, compared step by step. If no LO stands out, label K in software: an alert that holds
  while the slots cycle is K-path, a slot-only alert is that slot's band.
- Method notes: `sweep a b step` events are in ~/radar_log/events_YYYYMMDD.log; a sharp one-step line in a sweep must
  be checked against a sensor-off sweep before it means anything.
- **2026-10-16 result, 2 MHz scans at 6 ft, sensor on then off, subtracted step by step** (2054 steps compared, files in
  `~/radar_data/sweeps/fine2_sensor_on_6ft.jsonl` and `fine2_sensor_off.jsonl`): difference median 0.000 V, 5th to 95th
  percentile -0.13 to +0.17 V, no cluster of consecutive steps with the sensor on, the only large differences on WiFi
  channels (random bursts) and single-step jitter at the receiver's own 1148 / 1198 to 1212 MHz lines. With the long park
  runs (sensor on at 6 ft: no alert at any of 21 steps) and the 1 ft result (alert at EVERY LO): **the tuned path does not
  respond to a 24 GHz source anywhere in 1000 to 6000 MHz; the sensor is only heard within about 3 ft, by direct pickup.**
  Working conclusion: the synthesiser's LO is not reaching the mixer, or a band-select / LO-enable line of the Road Scout is
  not driven by the sketch (it drives EN and RF only). That is bench work with the board in hand (LO drive at the mixer,
  the other control lines), not something another sweep can settle. Until then alerts stay "untuned": no software band
  label is invented - an LO-independent alert could be any band.

## Road Scout public facts (2026-10-19 research)

- FCC ID **BBORDCAM** (granted 2019-04-23): receive 10.425-10.575, 24.000-24.250, 33.4-36.0 GHz. Schematics, block
  diagram and the "ST55 RF / ST55 LNA" schematics are confidential; the 15.109 report scans only 11.7-12.2 GHz (ambient), so no
  LO is published. https://fccid.io/BBORDCAM
- Manual narrow segments: K 23.950-24.050 / 24.050-24.110 / 24.110-24.176 / 24.176-24.250 GHz; Ka 33.4-33.7 / 33.7-33.9 /
  33.9-34.6 / 34.6-34.8 / 34.8-35.4 / 35.4-35.6 / 35.6-36.0 GHz.
- Typical detector plan (patents US7579976, US5315302): first LO ~11.56 GHz swept; fundamental for X, 2nd harmonic for K,
  3rd for Ka, IF ~1 GHz. From a MAX2870 that is ~5.78 GHz x2 (x4 = K, x6 = Ka). The 10-16 sweep covered 5.78 GHz with no K
  response -> hardware (LO path / enable lines), not tuning.
- Police lidar pulse rates: 100-381 pps for most guns (Kustom 200/238/381, Stalker 130, UltraLyte 100-125, TruSpeed ~200),
  TruSpeed S 4,000 pps. RPLIDAR C1 (BIMO): 905 nm, 1.4 ns, 5 kHz, 8-12 Hz spin. Full status: RADAR_STATUS.md.
