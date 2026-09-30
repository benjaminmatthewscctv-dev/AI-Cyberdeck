# Corpus harness — measure before you ship

The false-positive rate decides whether this is sellable. This harness produces that number
against real phishing feeds and real legitimate sites, and tells you which signals cause the damage.

## Feeds
| feed | what | notes |
|---|---|---|
| PhishTank | verified phishing URLs | free; set `PHISHTANK_KEY` for higher rate limits |
| OpenPhish | community phishing feed | refreshed ~12 h |
| URLhaus | malware distribution URLs | abuse.ch |
| Tranco | top-1M legitimate sites | negatives; default top 10k |
| `data/legit_extra.txt` | sites your users actually visit | **add your bank / credit union / utilities** |
| `data/phish_extra.txt` | hand-written regression shapes | keep, grows with each incident |

Phishing pages die in hours. `pull` right before `score --mode full` if you want page content.

## Commands
```
python -m corpus pull
python -m corpus score --mode offline --run r1            # all cached feeds, ~seconds
python -m corpus score --mode enriched --pos 500 --neg 5000 --run r2   # + RDAP age + CT cert age
python -m corpus score --mode full --pos 200 --neg 2000 --run r3       # the real Detector, page fetch
python -m corpus report --run r2 --threshold 70 --upload https://your-box --password ...
python -m corpus diff --old r1 --new r2
python -m corpus shadow --server https://your-box --password ...
```
Run from the `guardian-platform` directory. Reports land in `corpus/runs/<run>.report.md` and `.json`;
`--upload` puts recall / FPR on the Security Center page.

## Reading the report
* **Threshold sweep** — pick the block threshold where FPR is acceptable *first*, then read recall.
* **Signals table** — sorted by *false blocks they tipped*. A signal at the top with low lift is the one to
  cut or down-weight. Edit the points in `guardian/guardian_addons/signals.py` and re-run `score` (points are baked
  into the run file, so `report` alone will not pick up the change).
* **Ablation** — remove one signal at a time. Large FPR drop with tiny recall drop → cut it.
* **By source** — URLhaus is malware, not phishing; expect the URL-only layer to do worse there. That is what the
  feed layer in the pipeline is for.
* **Worst false positives** — read every one. If a real bank is on it, that is a release blocker.

## Staged testing flow
1. **Offline on the corpora.** Iterate on signal weights until Tranco top-10k FPR is under 0.5% and the
   `legit_extra` list has zero hits.
2. **Enriched on a sample.** Confirms RDAP and CT lookups help more than they hurt (new legit sites exist too).
3. **Full on a small sample.** The real pipeline with page fetch. This is the number you quote.
4. **Shadow on your own devices for a week.** Set the box's block threshold high (`BLOCK_THRESHOLD=101`) so
   nothing is enforced, then `python -m corpus shadow` daily and read what *would* have been blocked.
5. **Enforce on your own devices.** Track every override you make in the household dashboard; each one is a
   line for `legit_extra.txt`.
6. **Second household.** Only now.

A wrongly blocked bank site loses that customer permanently. Nothing in steps 5–6 happens while step 1's
worst-false-positives list contains a bank.
