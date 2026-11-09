// [TESTING-PHASE] One switch for the off-site testing allowances in the app.
//
// While the deck and the home PC run over Tailscale from remote networks, the app links to nodes
// over plain http:// (the tailnet encrypts the wire) and the Android network security config allows
// cleartext traffic (android/app/build.gradle.kts, gradle property TESTING_PHASE, which picks
// res/xml/network_security_testing.xml). For a production build:
//   flutter build apk --dart-define=TESTING_PHASE=false   (build.ps1 -Production does this)
// and the app then uses https everywhere, with plain http only to Guardian's tunnel address 10.66.66.1
// (WireGuard already encrypts it) and loopback; network_security_production.xml says the same to Android,
// and the Kotlin helpers (NodeAddress.kt) follow the same rule. The node's own https name
// (https://<home name>.duckdns.org:9443, Part 9) comes from GET /api/f/node and the pairing link.
// tools/testing_phase.py --check verifies the shipped defaults are off before packaging.
const bool testingPhase = bool.fromEnvironment('TESTING_PHASE', defaultValue: false);

/// Plain-http hosts a production build may use: the tunnel address and loopback.
const productionCleartextHosts = {'10.66.66.1', '127.0.0.1', 'localhost', '::1'};

/// True when a node address is acceptable for this build ([testing] defaults to the build's switch).
/// https is always fine. Production: plain http only to [productionCleartextHosts]. Testing: also the
/// RFC1918 home network and the Tailscale/WireGuard ranges; public internet names always need https.
bool serverAllowed(Uri u, {bool testing = testingPhase}) {
  if (u.scheme == 'https') return u.host.isNotEmpty;
  if (u.scheme != 'http') return false;
  final h = u.host.toLowerCase();
  if (productionCleartextHosts.contains(h)) return true;
  if (!testing) return false;
  if (h.endsWith('.local') || h.endsWith('.lan') || h.endsWith('.ts.net') || !h.contains('.')) return true;
  if (h.startsWith('10.') || h.startsWith('192.168.') || h.startsWith('100.')) return true;
  final m172 = RegExp(r'^172\.(\d{1,2})\.').firstMatch(h);
  if (m172 != null) {
    final second = int.tryParse(m172.group(1)!) ?? 0;
    if (second >= 16 && second <= 31) return true;
  }
  return false;
}
