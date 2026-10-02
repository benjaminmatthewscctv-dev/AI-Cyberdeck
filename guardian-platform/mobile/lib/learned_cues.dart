import 'dart:convert';
import 'package:flutter/services.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'api.dart';
import 'cues.dart';

/// Scam phrases learned on the node (tactics training) and approved by a person. Fetched on start and
/// with every update check, cached so listen-along uses them offline too, and merged into the on-phone
/// cue engine. Only the whole-word phrase shape the node builds is accepted: \b word (\W+ word)* \b.
class LearnedCues {
  static const _key = 'learned_cues';
  static final _shape = RegExp(r"^\\b[a-z0-9']+(?:\\W\+[a-z0-9']+)*\\b$");

  static bool validShape(String pattern) => pattern.length <= 300 && _shape.hasMatch(pattern);

  static void apply(List<dynamic> pats) {
    final keys = {for (final s in signals) s.key};
    extraPatterns.clear();
    for (final p in pats) {
      if (p is! Map) continue;
      final sig = p['signal'], pat = p['pattern'];
      if (sig is! String || pat is! String || !keys.contains(sig) || !validShape(pat)) continue;
      try { extraPatterns.putIfAbsent(sig, () => []).add(RegExp(pat, caseSensitive: false)); } catch (_) {}
    }
  }

  static void applyMuted(List<dynamic> phrases) {
    mutedEvidence..clear()..addAll(phrases.whereType<String>().map((p) => p.toLowerCase().trim()).where((p) => p.length >= 2));
    // the notification listener scores messages natively, so it needs the list too
    const MethodChannel('securitycenter/watch').invokeMethod('setMuted', mutedEvidence.toList()).catchError((_) => null);
  }

  static int get active => extraPatterns.values.fold<int>(0, (a, b) => a + b.length);

  static Future<void> loadCached() async {
    final p = await SharedPreferences.getInstance();
    try { apply(jsonDecode(p.getString(_key) ?? '[]') as List); } catch (_) {}
    try { applyMuted(jsonDecode(p.getString('muted_evidence') ?? '[]') as List); } catch (_) {}
  }

  /// Returns how many learned patterns are active after the refresh.
  static Future<int> refresh(Api api) async {
    if (!api.linked) return active;
    try {
      final r = await api.learnedCues();
      final pats = (r['patterns'] as List?) ?? [];
      apply(pats);
      final p = await SharedPreferences.getInstance();
      await p.setString(_key, jsonEncode(pats));
      final muted = (r['muted'] as List?) ?? [];
      applyMuted(muted);
      await p.setString('muted_evidence', jsonEncode(muted));
    } catch (_) { /* keep the cached set */ }
    return active;
  }
}
