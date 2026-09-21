# Example Linux app for the deck's app store: prints sensor readings from deckd's local API every second.
import json, time, urllib.request
for i in range(5):
    s = json.load(urllib.request.urlopen("http://127.0.0.1:8080/state"))
    print("tick %d: %.1f C, %.0f %% RH, roll %.0f deg" % (i, s["thermo"].get("temperature", 0), s["thermo"].get("humidity", 0), s["move"].get("roll", 0)), flush=True)
    time.sleep(1)
print("done")
