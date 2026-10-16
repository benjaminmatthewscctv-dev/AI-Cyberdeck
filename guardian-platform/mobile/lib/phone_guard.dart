// Thin wrappers around the Android side of areas 3, 4 and 5 (SimCanary.kt, AccessibilityWatch.kt, the
// child-phone mirror in MessageWatch.kt) and the Part 3 watchers (CryptoAtm.kt, InstallGuard.kt, the kids
// pattern mirror, the voicemail player). Everything goes over the existing "securitycenter/watch" channel.
import 'dart:convert';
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

  /// Part 3 #25: the parent's consent and the node's pattern list, mirrored so MessageWatch scans only when allowed.
  /// [patterns] is the reply of GET /api/f/kids/patterns, handed over whole; the Kotlin side reads it defensively.
  static Future<void> setKidPatterns(bool consent, Map<String, dynamic>? patterns) async {
    try { await _ch.invokeMethod('setKidPatterns', {'on': consent, 'patterns': patterns == null ? '' : jsonEncode(patterns)}); } catch (_) {}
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

  // ---- Part 3 #3: "Warn me near crypto ATMs" (coarse location, checked only while a call is active)
  static Future<({bool on, bool permitted})> atmStatus() async {
    try {
      final r = (await _ch.invokeMethod<Map>('atmWatchStatus')) ?? {};
      return (on: r['on'] == true, permitted: r['permitted'] == true);
    } catch (_) { return (on: false, permitted: false); }
  }

  static Future<bool> setAtmWatch(bool on) async {
    if (on) {
      final p = await Permission.locationWhenInUse.request();
      if (!p.isGranted) { if (p.isPermanentlyDenied) openAppSettings(); return false; }
    }
    try { await _ch.invokeMethod('atmWatch', {'on': on}); } catch (_) { return false; }
    return on;
  }

  /// The node's money templates (GET /api/f/money/templates) cached for MessageWatch; bundled defaults apply without it.
  static Future<void> setMoneyTemplates(Map<String, dynamic> templates) async {
    try { await _ch.invokeMethod('setMoneyTemplates', {'json': jsonEncode(templates)}); } catch (_) {}
  }

  // ---- Part 3 #11: app-install guard
  static Future<bool> installGuardOn() async {
    try { return await _ch.invokeMethod<bool>('installGuard') ?? true; } catch (_) { return false; }
  }
  static Future<void> setInstallGuard(bool on) async {
    try { await _ch.invokeMethod('setInstallGuard', {'on': on}); } catch (_) {}
  }
  /// Verdict cards the guard queued while the app was closed (each: id, package, label, verdict, advice, findings).
  static Future<List<Map<String, dynamic>>> drainInstalls() async {
    try {
      final raw = await _ch.invokeMethod<String>('drainInstalls') ?? '[]';
      return (jsonDecode(raw) as List).whereType<Map>().map((e) => e.cast<String, dynamic>()).toList();
    } catch (_) { return []; }
  }
  /// Delete: Android's own uninstall screen for that package (the person confirms there).
  static Future<void> uninstall(String package) async {
    try { await _ch.invokeMethod('uninstall', {'pkg': package}); } catch (_) {}
  }
  static Future<void> openAppInfo(String package) async {
    try { await _ch.invokeMethod('appInfo', {'pkg': package}); } catch (_) {}
  }

  // ---- Part 3 #9: play a shared voicemail through the loudspeaker for the listen-along recogniser
  static Future<bool> playAudio(String path) async {
    try { return await _ch.invokeMethod<bool>('playAudio', {'path': path}) ?? false; } catch (_) { return false; }
  }
  static Future<void> stopAudio() async {
    try { await _ch.invokeMethod('stopAudio'); } catch (_) {}
  }
}
