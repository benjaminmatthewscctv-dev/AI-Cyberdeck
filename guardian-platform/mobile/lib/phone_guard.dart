// Thin wrappers around the Android side of areas 3, 4 and 5 (SimCanary.kt, AccessibilityWatch.kt, the
// child-phone mirror in MessageWatch.kt). Everything goes over the existing "securitycenter/watch" channel.
import 'package:flutter/services.dart';
import 'package:permission_handler/permission_handler.dart';

class PhoneGuard {
  static const _ch = MethodChannel('securitycenter/watch');

  /// SIM swap alerts: whether the watcher is on, and whether Android has granted READ_PHONE_STATE.
  static Future<({bool on, bool permitted})> simStatus() async {
    try {
      final r = (await _ch.invokeMethod<Map>('simWatchStatus')) ?? {};
      return (on: r['on'] == true, permitted: r['permitted'] == true);
    } catch (_) { return (on: false, permitted: false); }
  }

  /// Turn the SIM watcher on (asks for the phone-state permission first) or off. Returns the resulting state.
  static Future<bool> setSimWatch(bool on) async {
    if (on) {
      final p = await Permission.phone.request();
      if (!p.isGranted) { if (p.isPermanentlyDenied) openAppSettings(); return false; }
    }
    try { await _ch.invokeMethod('simWatch', {'on': on}); } catch (_) { return false; }
    return on;
  }

  /// Mirror the child-phone profile so the notification listener knows to watch store purchases.
  static Future<void> setChild(bool on, num limit) async {
    try { await _ch.invokeMethod('setChild', {'on': on, 'limit': limit.toDouble()}); } catch (_) {}
  }

  /// Compare the enabled accessibility services with the baseline right now (also done natively on resume).
  static Future<void> accessibilityCheck() async {
    try { await _ch.invokeMethod('accessibilityCheck'); } catch (_) {}
  }

  /// Whether the accessibility watch is running on this phone. Android runs it on every resume and from the
  /// notification listener with no switch to turn off, so it is on wherever the native side answers at all.
  static Future<bool> accessibilityWatchOn() async {
    try { await _ch.invokeMethod('accessibilityCheck'); return true; } catch (_) { return false; }
  }
}
