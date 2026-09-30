// [TESTING-PHASE] One switch for the off-site testing allowances in the app.
//
// While the deck and the home PC run over Tailscale from remote networks, the app links to nodes
// over plain http:// (the tailnet encrypts the wire) and the Android manifest allows cleartext
// traffic (android/app/build.gradle.kts, gradle property TESTING_PHASE). For a production build:
//   flutter build apk --dart-define=TESTING_PHASE=false   (build.ps1 -Production does this)
// and the app then refuses any non-https node except localhost. tools/testing_phase.py --check
// verifies the shipped default is off before packaging.
const bool testingPhase = bool.fromEnvironment('TESTING_PHASE', defaultValue: true);

/// True when a node address is acceptable for this build.
bool serverAllowed(Uri u) {
  if (u.scheme == 'https') return true;
  if (u.host == 'localhost' || u.host == '127.0.0.1') return true;
  return testingPhase;   // [TESTING-PHASE] plain http to a LAN / Tailscale node
}
