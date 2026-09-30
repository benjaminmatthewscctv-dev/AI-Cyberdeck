"""Generate the analysis keypair. Run ONCE, on the analysis machine, never on the VPS.

    python -m analysis.keygen --out ~/guardian-analysis/

Writes analysis.key (private, mode 600) and analysis.pub. Put ONLY the public key on the server:
    ANALYSIS_PUBLIC_KEY=<contents of analysis.pub>
Back the private key up offline (a USB stick in a drawer). Lose it and every envelope is gone for good;
that is the point.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from guardian.guardian_addons import sealed


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path.home() / "guardian-analysis"))
    a = ap.parse_args(argv)
    out = Path(a.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    key, pub = out / "analysis.key", out / "analysis.pub"
    if key.exists():
        raise SystemExit(f"{key} already exists; refusing to overwrite a private key")
    priv_b64, pub_b64 = sealed.generate_keypair()
    key.write_text(priv_b64 + "\n"); key.chmod(0o600)
    pub.write_text(pub_b64 + "\n")
    print(f"private key: {key}   (never leaves this machine)\npublic key : {pub}\nfingerprint: {sealed.fingerprint(pub_b64)}")
    print(f"\non the server, set:\n  ANALYSIS_PUBLIC_KEY={pub_b64}")


if __name__ == "__main__":
    main()
