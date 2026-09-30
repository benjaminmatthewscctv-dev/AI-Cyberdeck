# Security Center — phone app (Flutter, Android + iOS)

What it does
- **Listen along.** Person puts a suspicious call on speaker, taps the button.
  The phone's own speech recogniser produces text; the on-device cue engine
  (`lib/cues.dart`, generated from the server's Python reference) scores it live
  and shows plain-language warnings with the words it heard. At 75+ the trusted
  contact is alerted through the server. **No audio is recorded or uploaded.**
- **Caller warnings.** Android: `CallScreeningService` rejects reported scam
  numbers before the phone rings and silences spam. iOS: a Call Directory
  Extension labels or blocks numbers the app has synced. Both draw on the shared
  caller-reputation cache on the server (`/api/calls/*`).
- **Check a link** before opening it (`/api/ext/check`).
- **Safe browsing setup**: Private DNS hostname on Android, DoH profile on iPhone.

Why it is built this way (platform limits, not choices)
- iOS gives apps no access to call audio and no live incoming-number callback.
  That is why listen-along is speakerphone-based and caller ID is a pushed list.
- Android 10+ blocks third-party call recording; the accessibility workaround is
  banned from Play. Speakerphone + on-device speech recognition is the compliant path.
- The `speech_to_text` plugin uses Apple's and Google's on-device recognisers
  (`requiresOnDeviceRecognition` where supported), so it works with no signal.

Build
```
powershell -File build.ps1          # Android: analyze + test + release APK -> Downloads\SecurityCenter-<version>.apk
python tools/gen_cues_dart.py       # whenever guardian/guardian_addons/cues.py changes
python tools/gen_redact_dart.py     # whenever guardian/guardian_addons/redact.py changes
```
The Android project is committed (`android/`, scaffolded with Flutter 3.47.5, Kotlin pieces merged,
`applicationId com.guardian.securitycenter`, `minSdk 29`, coroutines dependency, `ScreeningService`
declared; `kotlin.incremental=false` in `android/gradle.properties` works around a Kotlin cache error on
this PC). The APK is debug-signed: sideload it on your own phones, add a keystore before Play.
`READ_PHONE_STATE` is not requested; `CallScreeningService` gets the number from `Call.Details`.

iOS is not scaffolded here (no Mac in the loop): `flutter create . --platforms ios` on a Mac, then:
- iOS: add a Call Directory Extension target named `CallDirectory` (bundle id
  `com.guardian.securitycenter.CallDirectory`), drop in `ios/CallDirectory/*`,
  enable the App Group `group.com.guardian.securitycenter` on both targets,
  add `ios/Runner/CallerIdPlugin.swift` and register it in `AppDelegate.swift`,
  merge `Runner-Info.snippet.plist`.

Linking a phone: dashboard → Devices → "Link a phone" → shows a QR whose payload is
`{"server":"https://guard.example.com","token":"gd_…"}`. Scan it in Settings.

Store submission notes
- Play: declare `CallScreeningService` under "Default call screening" use case;
  no `READ_CALL_LOG`, no accessibility service. Microphone is foreground-only.
- App Store: Call Directory extensions are the sanctioned path; state clearly
  that listen-along does not record. Include the two-party-consent notice (it's
  already in Settings → Privacy).

## Call records (Security Center capture)
`lib/redact.dart` is generated from the server's `redact.py` (`python tools/gen_redact_dart.py`) so the phone
strips exactly what the server strips: SSNs, card and routing numbers, one-time codes, gift codes, names,
addresses, dates of birth, spoken-out digit strings. Redaction runs on every recognised chunk **before** the cue
engine, the server `analyze` call, or anything else sees it.

When a call ends at "caution" or above, the app asks once whether to send a record. If yes,
`lib/session_submit.dart` seals the redacted transcript to the analysis public key (format identical to
`sealed.py`: X25519 → HKDF-SHA256 → ChaCha20-Poly1305, `GS1` header) and posts tags + score + indicators +
envelope to `/api/ingest/session`. Declining sends nothing. No audio exists at any point.

mTLS: import the device `.p12` from `deploy/pki/issue-client.sh` into the phone's certificate store; iOS
and Android will present it when the server requests a client certificate on `/api/ingest/*`.
