# Rad laser pulse-timing tests (fast capture, firmware `+fast2`)

Goal: prove the pulse-timing verdicts separate a real laser source (RPLIDAR C1 tonight) from everything
that fooled the amplitude gate: sun, shade, tunnels, lamps, LED lights. Lidar ALERTS stay OFF during all of
this; the captures only log.

## What a capture tells you

Each capture samples the laser line at about 30-38 kHz for up to 400 ms and reports:

| field | meaning |
|---|---|
| `pulses` | flashes seen (a dip below the baseline; flashes < 60 us apart count as one) |
| `prf_hz` | flash rate from the median spacing |
| `iv_cv` | spacing steadiness: 0 = metronome, > 0.3 = ragged |
| `bursts`, `burst_hz` | groups of flashes split by long gaps, and how often groups repeat |
| `width_med_us`, `duty` | flash width, and width / spacing (lasers are short, lamps are long) |

| verdict | expected source |
|---|---|
| no pulse train | dark, steady sun, shade, tunnel, nothing |
| mains lamp flicker | house lights, streetlights (duty > 15 %, 90-130 Hz) |
| LED/PWM flicker | LED tail lights, dimmed screens, PWM dome lights |
| bursts (scanner-like) | a spinning lidar whose beam crosses the lens with several pulses per pass |
| one pass per turn | a spinning lidar seen as one flash per rotation (4-40 Hz, steady) |
| steady pulse train (gun-like) | a police lidar gun (a few hundred Hz, very steady, short pulses) |
| irregular pulses | anything else: write down what it was |

Limit to keep in mind: about 26-33 us per sample. Single nanosecond laser pulses only show if the detector
front end stretches them. Test 4 answers whether it does.

## How to run commands

- **Deck window, RAD tab:** type into the console box and press SEND. FAST CAP and FAST AUTO buttons, and a
  "fast capture" tile with the latest verdict, appear after the next cyberdeck app restart. That restart
  drops an active nav route, so do it parked: `cd ~/deck-stage && bash flash.sh cyberdeck`.
- **From the PC (PowerShell) over Tailscale:**

```powershell
ssh -i $HOME\.ssh\id_ed25519_bimo techup-dev0@100.100.233.56
```

```bash
curl -s -XPOST http://127.0.0.1:8097/rad/cmd -H 'Content-Type: application/json' -d '{"cmd":"laser fast 400"}'
python3 ~/laser_fast_report.py            # today's captures as a table
python3 ~/laser_fast_report.py --pulses   # plus pulse times
```

Raw waveforms (`laser fast 400 raw`) are rebuilt into `~/radar_data/laser_fast/*.csv` (t_us, counts, volts)
each time the report runs.

## Setup (5 min)

1. Rad on the Pi's USB, deck powered. In the RAD tab check the diag fw ends in `+fast2`.
2. `laser on` (gun detection on), lidar alerts stay off (`lidar` shows the state).
3. `laser fast auto on`. Auto captures 400 ms whenever the laser line moves more than the trigger (0.08 V),
   at most once every 4 s.
4. Note the time you start each test so you can match rows in the report.

## Tests

### A. Negative controls (should never say gun or scanner)

1. **Lens covered** (tape or a thumb). Run `laser fast 400` twice. Expect: no pulse train.
2. **Room / garage lights.** Lens pointed at a ceiling light. Expect: mains lamp flicker, about 120 Hz.
3. **Phone flashlight** at 30 cm, then a phone screen at low brightness. Expect: no pulse train or LED/PWM flicker.
4. **TV remote** aimed at the lens, holding a button, 0.5 m. It is near-IR like a laser. Expect: irregular or
   LED/PWM. This is the best stand-in for a "fake" IR pulse train. Take one `laser fast 400 raw`.
5. **Car interior:** dome light, dash at night dimmed. Expect: no pulse train or LED/PWM flicker.

### B. RPLIDAR C1 (the real laser)

The C1 is Class 1 (eye safe), 905 nm, spinning about 10 turns per second. Start a scan from its host
(RoboStudio on a laptop, or the SDK `ultra_simple` on the Pi) so the motor spins and the laser fires.
Put the C1 level with the Rad lens.

6. **Distance ladder, straight on:** 0.5 m, 1 m, 2 m, 4 m, 8 m. At each, two `laser fast 400`. At 1 m and
   4 m also one `laser fast 400 raw`. Expect: bursts or one pass per turn, burst_hz or prf_hz near 10.
   Record where it stops seeing it.
7. **Through the windshield:** repeat 1 m and 4 m with the glass between. Expect the same verdict, smaller
   pulses.
8. **Off axis:** at 2 m, turn the Rad 30 degrees, then 60 degrees away. Record the verdict and pulses.
9. **Height mismatch:** at 2 m raise the C1 about 15 cm above the lens line. The beam is a thin plane, so
   expect nothing. This confirms the flashes really come from the beam.
10. **Auto trigger:** with `laser fast auto on`, walk the spinning C1 in from 10 m. Note the distance of the
    first auto capture. If none fires by 1 m, set `laser fast trig 0.04` and repeat.
11. **Motor stopped** (stop the scan): expect no pulse train. This checks that nothing else on the C1 triggers.

### C. Driving (the reason for all this)

12. **Sun and shade:** daylight drive with shade, overpasses, and a tunnel or parking garage if there is one
    nearby. Auto stays on. Expect: few auto captures, all "no pulse train". Any other verdict is a finding.
13. **Night traffic:** 20 minutes with LED tail lights ahead, oncoming headlights, and streetlights.
    Expect: LED/PWM flicker and mains lamp flicker only, never gun-like.
14. **Cars with lidar** (if one passes, e.g. robotaxis or a Volvo EX90 roof unit): note the time. Expect:
    bursts or one pass per turn.

### D. If a lidar gun is ever available

15. Any reading at 50-300 m: expect steady pulse train (gun-like), PRF a few hundred Hz, iv_cv under 0.15.

## What to send back

- `python3 ~/laser_fast_report.py --all > ~/fast_tonight.txt` after the session.
- The raw CSVs in `~/radar_data/laser_fast/`.
- A note of test number and time for each step.

Those decide the next step: if the C1 reliably reads as bursts / one pass per turn and the negative controls
never do, the lidar alert can be switched back on, gated by the pulse-timing verdict instead of amplitude.
