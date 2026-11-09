# Security Center — phone app (Flutter, Android + iOS)

## Two apps, one project (build 17)
Money got its own app so neither is cluttered. Both are built from this project as Gradle flavors:

| | Security Center | Guardian Money |
|---|---|---|
| flavor / entry | `security` / `lib/main.dart` | `money` / `lib/main_money.dart` |
| Android package | `com.guardian.securitycenter` (unchanged) | `com.guardian.money` |
| tabs | Today · Protect · Family · Explore | Home · Budget · Family · More |
| holds | calls, messages, links, photos, identity, devices, away-from-home tunnel, circle, kids' safety, drills | purchase approvals, envelopes, cards and Try a tap, assistants, "I'm about to buy", family sign-off, allowances, the first questions |

- **One link.** Guardian Money borrows this phone's link from Security Center (`AppLinks.kt`: `LinkShareActivity`, guarded
  by a signature permission and a caller check), so the person is the same family member in both and pairs only once.
  Without Security Center it links with an invite code like any phone.
- **Hand-offs.** A money route in Security Center (`money.approvals`, `money.envelope:groceries`…) opens Guardian Money at
  that screen; anything else asked of Guardian Money opens Security Center (`lib/apps.dart`, `guardian/apps` channel).
  Security Center keeps one card for waiting purchases and, until Guardian Money is installed, can install it from home
  and still approve what is waiting.
- **Notifications.** Guardian Money posts the Approve / Decline purchase notifications. Security Center stops as soon as
  Guardian Money is on the phone (`MoneyModel.postNotifications`, `PurchaseWatch`), never before.
- **Updates.** Each app follows its own release channel on the node (`/api/app/latest?app=security|money`); the Money
  app's signed manifest also signs its app name. `build.ps1 -App security|money|both`.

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
powershell -File build.ps1          # Android: analyze + test + both apps' release APKs -> Downloads\SecurityCenter-<version>.apk, GuardianMoney-<version>.apk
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

## Suspect calls
Android hands every call from a number that is **not in the contacts** to the screening service
(`ScreeningService.kt`). `SuspectCalls.kt` records it as suspect when the node's reputation says scam,
spam or robocall, or (setting "Treat unknown numbers as suspect", on by default) simply because it is
unknown, and raises a notification with a **Transcribe** action. Tapping it opens listen-along for that
call; the redacted transcript, score and cues are kept with the call in the **Calls** tab
(`lib/calls.dart`), which lists number, time and duration. Duration comes from the call log when the
person allows it (only the flagged numbers are looked up), otherwise from how long listen-along ran.
Per call: delete the transcript, mark a **false detection** (removes it, never flags that number on this
phone again, reports it to the node as safe), or remove it. Everything stays on the phone.

Platform limits, stated plainly: an app cannot start the microphone silently from the background, so
transcription starts with one tap on the notification; and on Android 10+ the phone call usually keeps
the microphone to itself, so listen-along may hear silence even on speaker. The screen warns after 25 s
of silence; the reliable setup is listen-along on a second device (a tablet) beside the phone on speaker.

## Self-update
The app updates itself from the node it is linked to: `lib/updater.dart` asks `/api/app/latest?abi=`,
compares (version, build) with the installed package, downloads over the phone's own bearer token,
verifies the node's SHA-256 and hands the APK to Android's installer through `UpdateInstaller.kt`
(FileProvider on the app cache, `REQUEST_INSTALL_PACKAGES`; Android asks once to allow installs from
this app and always shows its own confirmation). Checks run on start and every six hours in the
foreground, plus "Check for updates now" in Settings. A release marked *mandatory* shows a dialog
that cannot be dismissed. Publish with `powershell -File build.ps1 -Publish -Notes "..."`: it bumps the
build number in `pubspec.yaml`, builds the arm64 and universal APKs, and uploads both to this PC's node;
the Pi gets them on the next peer sync. Every build must be signed with the same key (currently the
debug keystore, backed up to `%LOCALAPPDATA%\guardian-sentinelndroid-debug.keystore`) or Android
refuses the update. There is no push channel: a true push needs FCM, which this app avoids.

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
