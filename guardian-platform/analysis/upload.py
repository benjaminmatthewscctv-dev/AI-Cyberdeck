"""Push derived, content-free patterns to the dashboard.

    python -m analysis.upload --server https://your-box --password ... --patterns ~/guardian-analysis/derived/patterns.json
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import httpx


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", required=True)
    ap.add_argument("--password", default=os.environ.get("ADMIN_PASSWORD", ""))
    ap.add_argument("--patterns", required=True)
    a = ap.parse_args(argv)
    pat = json.loads(Path(a.patterns).expanduser().read_text())
    body = {"derived_at": pat["derived_at"], "tag_weights": pat.get("tag_weights", {}),
            "sequences": pat.get("sequences", [])[:500], "notes": pat.get("notes", "")[:2000]}
    with httpx.Client(base_url=a.server.rstrip("/"), timeout=30) as c:
        c.post("/api/login", json={"password": a.password}).raise_for_status()
        c.post("/api/admin/patterns", json=body).raise_for_status()
    print(f"uploaded patterns from {pat['sessions']} sessions to {a.server}/center")


if __name__ == "__main__":
    main()
