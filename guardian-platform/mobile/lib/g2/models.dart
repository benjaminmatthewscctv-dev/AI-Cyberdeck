// Guardian 2 data, read defensively from the node's replies (CONTRACT-PART4.md "Shared shapes"). The server
// modules are built in parallel, so every field is optional here: a missing key is a calm blank, never a crash.
import 'dart:convert';
import 'package:crypto/crypto.dart';
import 'package:flutter/material.dart';
import 'levels.dart';

String str(dynamic v) => (v ?? '').toString().trim();
num? numOf(dynamic v) => v is num ? v : num.tryParse(str(v).replaceAll(RegExp(r'[^0-9.\-]'), ''));
List<Map<String, dynamic>> maps(dynamic v) => ((v is List) ? v : const []).whereType<Map>().map((e) => e.cast<String, dynamic>()).toList();
List<String> strs(dynamic v) => ((v is List) ? v : const []).map((e) => e is Map ? str(e['text'] ?? e['reason'] ?? e['label']) : str(e)).where((s) => s.isNotEmpty).toList();
Map<String, dynamic> mapOf(dynamic v) => v is Map ? v.cast<String, dynamic>() : <String, dynamic>{};

/// The first list found under any of [keys] (the node may name it "pending", "requests" or "items").
List<Map<String, dynamic>> listIn(Map<String, dynamic>? r, List<String> keys) {
  if (r == null) return const [];
  for (final k in keys) { if (r[k] is List) return maps(r[k]); }
  return const [];
}

/// Epoch seconds (or ms, or ISO) to DateTime.
DateTime? whenOf(dynamic v) {
  if (v == null) return null;
  if (v is num) return DateTime.fromMillisecondsSinceEpoch((v > 1e11 ? v : v * 1000).round());
  final n = num.tryParse(v.toString());
  if (n != null) return whenOf(n);
  return DateTime.tryParse(v.toString())?.toLocal();
}

String agoOf(DateTime? d) {
  if (d == null) return '';
  final s = DateTime.now().difference(d).inSeconds;
  if (s < 0) { final m = (-s / 60).ceil(); return m < 90 ? 'in $m min' : 'in ${(m / 60).round()} h'; }
  if (s < 90) return 'just now';
  if (s < 3600) return '${(s / 60).round()} min ago';
  if (s < 86400) return '${(s / 3600).round()} h ago';
  if (s < 86400 * 7) return '${(s / 86400).round()} d ago';
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  return '${months[d.month - 1]} ${d.day}';
}

/// "$1,234.56" ("$1,235" with [cents] false). Currency symbols for the common ones, else the code.
String money(num? v, {String currency = 'USD', bool cents = true}) {
  final x = (v ?? 0).toDouble();
  final neg = x < 0;
  final fixed = x.abs().toStringAsFixed(cents ? 2 : 0);
  final parts = fixed.split('.');
  final whole = parts[0].replaceAllMapped(RegExp(r'\B(?=(\d{3})+(?!\d))'), (_) => ',');
  final sym = switch (currency.toUpperCase()) { 'USD' || 'CAD' || 'AUD' => '\$', 'EUR' => '€', 'GBP' => '£', _ => '${currency.toUpperCase()} ' };
  return '${neg ? '-' : ''}$sym$whole${parts.length > 1 ? '.${parts[1]}' : ''}';
}

/// Whole dollars when the amount is round, cents otherwise.
String moneyShort(num? v, {String currency = 'USD'}) => money(v, currency: currency, cents: (v ?? 0) % 1 != 0);

// ------------------------------------------------------------------ categories
const kCategories = {
  'groceries': ('Groceries', Icons.shopping_basket_outlined), 'dining': ('Dining', Icons.restaurant_outlined),
  'shopping': ('Shopping', Icons.shopping_bag_outlined), 'subscriptions': ('Subscriptions', Icons.autorenew),
  'gifts': ('Gifts', Icons.card_giftcard_outlined), 'travel': ('Travel', Icons.flight_outlined),
  'utilities': ('Utilities', Icons.bolt_outlined), 'health': ('Health', Icons.favorite_outline),
  'entertainment': ('Entertainment', Icons.movie_outlined), 'kids': ('Kids', Icons.child_care_outlined),
  'transport': ('Transport', Icons.directions_car_outlined), 'gift_cards': ('Gift cards', Icons.redeem_outlined),
  'crypto': ('Crypto', Icons.currency_bitcoin), 'money_transfer': ('Money transfer', Icons.swap_horiz),
  'other': ('Other', Icons.category_outlined),
};
/// Categories that are at least "Family OK" by rule (gift cards, crypto, wires).
const kRiskyCategories = {'gift_cards', 'crypto', 'money_transfer'};

String categoryName(String c) => kCategories[c]?.$1 ?? (c.isEmpty ? 'Other' : c.replaceAll('_', ' ')[0].toUpperCase() + c.replaceAll('_', ' ').substring(1));
IconData categoryIcon(String c) => kCategories[c]?.$2 ?? Icons.category_outlined;

// ------------------------------------------------------------------ purchase / decision
/// A purchase request or a Decision (the same reply shape serves both).
class Purchase {
  final String id, merchant, domain, currency, category, status, advice, channel, actorKind, actorName, member, memberLabel, note;
  final num amount;
  final Level? level;
  final List<String> reasons;
  final DateTime? at, expiresAt;
  final Map<String, dynamic> budget, ai;
  final String? approvalToken, decidedBy;
  final Map<String, dynamic> raw;

  Purchase({required this.id, required this.merchant, this.domain = '', required this.amount, this.currency = 'USD', this.category = '', this.status = '',
      this.level, this.reasons = const [], this.advice = '', this.channel = '', this.actorKind = 'human', this.actorName = '', this.member = '',
      this.memberLabel = '', this.note = '', this.at, this.expiresAt, this.budget = const {}, this.ai = const {}, this.approvalToken, this.decidedBy, this.raw = const {}});

  factory Purchase.fromJson(Map<String, dynamic> m) {
    final req = mapOf(m['request']);                                   // a Decision may carry the request it decided
    dynamic f(String k) => m[k] ?? req[k];
    final merch = f('merchant');
    final actor = mapOf(f('actor'));
    final reasons = strs(m['reasons']);
    if (reasons.isEmpty && str(m['reason']).isNotEmpty) reasons.add(str(m['reason']));
    final status = str(m['decision'] ?? m['status'] ?? m['state']).toLowerCase();
    return Purchase(
      id: str(m['request_id'] ?? m['id'] ?? req['id']),
      merchant: merch is Map ? str(merch['name'] ?? merch['domain']) : str(merch ?? m['merchant_name']),
      domain: merch is Map ? str(merch['domain']) : str(m['domain']),
      amount: numOf(f('amount') ?? m['total']) ?? 0,
      currency: str(f('currency')).isEmpty ? 'USD' : str(f('currency')),
      category: str(m['category'] ?? req['category']),
      status: status == 'approve' ? 'approved' : status == 'decline' ? 'declined' : status,
      level: Level.parse(m['level']),
      reasons: reasons,
      advice: str(m['advice'] ?? mapOf(m['ai'])['best_option']),
      channel: str(f('channel')),
      actorKind: str(actor['kind']).isEmpty ? (str(f('channel')) == 'agent' ? 'agent' : 'human') : str(actor['kind']),
      actorName: str(actor['name'] ?? m['agent_name']),
      member: str(f('member')),
      memberLabel: str(m['member_label'] ?? m['member_name'] ?? m['who']),
      note: str(f('note')),
      at: whenOf(m['ts'] ?? m['created_at'] ?? m['created'] ?? m['at']),
      expiresAt: whenOf(m['expires_at']),
      budget: mapOf(m['budget']),
      ai: mapOf(m['ai']),
      approvalToken: str(m['approval_token']).isEmpty ? null : str(m['approval_token']),
      decidedBy: str(m['decided_by']).isEmpty ? null : str(m['decided_by']),
      raw: m,
    );
  }

  bool get pending => status == 'pending' || status == 'waiting' || status == 'open';
  bool get approved => status == 'approved' || status == 'allowed';
  bool get declined => status == 'declined' || status == 'denied' || status == 'blocked' || status == 'expired';
  bool get byAgent => actorKind == 'agent' || channel == 'agent';
  bool get aiRaised => ai['raised_to'] != null && Level.parse(ai['raised_to']) != null;
  String get who => memberLabel.isNotEmpty ? memberLabel : member;

  /// "Waiting for your OK", "Approved", "Blocked"… in plain words.
  String get statusWords {
    if (pending) return level == Level.family ? 'Waiting for family' : 'Waiting for your OK';
    if (status == 'expired') return 'Expired, not paid';
    if (approved) return level == Level.notify ? 'Approved, you were told' : 'Approved';
    if (declined) return level == Level.block ? 'Blocked' : 'Declined';
    return status.isEmpty ? (level?.headline ?? '') : status[0].toUpperCase() + status.substring(1);
  }
}

// ------------------------------------------------------------------ budget
class Envelope {
  final String category, member;
  final num limit, spent, projected;
  final num? remainingRaw;
  final bool rollover, estimated;
  Envelope({required this.category, required this.limit, required this.spent, this.projected = 0, this.remainingRaw, this.rollover = false, this.estimated = false, this.member = ''});
  factory Envelope.fromJson(Map<String, dynamic> m) => Envelope(
      category: str(m['category']).isEmpty ? 'other' : str(m['category']), limit: numOf(m['limit']) ?? 0, spent: numOf(m['spent']) ?? 0,
      projected: numOf(m['projected']) ?? 0, remainingRaw: numOf(m['remaining']), rollover: m['rollover'] == true || (numOf(m['rollover']) ?? 0) > 0,
      estimated: m['estimated'] == true, member: str(m['member']));
  num get remaining => remainingRaw ?? (limit - spent);
  double get ratio => limit <= 0 ? (spent > 0 ? 1.5 : 0) : (spent / limit).toDouble();
  /// The level the budget alone suggests: ≥ 80 % notify, > 100 % your OK (the node adds family for elders and kids).
  Level get hint => ratio > 1 ? Level.confirm : ratio >= .8 ? Level.notify : Level.auto;
}

class Budget {
  final String month;
  final List<Envelope> envelopes;
  final num limit, spent;
  Budget({this.month = '', this.envelopes = const [], this.limit = 0, this.spent = 0});
  factory Budget.fromJson(Map<String, dynamic> m) {
    final env = listIn(m, ['envelopes', 'items']).map(Envelope.fromJson).toList();
    final t = m['total'];
    final lim = t is Map ? numOf(t['limit']) : null, sp = t is Map ? numOf(t['spent']) : numOf(t);
    return Budget(month: str(m['month']), envelopes: env,
        limit: lim ?? env.fold<num>(0, (a, e) => a + e.limit), spent: sp ?? env.fold<num>(0, (a, e) => a + e.spent));
  }
  /// The [n] envelopes nearest (or past) their limit.
  List<Envelope> nearest(int n) => ([...envelopes.where((e) => e.limit > 0)]..sort((a, b) => b.ratio.compareTo(a.ratio))).take(n).toList();
  Envelope? of(String category) { for (final e in envelopes) { if (e.category == category) return e; } return null; }
}

// ------------------------------------------------------------------ cards and agents
class CardInfo {
  final String id, label, last4, network, status, member;
  final Map<String, dynamic> controls;
  CardInfo({required this.id, required this.label, required this.last4, this.network = 'sandbox', this.status = 'active', this.member = '', this.controls = const {}});
  factory CardInfo.fromJson(Map<String, dynamic> m) => CardInfo(id: str(m['id'] ?? m['card_id']), label: str(m['label']).isEmpty ? 'Guardian card' : str(m['label']),
      last4: str(m['last4']).isEmpty ? '0000' : str(m['last4']), network: str(m['network']).isEmpty ? 'sandbox' : str(m['network']),
      status: str(m['status']).isEmpty ? 'active' : str(m['status']), member: str(m['member']), controls: mapOf(m['controls']));
  bool get locked => controls['locked'] == true || status == 'locked' || status == 'frozen';
  num? get perTxnMax => numOf(controls['per_txn_max']);
  num? get monthlyMax => numOf(controls['monthly_max']);
  List<String> get blockMcc => strs(controls['block_mcc']);
  CardInfo copyWith({Map<String, dynamic>? controls, String? status}) =>
      CardInfo(id: id, label: label, last4: last4, network: network, status: status ?? this.status, member: member, controls: controls ?? this.controls);
}

class AgentInfo {
  final String id, name, member;
  final Map<String, dynamic> limits;
  final DateTime? created, lastUsed;
  final num spentToday;
  final bool revoked;
  AgentInfo({required this.id, required this.name, this.member = '', this.limits = const {}, this.created, this.lastUsed, this.spentToday = 0, this.revoked = false});
  factory AgentInfo.fromJson(Map<String, dynamic> m) => AgentInfo(id: str(m['id']), name: str(m['name']).isEmpty ? 'Assistant' : str(m['name']), member: str(m['member']),
      limits: mapOf(m['limits']), created: whenOf(m['created'] ?? m['created_at'] ?? m['ts']), lastUsed: whenOf(m['last_used'] ?? m['last_seen']),
      spentToday: numOf(m['spent_today'] ?? m['today']) ?? 0, revoked: m['revoked'] == true || str(m['status']) == 'revoked');
  num? get perPurchaseMax => numOf(limits['per_purchase_max']);
  num? get dailyMax => numOf(limits['daily_max']);
  List<String> get categories => strs(limits['allowed_categories']);
  List<String> get merchants => strs(limits['allowed_merchants']);
  bool get confirmNew => limits['require_confirm_new_merchant'] != false;
}

// ------------------------------------------------------------------ policy
class Policy {
  final num autoUnder, confirmOver, familyOver;
  final List<String> blocked, allow, deny;
  final String memberType;
  final List<int>? quietHours;
  const Policy({this.autoUnder = 100, this.confirmOver = 500, this.familyOver = 2500, this.blocked = const [], this.allow = const [], this.deny = const [],
      this.memberType = '', this.quietHours});

  /// The contract's defaults by member type (auto_under / confirm_over / family_over, USD).
  static Policy defaultsFor(String type) => switch (type) {
    'elder' => const Policy(autoUnder: 25, confirmOver: 100, familyOver: 500, memberType: 'elder'),
    'teen' => const Policy(autoUnder: 20, confirmOver: 50, familyOver: 150, memberType: 'teen'),
    'child' => const Policy(autoUnder: 0, confirmOver: 10, familyOver: 25, memberType: 'child'),
    'caregiver' => const Policy(autoUnder: 25, confirmOver: 75, familyOver: 250, memberType: 'caregiver'),
    _ => Policy(memberType: type.isEmpty ? 'adult' : type),
  };

  factory Policy.fromJson(Map<String, dynamic> m) {
    final p = m['policy'] is Map ? mapOf(m['policy']) : m;
    final d = defaultsFor(str(p['member_type'] ?? m['member_type'] ?? p['type']));
    final q = p['quiet_hours'];
    return Policy(autoUnder: numOf(p['auto_under']) ?? d.autoUnder, confirmOver: numOf(p['confirm_over']) ?? d.confirmOver,
        familyOver: numOf(p['family_over']) ?? d.familyOver, blocked: strs(p['blocked_categories']), allow: strs(p['allow_merchants']),
        deny: strs(p['deny_merchants']), memberType: d.memberType, quietHours: q is List && q.length == 2 ? [for (final x in q) (numOf(x) ?? 0).toInt()] : null);
  }

  Map<String, dynamic> toJson() => {'auto_under': autoUnder, 'confirm_over': confirmOver, 'family_over': familyOver, 'blocked_categories': blocked,
      'allow_merchants': allow, 'deny_merchants': deny, if (quietHours != null) 'quiet_hours': quietHours};

  /// The level the rules alone give an amount (the explainer's slider). Category and agent floors as in the contract;
  /// the real decision also weighs the budget, the merchant, risk signals and the AI, which can only raise it.
  Level levelFor(num amount, {String category = '', bool agent = false, bool newMerchant = false}) {
    if (blocked.contains(category)) return Level.block;
    var l = amount <= autoUnder ? Level.auto : amount <= confirmOver ? Level.notify : amount <= familyOver ? Level.confirm : Level.family;
    Level up(Level a, Level b) => a.n >= b.n ? a : b;
    if (kRiskyCategories.contains(category)) l = up(l, agent ? Level.block : Level.family);
    if (memberType == 'child' && amount > 0) l = up(l, Level.confirm);
    if (agent) { l = up(l, Level.notify); if (newMerchant) l = up(l, Level.confirm); }
    return l;
  }
}

// ------------------------------------------------------------------ cart hash (matches the server)
/// sha256 hex of the canonical cart JSON: {"currency","items":[sorted by name: {name, qty, price}],"merchant","total"},
/// keys sorted, no spaces, amounts as 2-decimal strings, non-ASCII escaped the way Python's json.dumps does.
String cartHash({required String merchant, required List<({String name, int qty, num price})> items, required num total, String currency = 'USD'}) {
  final sorted = [...items]..sort((a, b) => a.name.compareTo(b.name));
  final body = {
    'currency': currency,
    'items': [for (final i in sorted) {'name': i.name, 'price': i.price.toStringAsFixed(2), 'qty': i.qty}],
    'merchant': merchant.toLowerCase(),
    'total': total.toStringAsFixed(2),
  };
  return sha256.convert(utf8.encode(canonicalJson(body))).toString();
}

/// Python `json.dumps(v, sort_keys=True, separators=(",", ":"))` (ensure_ascii on).
String canonicalJson(dynamic v) {
  if (v is Map) {
    final keys = v.keys.map((k) => k.toString()).toList()..sort();
    return '{${keys.map((k) => '${_pyStr(k)}:${canonicalJson(v[k])}').join(',')}}';
  }
  if (v is List) return '[${v.map(canonicalJson).join(',')}]';
  if (v is String) return _pyStr(v);
  if (v == null) return 'null';
  if (v is bool) return v ? 'true' : 'false';
  return v.toString();
}

String _pyStr(String s) {
  final b = StringBuffer('"');
  for (final r in s.codeUnits) {
    if (r == 0x22) { b.write(r'\"'); } else if (r == 0x5C) { b.write(r'\\'); }
    else if (r == 0x0A) { b.write(r'\n'); } else if (r == 0x0D) { b.write(r'\r'); } else if (r == 0x09) { b.write(r'\t'); }
    else if (r == 0x08) { b.write(r'\b'); } else if (r == 0x0C) { b.write(r'\f'); }
    else if (r < 0x20 || r > 0x7F) { b.write('\\u${r.toRadixString(16).padLeft(4, '0')}'); }
    else { b.writeCharCode(r); }
  }
  b.write('"');
  return b.toString();
}

/// [money] under another name, for widgets that have a field called `money` (the MoneyModel).
String fmtMoney(num? v, {String currency = 'USD', bool cents = true}) => money(v, currency: currency, cents: cents);
