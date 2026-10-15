#!/usr/bin/env python3
"""Turn the deck's conversations with BIMO into a training set.

  python tools/bimo_dataset.py [--pull] [--out data/bimo]

Reads every exchange the deck recorded (unoq/deckd/bimo.py): the local copy pulled from the UNO Q and the copy BIMO's brain keeps
on his Pi (~/bimo/data/deck_exchanges.jsonl); --pull fetches both over ssh first (hosts in PULL). Exchanges are de-duplicated on
(time, user text) and written as:

  <out>/train.jsonl    one {"messages": [system, user, assistant]} per exchange - the chat format Unsloth / axolotl / llama-factory
                       and OpenAI-style fine-tuning all read; the system line is the deck's BIMO persona from config.yaml
  <out>/Modelfile      an Ollama Modelfile for the same persona on top of the base model (FROM qwen3.5:9b), with the newest
                       exchanges as MESSAGE examples - the no-training way to bake his style in today:  ollama create bimo-deck -f Modelfile

Fine-tuning itself (a LoRA on qwen3.5:9b) needs a CUDA machine or a cloud run; this PC's AMD card under Windows is not a
practical trainer. Collect a few hundred exchanges first - under a hundred, the Modelfile examples do more than a LoRA would.
"""
import argparse, json, os, subprocess, sys, yaml

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
PULL = [("deck",  ["ssh", "-i", os.path.expanduser("~/.ssh/id_ed25519_bimo"), "-o", "BatchMode=yes", "techup-dev0@100.100.233.56",
                   "adb shell cat /home/arduino/deck-data/bimo_exchanges.jsonl"]),                 # the UNO Q, through the Pi's USB link
        ("bimo",  ["ssh", "-o", "BatchMode=yes", "bimo-ts", "cat ~/bimo/data/deck_exchanges.jsonl"])]  # BIMO's own copy


def load(path):
    rows = []
    try:
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line:
                try: rows.append(json.loads(line))
                except ValueError: pass
    except OSError: pass
    return rows


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--pull", action="store_true"); ap.add_argument("--out", default=os.path.join(ROOT, "data", "bimo"))
    ap.add_argument("--base", default=os.environ.get("BIMO_BASE", "qwen3.5:9b")); ap.add_argument("--examples", type=int, default=12)
    a = ap.parse_args(); os.makedirs(a.out, exist_ok=True)
    if a.pull:
        for name, cmd in PULL:
            try:
                out = subprocess.run(cmd, capture_output=True, text=True, timeout=60).stdout
                open(os.path.join(a.out, "raw_%s.jsonl" % name), "w", encoding="utf-8").write(out); print("pulled", name, len(out.splitlines()), "lines")
            except Exception as e: print("pull", name, "failed:", e)
    rows = {}
    mind_db = os.environ.get("BIMO_MIND_DB", r"E:\HOME-LLM\mind\mind.db")              # the mind's episodes: every surface, newest source
    if os.path.exists(mind_db):
        import sqlite3
        for t, surface, speaker, user, assistant in sqlite3.connect(mind_db).execute("SELECT t, surface, speaker, user, assistant FROM episodes"):
            rows[(round(float(t or 0)), user)] = {"t": t, "where": surface, "speaker": speaker, "user": user, "assistant": assistant}
        print("mind episodes:", len(rows))
    for f in sorted(os.listdir(a.out)):
        if f.startswith("raw_") and f.endswith(".jsonl"):
            for r in load(os.path.join(a.out, f)):
                if r.get("user") and r.get("assistant"): rows[(round(float(r.get("t", 0))), r["user"])] = r
    rows = [rows[k] for k in sorted(rows)]
    cfg = yaml.safe_load(open(os.path.join(ROOT, "unoq", "deckd", "config.yaml"), encoding="utf-8"))
    system = str(cfg["ai"]["profiles"]["bimo"]["system"]).strip()
    mind_cfg = os.environ.get("BIMO_MIND_CFG", r"E:\HOME-LLM\mind\config.json")       # the mind's shared persona for the baked model
    if os.path.exists(mind_cfg):
        mc = json.load(open(mind_cfg, encoding="utf-8-sig")); system = ("You are the household's companion AI. " + str(mc.get("persona_core", ""))).strip()
    with open(os.path.join(a.out, "train.jsonl"), "w", encoding="utf-8") as f:
        for r in rows: f.write(json.dumps({"messages": [{"role": "system", "content": system}, {"role": "user", "content": r["user"]}, {"role": "assistant", "content": r["assistant"]}]}, ensure_ascii=False) + "\n")
    q = lambda s: str(s).replace('"', "'").replace("\n", " ")
    lines = ["FROM " + a.base, 'SYSTEM """' + system + '"""', "PARAMETER temperature 0.6", "PARAMETER num_ctx 8192"]
    for r in rows[-a.examples:]: lines += ['MESSAGE user "%s"' % q(r["user"]), 'MESSAGE assistant "%s"' % q(r["assistant"])]
    open(os.path.join(a.out, "Modelfile"), "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print("%d exchanges -> %s/train.jsonl and Modelfile (%d examples)" % (len(rows), a.out, min(len(rows), a.examples)))
    if len(rows) < 100: print("note: under 100 exchanges, 'ollama create bimo-deck -f %s/Modelfile' is the better use of them than a fine-tune" % a.out)


if __name__ == "__main__": main()
