"""show_vitals_report - prints the newest camera_vitals report: the summary and each window next to the watch."""
import glob, json, os
HERE = os.path.dirname(os.path.abspath(__file__))
files = sorted(glob.glob(os.path.join(HERE, "reports", "camera_vitals_*.json")), key=os.path.getmtime)
if not files: raise SystemExit("no camera_vitals report yet")
d = json.load(open(files[-1]))
print(os.path.basename(files[-1])); print(json.dumps(d["summary"]))
print("%-8s %-10s %-6s | %-12s %-5s | %s" % ("heart", "conf", "watch", "breaths/min", "conf", "face px"))
for w in d["windows"][:40]:
    print("%-8s %-10s %-6s | %-12s %-5s | %s" % (
        "-" if w["heart"] is None else round(w["heart"]), round(w["heart_conf"], 2), w["watch"] if w["watch"] is not None else "-",
        "-" if w["resp"] is None else round(w["resp"], 1), round(w["resp_conf"], 2), w["face_px"]))
