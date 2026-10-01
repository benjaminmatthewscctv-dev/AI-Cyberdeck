"""Agent configuration, stored at ~/.guardian-agent/config.json.

    server          https://your-box            (the only host this agent ever talks to)
    token           gd_...                      device bearer token minted from the dashboard ("agent" kind)
    household       random pseudonym            generated once; the server only ever sees its hash
    client_cert     path to box.crt             mTLS client certificate (deploy/pki/issue-client.sh)
    client_key      path to box.key
    ca_cert         path to guardian-ca.crt     pin the box's CA rather than trusting the system store
    mode            shadow | enforce            shadow = log locally, submit nothing
    learn_days      14                          baseline learning window
    capture_pixels  false                       tier-2 window capture on high-confidence remote-tool hits
    listen_port     8377                        local endpoint the browser extension posts navigation events to
    hook_secret     random                      the extension must send it as X-Guardian-Hook; without it any web
                                                page on this PC could feed the sentinel fake events
"""
from __future__ import annotations

import json
import secrets
from dataclasses import asdict, dataclass, field
from pathlib import Path

HOME = Path.home() / ".guardian-agent"


@dataclass
class Config:
    server: str = ""
    token: str = ""
    household: str = field(default_factory=lambda: "h_" + secrets.token_urlsafe(18))
    client_cert: str = ""
    client_key: str = ""
    ca_cert: str = ""
    mode: str = "shadow"
    learn_days: int = 14
    capture_pixels: bool = False
    listen_port: int = 8377
    hook_secret: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    quiet_close_s: int = 20 * 60
    poll_s: float = 1.0
    analysis_public_key: str = ""
    analysis_key_fp: str = ""
    # [TESTING-PHASE] set by `sentinel link --testing-phase`: allows a plain http:// server (LAN / Tailscale).
    # Production links are https with the pinned CA; the flag and this field go away at packaging.
    testing_phase: bool = False

    @classmethod
    def load(cls, path: Path = HOME / "config.json") -> "Config":
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8-sig"))   # tolerate a BOM from PowerShell edits
            c = cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
            if not data.get("hook_secret"):          # config written before the hook secret existed
                c.save(path)
        else:
            c = cls()
            c.save(path)
        return c

    def save(self, path: Path = HOME / "config.json") -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2))
        try:
            path.chmod(0o600)
        except OSError:
            pass

    @property
    def enforce(self) -> bool:
        return self.mode == "enforce"
