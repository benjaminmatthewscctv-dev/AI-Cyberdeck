// Manifest V3 forbids inline scripts, so the block page logic lives here.
import { call } from "./api.js";
let d = {};
try { d = JSON.parse(decodeURIComponent(location.hash.slice(1))); } catch {}
if (d && typeof d === "object") {
  if (d.action === "hold") document.getElementById("card").classList.add("hold");
  document.getElementById("headline").textContent = String(d.headline || "This site looks like a scam").slice(0, 160);
  const ul = document.getElementById("reasons");
  for (const r of (Array.isArray(d.reasons) ? d.reasons : []).slice(0, 3)) {
    const li = document.createElement("li"); li.textContent = String(r).slice(0, 200); ul.appendChild(li);
  }
  document.getElementById("advice").textContent = String(d.advice || "Close this tab. If someone told you to visit it, they are not who they say they are.").slice(0, 300);
  document.getElementById("domain").textContent = d.domain ? "Site: " + String(d.domain).slice(0, 253) : "";
}
document.getElementById("back").onclick = () => { location.replace("about:blank"); };
const ask = document.getElementById("ask"), note = document.getElementById("note");
ask.onclick = async () => {
  ask.disabled = true; ask.textContent = "Sending…";
  try {
    // The help button on the server side: names only this device, never the site, and pushes the
    // four things to do right now to the trusted contact.
    const r = await call("/api/ingest/panic", { device: "", note: "asked from the block page" });
    ask.textContent = "Message sent";
    note.textContent = "Your trusted contact has been sent a message. " + (r.steps ? r.steps[0] : "");
    note.hidden = false;
  } catch (e) {
    ask.disabled = false; ask.textContent = "Ask my trusted contact";
    note.textContent = e.message === "not-linked" ? "This browser is not linked to Security Center yet, so the message could not be sent. Call your trusted contact yourself."
                                                  : "Security Center could not be reached. Call your trusted contact yourself.";
    note.hidden = false;
  }
};
