// Manifest V3 forbids inline scripts, so the popup logic lives here.
const st = document.getElementById("status"), det = document.getElementById("detail"), tg = document.getElementById("toggle");
const s = await chrome.storage.local.get({ server: "", token: "", enabled: true });
tg.setAttribute("aria-checked", String(s.enabled));
if (!s.server || !s.token) {
  st.textContent = "Not linked yet"; st.className = "status caution";
  det.textContent = "Open Settings and paste the link code from Security Center.";
} else {
  st.textContent = s.enabled ? "Protecting this browser" : "Protection is off";
  st.className = "status " + (s.enabled ? "safe" : "stop");
  try { document.getElementById("server").textContent = new URL(s.server).hostname; } catch (_) {}
}
tg.onclick = async () => {
  const on = tg.getAttribute("aria-checked") !== "true";
  tg.setAttribute("aria-checked", String(on));
  await chrome.storage.local.set({ enabled: on });
  st.textContent = on ? "Protecting this browser" : "Protection is off";
  st.className = "status " + (on ? "safe" : "stop");
};
