"""Hostname normalization and registered-domain extraction."""
from __future__ import annotations

import ipaddress

import tldextract

# Offline Public Suffix List snapshot, with private suffixes (github.io, pages.dev, ...)
# so that "evil.pages.dev" is its own site and not lumped in with pages.dev.
_extract = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None, include_psl_private_domains=True)

LOCAL_SUFFIXES = (".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain", ".arpa", ".test",
                  ".invalid", ".localhost")

# Popular registrable domains where anyone can host a page on a path or subdomain that the
# Public Suffix List doesn't split out. These never get the "popular site" fast pass.
SHARED_HOSTING = {
    "windows.net", "wixsite.com", "weebly.com", "000webhostapp.com", "godaddysites.com", "square.site",
    "ngrok.io", "ngrok.app", "ngrok-free.app", "trycloudflare.com", "r2.dev", "ddns.net", "glitch.me",
    "webflow.io", "jimdosite.com", "mystrikingly.com", "gitbook.io", "ipfs.io", "dweb.link",
    "blogspot.com", "sites.google.com", "forms.gle", "linktr.ee", "canva.site", "notion.site",
    "carrd.co", "wordpress.com", "tilda.ws", "yolasite.com", "site123.me", "webnode.page",
}


def normalize(qname: str) -> str:
    return qname.strip().rstrip(".").lower()


def registered_domain(host: str) -> str:
    r = _extract(host)
    if r.top_domain_under_public_suffix:
        return r.top_domain_under_public_suffix
    # a TLD newer than the bundled suffix list: treat the last two labels as the registrable name
    labels = host.split(".")
    return ".".join(labels[-2:]) if len(labels) >= 2 else host


def split(host: str) -> tuple[str, str, str]:
    """(subdomain, domain label, public suffix)"""
    r = _extract(host)
    return r.subdomain, r.domain, r.suffix


def parents(host: str, stop_at: str) -> list[str]:
    """host and each parent down to (and including) stop_at, most specific first."""
    out, labels = [], host.split(".")
    for i in range(len(labels)):
        cand = ".".join(labels[i:])
        out.append(cand)
        if cand == stop_at:
            break
    return out


def is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def should_skip(host: str) -> bool:
    """Names we never evaluate: local names, reverse lookups, IPs, single labels."""
    if not host or "." not in host or is_ip(host):
        return True
    if host.endswith(LOCAL_SUFFIXES):
        return True
    _, domain, suffix = split(host)
    if suffix:
        return not domain
    # unknown suffix (a TLD newer than the bundled list): still evaluate anything that looks like a
    # public name, so a feed or block-list entry under it cannot slip past every tier
    labels = host.split(".")
    return len(labels) < 2 or not all(labels) or not labels[-1].isalpha()
