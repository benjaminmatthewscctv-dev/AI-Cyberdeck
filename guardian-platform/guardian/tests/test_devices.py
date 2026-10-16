"""Area 1 (light): LAN device bookkeeping, baseline + anomaly alerts, discovery parsing, routes, and the DNS hooks."""
import hashlib
from pathlib import Path

from dnslib import QTYPE, RCODE, RR, A, DNSRecord

from features_harness import DEV, build
from guardian.config import Settings
from guardian.db import DB
from guardian.dns_server import DNSHandler
from guardian.guardian_features import devices
from guardian.guardian_features.devices import LanWatch, parse_neighbours, vendor_of
from guardian.guardian_features.store import Store
from guardian.pipeline import DeviceRegistry

DAY = 86400
ARP_WIN = """
Interface: 192.168.1.10 --- 0xb
  Internet Address      Physical Address      Type
  192.168.1.1           a4-2b-8c-11-22-33     dynamic
  192.168.1.23          2c-aa-8e-aa-bb-cc     dynamic
  192.168.1.40          b8-27-eb-00-11-22     dynamic
  192.168.1.77          de-ad-be-ef-00-01     dynamic
  192.168.1.255         ff-ff-ff-ff-ff-ff     static
  224.0.0.22            01-00-5e-00-00-16     static
  239.255.255.250       01-00-5e-7f-ff-fa     static
"""
IP_NEIGH = """192.168.1.1 dev eth0 lladdr a4:2b:8c:11:22:33 REACHABLE
192.168.1.55 dev eth0 lladdr d8:31:34:55:66:77 STALE
192.168.1.99 dev eth0  FAILED
"""


def _watch(tmp_path, sent=None, now=None):
    store = Store(tmp_path / "d.db")
    clock = {"t": now or 1_800_000_000}

    async def notify(device, category, message, escalate=False):
        (sent if sent is not None else []).append((device, category, message, escalate))
    w = LanWatch(store, notify, now=lambda: clock["t"])
    return w, store, clock


# ---------------- discovery ----------------
def test_parse_neighbours_and_oui():
    rows = parse_neighbours(ARP_WIN)
    assert [ip for ip, _ in rows] == ["192.168.1.1", "192.168.1.23", "192.168.1.40", "192.168.1.77"]
    assert rows[1][1] == "2C:AA:8E:AA:BB:CC"
    assert [ip for ip, _ in parse_neighbours(IP_NEIGH)] == ["192.168.1.1", "192.168.1.55"]
    oui = devices.load_oui()
    assert len(oui) >= 150
    assert vendor_of(oui, "2c-aa-8e-aa-bb-cc") == "Wyze" and vendor_of(oui, "B8:27:EB:00:11:22") == "Raspberry Pi"
    assert vendor_of(oui, "d8:31:34:55:66:77") == "Roku" and vendor_of(oui, "de:ad:be:ef:00:01") is None


async def test_discover_labels_by_vendor(tmp_path):
    w, store, clock = _watch(tmp_path)
    assert await w.discover(ARP_WIN) == 4
    v = {d["ip"]: d for d in w.view()}
    assert v["192.168.1.23"]["label"] == "Wyze device" and v["192.168.1.23"]["vendor"] == "Wyze"
    assert v["192.168.1.77"]["label"] == "Unknown device" and v["192.168.1.77"]["named"] is False
    assert all(d["status"] == "amber" and d["learning"] for d in v.values())     # first week: learning
    w.set_label("192.168.1.77", "  Garage  camera ")
    await w.discover(ARP_WIN)                                                       # a rename survives rediscovery
    assert {d["ip"]: d["label"] for d in w.view()}["192.168.1.77"] == "Garage camera"


# ---------------- record / flush / anomalies ----------------
async def test_record_is_hashed_and_baseline_then_alerts(tmp_path):
    sent = []
    w, store, clock = _watch(tmp_path, sent)
    ip = "192.168.1.23"
    for d in ("wyze.com", "amazonaws.com", "wyze.com"):
        w.record(ip, d)
    assert await w.flush() == []
    rows = store.q("SELECT dom_hash FROM device_dest WHERE ip=?", (ip,))
    assert {r["dom_hash"] for r in rows} == {hashlib.sha256(b"wyze.com").hexdigest(), hashlib.sha256(b"amazonaws.com").hexdigest()}
    assert not any("wyze" in str(tuple(r)) for r in store.q("SELECT * FROM device_dest"))          # never the name
    assert store.q("SELECT n FROM device_hours WHERE ip=?", (ip,))[0]["n"] == 3
    # a flood of new places during the learning week is quietly learned
    for i in range(40):
        w.record(ip, f"new{i}.example")
    assert await w.flush() == [] and not sent
    # after the baseline: > 20 new destinations in an hour alerts, once per 6 h
    clock["t"] += 8 * DAY
    for i in range(25):
        w.record(ip, f"odd{i}.example")
    alerts = await w.flush()
    assert [a["reason"] for a in alerts] == ["new_places"] and alerts[0]["value"] == 25
    assert sent and sent[0][0] == "lan:192.168.1.23" and "many new places" in sent[0][2] and "Wyze" not in sent[0][2]
    for i in range(25):
        w.record(ip, f"odd2{i}.example")
    assert await w.flush() == []                                                                     # deduped
    v = {d["ip"]: d for d in w.view()}[ip]
    assert v["status"] == "red" and v["last_alert"]["reason"] == "new_places" and v["learning"] is False
    # a week later with nothing odd it is green again
    clock["t"] += 2 * DAY
    assert {d["ip"]: d["status"] for d in w.view()}[ip] == "green"


async def test_query_spike_alert(tmp_path):
    sent = []
    w, store, clock = _watch(tmp_path, sent)
    ip = "192.168.1.40"
    # a quiet week: 5 lookups an hour of the same two places
    for h in range(7 * 24):
        for _ in range(5):
            w.record(ip, "pi-hole.net" if h % 2 else "raspberrypi.com")
        await w.flush()
        clock["t"] += 3600
    clock["t"] += 3600
    for _ in range(600):
        w.record(ip, "raspberrypi.com")
    alerts = await w.flush()
    assert [a["reason"] for a in alerts] == ["spike"] and "busier than usual" in sent[-1][2]
    assert devices.summary(store, "home")["devices"]["alerts_this_week"] == 1


# ---------------- routes ----------------
def test_routes_device_or_admin_and_quarantine(tmp_path):
    c, admin, store, sent, deps, (watch,) = build(tmp_path, devices)
    assert deps["app"].state.lan_watch is watch
    watch.set_label("192.168.1.23", "Porch camera")
    assert c.get("/api/f/devices").status_code == 401
    row = c.get("/api/f/devices", headers=DEV).json()["devices"][0]
    assert row["label"] == "Porch camera" and {"ip", "vendor", "label", "last_seen", "light", "anomalies", "quarantined"} <= set(row)
    assert row["light"] == "amber" and row["anomalies"] == 0
    assert admin.get("/api/f/devices").status_code == 200                                     # cookie alone
    assert c.post("/api/f/devices/192.168.1.23/label", json={"label": "Back door"}, headers=DEV).json()["label"] == "Back door"
    assert c.post("/api/f/devices/not-an-ip/label", json={"label": "x"}, headers=DEV).status_code == 400
    assert c.post("/api/f/devices/192.168.1.23/quarantine", json={"on": True}, headers=DEV).status_code == 401   # admin only
    r = admin.post("/api/f/devices/192.168.1.23/quarantine", json={"on": True}).json()
    assert r["quarantined"] is True and watch.is_quarantined("192.168.1.23")
    assert admin.get("/api/f/devices").json()["devices"][0]["status"] == "red"
    # survives a restart
    assert LanWatch(store).is_quarantined("192.168.1.23")
    admin.post("/api/f/devices/192.168.1.23/quarantine", json={"on": False})
    assert not watch.is_quarantined("192.168.1.23")


# ---------------- DNS hooks ----------------
class _Allow:
    action = "allow"


class _Detector:
    stopped_count = 0

    async def decide(self, qname, device):
        return _Allow()


async def test_dns_handler_hooks(tmp_path):
    s = Settings(data_dir=Path(tmp_path), offline=True)
    db = DB(":memory:")
    handler = DNSHandler(s, _Detector(), DeviceRegistry(db, s), db)
    canned = DNSRecord.question("example.com").reply()
    canned.add_answer(RR("example.com", QTYPE.A, rdata=A("93.184.216.34"), ttl=60))

    async def forward(data, over_tcp):
        return canned.pack()
    handler.forward = forward
    seen = []
    handler.on_query = lambda ip, dom: seen.append((ip, dom))
    quarantined = {"192.168.1.66"}
    handler.is_quarantined = lambda ip: ip in quarantined

    ok = DNSRecord.parse(await handler.handle(DNSRecord.question("www.example.com").pack(), "192.168.1.5"))
    assert str(ok.rr[0].rdata) == "93.184.216.34"
    assert seen == [("192.168.1.5", "example.com")]                                  # registered domain, not the host
    nx = DNSRecord.parse(await handler.handle(DNSRecord.question("www.example.com").pack(), "192.168.1.66"))
    assert nx.header.rcode == RCODE.NXDOMAIN and len(seen) == 1                       # paused: no answer, no bookkeeping
    # hooks that blow up never break a lookup
    def boom(*a):
        raise RuntimeError("hook bug")
    handler.on_query = boom
    handler.is_quarantined = boom
    ok = DNSRecord.parse(await handler.handle(DNSRecord.question("www.example.com").pack(), "192.168.1.5"))
    assert str(ok.rr[0].rdata) == "93.184.216.34"
    # default: no hooks at all
    handler.on_query = handler.is_quarantined = None
    assert DNSRecord.parse(await handler.handle(DNSRecord.question("www.example.com").pack(), "192.168.1.5")).rr


# ---------------- #18 / #19: consent check, firmware, offboarding ----------------
import httpx                                                                       # noqa: E402

from guardian.guardian_features.devices import default_credential_check, firmware_advisory, load_cve_table  # noqa: E402


def _cred_factory(status):
    def handler(req):
        return httpx.Response(status)
    return lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_default_credential_check_is_consent_gated_and_once(tmp_path):
    c, admin, store, sent, deps, (watch,) = build(tmp_path, devices,
                                                  extra_deps={"cred_client_factory": _cred_factory(200)})
    store.x("INSERT INTO lan_devices(ip,mac,vendor,label,first_seen,last_seen,baseline_until) VALUES(?,?,?,?,?,?,?)",
            ("192.168.1.50", "AA:BB:CC:00:00:01", "Hikvision", "Front camera", 1, 1, 1))
    # no consent row -> no probing
    assert c.post("/api/f/devices/192.168.1.50/check", headers=DEV).status_code == 401   # admin only
    assert admin.post("/api/f/devices/192.168.1.50/check").status_code == 403            # needs consent first
    # consent is admin only
    assert c.post("/api/f/devices/192.168.1.50/consent", json={"checks": True}, headers=DEV).status_code == 401
    assert admin.post("/api/f/devices/192.168.1.50/consent", json={"checks": True}).json()["consent"] is True
    r = admin.post("/api/f/devices/192.168.1.50/check").json()
    assert r["default_login_works"] is True and r["checked"] is True
    # once per consent
    assert admin.post("/api/f/devices/192.168.1.50/check").status_code == 409
    row = {d["ip"]: d for d in watch.view()}["192.168.1.50"]
    assert row["default_login_works"] is True and "Change the factory password" in " ".join(row["gaps"])
    assert sent and "factory password" in sent[-1][2]


async def test_default_credential_check_no_docs_no_probe(tmp_path):
    # Wyze has an empty documented-default list: nothing is attempted, result is None
    res = await default_credential_check("192.168.1.9", "Wyze", client_factory=_cred_factory(200))
    assert res["default_login_works"] is None and res["checked"] is False


def test_firmware_entry_and_cve_advisory(tmp_path):
    c, admin, store, sent, deps, (watch,) = build(tmp_path, devices)
    store.x("INSERT INTO lan_devices(ip,mac,vendor,label,first_seen,last_seen,baseline_until) VALUES(?,?,?,?,?,?,?)",
            ("192.168.1.51", "AA:BB:CC:00:00:02", "Hikvision", "NVR", 1, 1, 1))
    r = c.post("/api/f/devices/192.168.1.51/firmware", json={"version": "V5.5.700"}, headers=DEV).json()
    assert r["firmware"] == "V5.5.700" and r["advisory"] and "CVE-2021-36260" == r["advisory"]["id"]
    row = {d["ip"]: d for d in watch.view()}["192.168.1.51"]
    assert row["firmware"] == "V5.5.700" and row["advisory"]["id"] == "CVE-2021-36260"
    # a current firmware clears the advisory
    assert c.post("/api/f/devices/192.168.1.51/firmware", json={"version": "V5.5.900"}, headers=DEV).json()["advisory"] is None
    table = load_cve_table()
    assert firmware_advisory(table, "Dahua", None) and firmware_advisory(table, "Unknownmaker", None) is None


def test_offboard_hides_and_quarantines(tmp_path):
    c, admin, store, sent, deps, (watch,) = build(tmp_path, devices)
    watch.set_label("192.168.1.52", "Old doorbell")
    r = c.post("/api/f/devices/192.168.1.52/offboard", headers=DEV).json()
    assert r["left"] is True and all(isinstance(s, str) for s in r["checklist"]) and watch.is_quarantined("192.168.1.52")
    ips = [d["ip"] for d in c.get("/api/f/devices", headers=DEV).json()["devices"]]
    assert "192.168.1.52" not in ips                                              # hidden by default
    shown = c.get("/api/f/devices?include_left=true", headers=DEV).json()["devices"]
    assert any(d["ip"] == "192.168.1.52" and d["left"] and d["status"] == "grey" for d in shown)
    assert devices.summary(store, "home")["devices"]["offboarded"] == 1
