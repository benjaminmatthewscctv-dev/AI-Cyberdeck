"""Shared pieces: configuration loading, the live state tree, system monitor, serial port discovery."""
import os, time, threading, copy, json, collections
import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
USER_CFG = os.path.expanduser("~/.config/deckd/config.yaml")


def _merge(base, over):
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict): _merge(base[k], v)
        else: base[k] = v
    return base


def load_config():
    with open(os.path.join(HERE, "config.yaml"), encoding="utf-8") as f: cfg = yaml.safe_load(f)
    for extra in (USER_CFG, os.environ.get("DECKD_CONFIG", "")):
        if extra and os.path.exists(extra):
            with open(extra, encoding="utf-8") as f: _merge(cfg, yaml.safe_load(f) or {})
    return cfg


def expand(s):
    """expand ~ in every word of a command line / path"""
    return " ".join(os.path.expanduser(w) if w.startswith("~") else w for w in s.split(" "))


class State:
    """Thread-safe tree of live values. Widgets read it by dotted path ("sys.cpu"); numeric writes also feed a short history."""
    def __init__(self):
        self._lock = threading.RLock()
        self._d = {"sys": {}, "thermo": {}, "move": {}, "gps": {"fix": -1}, "ai": {"status": "starting", "profile": "", "tokens_per_s": 0.0},
                   "voice": {"status": "idle", "muted": False}, "links": {"gauge": False, "giga": False, "mcu": False}, "ui": {}, "chat": []}
        self._hist = collections.defaultdict(lambda: collections.deque(maxlen=120))

    def set(self, path, value):
        with self._lock:
            node = self._d; parts = path.split(".")
            for p in parts[:-1]: node = node.setdefault(p, {})
            node[parts[-1]] = value
            if isinstance(value, (int, float)) and not isinstance(value, bool): self._hist[path].append(float(value))

    def update(self, prefix, values):
        for k, v in values.items(): self.set(prefix + "." + k, v)

    def get(self, path, default=None):
        with self._lock:
            node = self._d
            for p in path.split("."):
                if not isinstance(node, dict) or p not in node: return default
                node = node[p]
            return node

    def history(self, path):
        with self._lock: return list(self._hist[path])

    def chat_add(self, role, text):
        with self._lock:
            self._d["chat"].append({"role": role, "text": text, "t": time.time()})
            del self._d["chat"][:-60]

    def chat_update_last(self, text):
        with self._lock:
            if self._d["chat"]: self._d["chat"][-1]["text"] = text

    def chat_clear(self):
        with self._lock: self._d["chat"].clear()

    def snapshot(self):
        with self._lock: return copy.deepcopy(self._d)

    def to_json(self): return json.dumps(self.snapshot(), default=str)


def find_port(vid, pid=None, configured="auto"):
    if configured and configured != "auto": return configured
    from serial.tools import list_ports
    for p in list_ports.comports():
        if p.vid == vid and (pid is None or p.pid == pid): return p.device
    return None


class SysMon(threading.Thread):
    """CPU / memory / temperature / disk / network into state.sys, once per second. Linux reads /proc; elsewhere psutil if present."""
    def __init__(self, state):
        super().__init__(daemon=True); self.state = state; self._prev = None

    def _linux(self):
        with open("/proc/stat") as f: v = [int(x) for x in f.readline().split()[1:8]]
        idle, total = v[3] + v[4], sum(v)
        if self._prev:
            dt, di = total - self._prev[1], idle - self._prev[0]
            self.state.set("sys.cpu", 100.0 * (dt - di) / dt if dt else 0.0)
        self._prev = (idle, total)
        mem = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, val = line.split(":"); mem[k] = int(val.split()[0])
        self.state.set("sys.mem", 100.0 * (mem["MemTotal"] - mem["MemAvailable"]) / mem["MemTotal"])
        self.state.set("sys.mem_free_mb", mem["MemAvailable"] // 1024)
        temps = []
        base = "/sys/class/thermal"
        for z in os.listdir(base) if os.path.isdir(base) else []:
            try:
                with open(f"{base}/{z}/temp") as f: temps.append(int(f.read()) / 1000.0)
            except (OSError, ValueError): pass
        if temps: self.state.set("sys.temp", max(temps)); self.state.set("sys.temp_f", max(temps) * 9 / 5 + 32)
        with open("/proc/loadavg") as f: self.state.set("sys.load", float(f.read().split()[0]))
        st = os.statvfs("/"); self.state.set("sys.disk", 100.0 * (1 - st.f_bavail / st.f_blocks))
        with open("/proc/uptime") as f: self.state.set("sys.uptime", int(float(f.read().split()[0])))

    def _generic(self):
        try:
            import psutil
            self.state.set("sys.cpu", psutil.cpu_percent()); self.state.set("sys.mem", psutil.virtual_memory().percent)
            self.state.set("sys.disk", psutil.disk_usage("/").percent)
        except ImportError:
            self.state.set("sys.cpu", 0.0); self.state.set("sys.mem", 0.0)

    def _ip(self):
        import socket
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("10.255.255.255", 1)); ip = s.getsockname()[0]; s.close(); return ip
        except OSError: return "offline"

    def run(self):
        n = 0
        while True:
            try:
                if os.path.exists("/proc/stat"): self._linux()
                else: self._generic()
                if n % 10 == 0: self.state.set("sys.ip", self._ip())
            except Exception as e: self.state.set("sys.error", str(e))
            n += 1; time.sleep(1)
