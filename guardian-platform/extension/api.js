// Thin client for the Security Center API. Shared by background + popup + options.
export async function settings() {
  const s = await chrome.storage.local.get({ server: "", token: "", enabled: true });
  return s;
}

export async function call(path, body, method = body ? "POST" : "GET") {
  const { server, token } = await settings();
  if (!server || !token) throw new Error("not-linked");
  const r = await fetch(server.replace(/\/$/, "") + path, {
    method,
    headers: { "content-type": "application/json", authorization: "Bearer " + token },
    body: body ? JSON.stringify(body) : undefined,
    signal: AbortSignal.timeout(4000),
  });
  if (r.status === 401) throw new Error("not-linked");
  // the household does not run the app this route belongs to (the node's tier, GUARDIAN_APPS)
  if (r.status === 403 && r.headers.get("x-app-off")) throw new Error("app-off");
  if (!r.ok) throw new Error("server-" + r.status);
  return r.json();
}

export function registeredDomain(host) {
  // Good-enough public-suffix handling for the client-side cache key.
  const parts = host.toLowerCase().split(".");
  const two = new Set(["co.uk", "com.au", "co.jp", "com.br", "co.nz", "org.uk", "gov.uk", "com.mx", "co.in"]);
  const tail = parts.slice(-2).join(".");
  return parts.slice(two.has(tail) ? -3 : -2).join(".");
}
