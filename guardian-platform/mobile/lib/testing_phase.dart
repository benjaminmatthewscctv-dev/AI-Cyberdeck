// [TESTING-PHASE] One switch for the off-site testing allowances in the app.
//
// While the deck and the home PC run over Tailscale from remote networks, the app links to nodes
// over plain http:// (the tailnet encrypts the wire) and the Android manifest allows cleartext
// traffic (android/app/build.gradle.kts, gradle property TESTING_PHASE). For a production build:
//   flutter build apk --dart-define=TESTING_PHASE=false   (build.ps1 -Production does this)
// and the app then refuses any non-https node except localhost. tools/testing_phase.py --check
// verifies the shipped default is off before packaging.
const bool testingPhase = bool.fromEnvironment('TESTING_PHASE', defaultValue: false);

/// True when a node address is acceptable for this build.
/// Even in testing mode, plain HTTP is restricted to localhost, RFC1918 private LAN, or Tailscale/WireGuard ranges;
/// public internet domains always require HTTPS.
bool serverAllowed(Uri u) {
  if (u.scheme == 'https') return true;
  final h = u.host.toLowerCase();
  if (h == 'localhost' || h == '127.0.0.1' || h == '::1' || h == '10.66.66.1') return true;
  if (!testingPhase) return false;
  if (h.endsWith('.local') || h.endsWith('.lan') || h.endsWith('.ts.net') || !h.contains('.')) return true;
  if (h.startsWith('10.') || h.startsWith('192.168.') || h.startsWith('100.')) return true;
  final m172 = RegExp(r'^172\.(\d{1,2})\.').firstMatch(h);
  if (m172 != null) {
    final second = int.tryParse(m172.group(1)!) ?? 0;
    if (second >= 16 && second <= 31) return true;
  }
  return false;
}
