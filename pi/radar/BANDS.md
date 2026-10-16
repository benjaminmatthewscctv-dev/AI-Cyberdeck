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

**2026-10-15, K band = slot 0 at 1206 MHz.** Source: a Waveshare HMMD 24 GHz presence sensor (K band, FMCW across
24.0 to 24.25 GHz) a few feet from Rad. Method: `sweep 1000 6000 25` (every step now a JSON event), then a long park
run (30 s per 250 MHz step: alerts only with the LO between 1000 and 1250 MHz, nothing from 1500 up), then
`sweep 1100 1300 2` twice (line at 1204 to 1208, repeatable) and 16 s parks: 1200 MHz 63 %, **1206 MHz 78 %**,
1212 MHz 73 %, 1225 MHz 26 %. The line is 20 x the LO (1206 x 20 = 24.12 GHz), so the Road Scout's K path mixes on a
high harmonic of the synthesiser; the Ka and X slots will sit at their own harmonics (Ka 34.7 GHz / 20 = 1735 MHz is
the first place to look with a Ka source; X 10.525 GHz / 20 = 526 MHz, or / 10 = 1052 MHz).
Lessons: at close range (a foot) the sensor was heard at EVERY LO (direct pickup), so calibrate at a few feet; a
sharp one-step line in a sweep is a signal, not a spur, when it moves with the source.
