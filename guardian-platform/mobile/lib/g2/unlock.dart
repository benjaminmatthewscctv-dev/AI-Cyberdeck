// Guardian 2: the two things an approval needs from the phone itself.
//   • Unlock         — "is it really you?" before an approval: fingerprint / face (local_auth), the phone's PIN as the
//                       fallback Android offers, and a plain confirm only when the phone has no screen lock at all.
//   • PurchaseAlerts — the "securitycenter/purchases" channel to PurchaseAlerts.kt: an L2/L3 notification with
//                       Approve / Decline actions (decline works from the notification; approve opens the app and asks
//                       for the unlock here), plus the background check that posts them while the app is closed.
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:local_auth/local_auth.dart';
import 'levels.dart';
import 'models.dart';

abstract class Unlock {
  /// The unlock every approval goes through. Tests swap it for a fake.
  static Unlock instance = LocalAuthUnlock();
  Future<bool> confirm(BuildContext context, String reason);
}

class LocalAuthUnlock implements Unlock {
  final LocalAuthentication auth = LocalAuthentication();
  @override
  Future<bool> confirm(BuildContext context, String reason) async {
    var supported = true;
    try { supported = await auth.isDeviceSupported(); } catch (_) { supported = false; }
    if (supported) {
      try {
        return await auth.authenticate(localizedReason: reason, persistAcrossBackgrounding: true);
      } on LocalAuthException catch (e) {
        if (e.code != LocalAuthExceptionCode.noBiometricHardware && e.code != LocalAuthExceptionCode.noCredentialsSet) return false;
      } on MissingPluginException { /* desktop / tests: fall through */ } on PlatformException { return false; }
    }
    // no screen lock on this phone: say so plainly and ask once more
    if (!context.mounted) return false;
    final ok = await showDialog<bool>(context: context, builder: (d) => AlertDialog(
      icon: const Icon(Icons.lock_open_outlined),
      title: const Text('This phone has no screen lock'),
      content: Text('$reason\n\nGuardian normally checks your fingerprint or face first. Set a screen lock in Android settings so nobody else can approve on this phone.'),
      actions: [TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')),
                FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Approve'))]));
    return ok == true;
  }
}

class PurchaseAlerts {
  static const _ch = MethodChannel('securitycenter/purchases');

  /// Post (once per request) the Approve / Decline notification for a purchase waiting on this phone.
  static Future<void> notify(Purchase p) async {
    if (p.id.isEmpty || !(p.level == Level.confirm || p.level == Level.family)) return;
    final who = p.who.isNotEmpty && p.level == Level.family ? '${p.who} wants to pay' : 'Approve';
    try {
      await _ch.invokeMethod('notify', {
        'id': p.id, 'level': p.level!.n,
        'title': '$who ${money(p.amount, currency: p.currency)} at ${p.merchant.isEmpty ? 'a shop' : p.merchant}?',
        'text': [if (p.reasons.isNotEmpty) p.reasons.first, p.level == Level.family ? 'Waiting for family to approve.' : 'Waiting for your OK.']
            .join(' '),
      });
    } catch (_) { /* tests / iOS: no native side */ }
  }

  static Future<void> cancel(String id) async { try { await _ch.invokeMethod('cancel', {'id': id}); } catch (_) {} }

  /// Start the background check (Android WorkManager, every 15 minutes while linked).
  static Future<void> startWatch() async { try { await _ch.invokeMethod('startWatch'); } catch (_) {} }

  /// Stop the background check and take down what this app already posted (the other app notifies purchases now,
  /// or this household does not run the Money app).
  static Future<void> stopWatch() async { try { await _ch.invokeMethod('stopWatch'); } catch (_) {} }

  /// Take down what this app posted (and forget it), keeping the background check: Guardian Money is posting them
  /// now, but this app's check goes on deciding on every run, so it takes over again by itself if Money goes quiet.
  static Future<void> withdraw() async { try { await _ch.invokeMethod('withdraw'); } catch (_) {} }

  /// Approve taps from the notification. Returns the request id the app was launched for, if any.
  static Future<String?> bind(void Function(String id) onApprove) async {
    _ch.setMethodCallHandler((call) async { if (call.method == 'approve' && call.arguments != null) onApprove(call.arguments.toString()); return null; });
    try { return await _ch.invokeMethod<String>('launch'); } catch (_) { return null; }
  }
}
