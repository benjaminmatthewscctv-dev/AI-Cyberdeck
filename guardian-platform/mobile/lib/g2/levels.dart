// Guardian 2 (CONTRACT-PART4.md): the five approval levels, the heart of the product. One accent colour per
// level, plain words for each, and a parser that accepts whatever the node sends ("auto", "L0", 0, "notify"…).
import 'package:flutter/material.dart';

enum Level {
  auto(0, 'auto', 'Auto', 'Approved quietly', 'Approved silently and counted in the budget.', Icons.check_circle_outline),
  notify(1, 'notify', 'Notify', 'Approved, you are told', 'Approved, and you get a short note: what was spent and what is left.', Icons.notifications_none),
  confirm(2, 'confirm', 'Your OK', 'Waits for your tap', 'Waits for your own tap on this phone, checked with your fingerprint or face.', Icons.fingerprint),
  family(3, 'family', 'Family OK', 'Waits for family', 'Waits for someone in your trusted circle. You cannot approve your own, and a caregiver cannot either.', Icons.diversity_3),
  block(4, 'block', 'Blocked', 'Declined', 'Declined, with the reason and one next step. Hard evidence of a scam, or a category that is off limits.', Icons.block);

  const Level(this.n, this.id, this.short, this.headline, this.text, this.icon);
  final int n; final String id, short, headline, text; final IconData icon;

  String get code => 'L$n';

  /// "auto" / "L0" / 0 / "approve"-ish words. Unknown values give null so the UI can stay neutral.
  static Level? parse(dynamic v) {
    if (v == null) return null;
    if (v is num) return v.toInt() >= 0 && v.toInt() <= 4 ? Level.values[v.toInt()] : null;
    final s = v.toString().trim().toLowerCase();
    for (final l in Level.values) { if (s == l.id || s == 'l${l.n}' || s == '${l.n}') return l; }
    return switch (s) { 'silent' || 'approved' => Level.auto, 'notified' || 'inform' => Level.notify, 'member' || 'self' => Level.confirm,
        'verifier' || 'circle' => Level.family, 'deny' || 'blocked' || 'declined' => Level.block, _ => null };
  }

  /// The accent: a fill for rings, bars and dots.
  Color get accent => switch (this) {
    Level.auto => const Color(0xFF2E9E62), Level.notify => const Color(0xFF0F9C9A), Level.confirm => const Color(0xFFE3A008),
    Level.family => const Color(0xFFEA6A1F), Level.block => const Color(0xFFD23B34) };

  /// The same hue tuned for text on the current surface (amber and orange are too light for text on white).
  Color ink(BuildContext context) {
    final dark = Theme.of(context).brightness == Brightness.dark;
    return switch (this) {
      Level.auto => dark ? const Color(0xFF5BD69A) : const Color(0xFF1E7A4A),
      Level.notify => dark ? const Color(0xFF4FD6D2) : const Color(0xFF0B6F6D),
      Level.confirm => dark ? const Color(0xFFF7C948) : const Color(0xFF8A5A00),
      Level.family => dark ? const Color(0xFFFF9A5C) : const Color(0xFFB4470C),
      Level.block => dark ? const Color(0xFFFF7A72) : const Color(0xFFB3261E) };
  }

  /// A soft tinted surface for a card that carries this level.
  Color wash(BuildContext context) => accent.withValues(alpha: Theme.of(context).brightness == Brightness.dark ? .20 : .12);
}

/// The plain-English texts may be replaced by the node's own (GET /api/f/purchases/levels).
class LevelTexts {
  static final Map<Level, String> _override = {};
  static String of(Level l) => _override[l] ?? l.text;

  /// Accepts {levels: [{id|level, text|description|plain}]} or a map keyed by id.
  static void apply(Map<String, dynamic>? r) {
    if (r == null) return;
    final raw = r['levels'] ?? r['items'] ?? r;
    if (raw is List) {
      for (final e in raw.whereType<Map>()) {
        final l = Level.parse(e['id'] ?? e['level'] ?? e['n']);
        final t = (e['text'] ?? e['plain'] ?? e['description'] ?? '').toString().trim();
        if (l != null && t.isNotEmpty) _override[l] = t;
      }
    } else if (raw is Map) {
      for (final e in raw.entries) {
        final l = Level.parse(e.key);
        final v = e.value;
        final t = (v is Map ? (v['text'] ?? v['plain'] ?? v['description']) : v)?.toString().trim() ?? '';
        if (l != null && t.isNotEmpty) _override[l] = t;
      }
    }
  }
}
