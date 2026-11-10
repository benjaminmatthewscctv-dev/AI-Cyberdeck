// Guardian 2: everything the Today, Money and Family tabs show about approvals, budget, cards and assistants,
// fetched together and kept fresh. Each piece is fetched on its own so one missing server module (they are built in
// parallel) leaves only its own section empty.
import 'package:flutter/material.dart';
import '../api.dart';
import 'levels.dart';
import 'models.dart';
import 'ui.dart' show plainError;
import 'unlock.dart';

class MoneyModel extends ChangeNotifier {
  final Api api;
  MoneyModel(this.api);

  /// Build 17: whether this app posts the Approve / Decline notifications. Guardian Money always does; Security Center
  /// only while Guardian Money is not on the phone, so a purchase is never notified twice and never missed.
  static bool postNotifications = true;
  /// Part 10: false in Security Center when the household does not run the Money app (GuardianApps.has): nothing
  /// about purchases is fetched or shown there.
  static bool enabled = true;

  List<Purchase> pending = [], history = [];
  Budget? budget;
  List<CardInfo> cards = [];
  List<AgentInfo> agents = [];
  Policy? policy;
  /// The advisor's one-line briefing and the rest of its weekly notes.
  String? briefing;
  List<String> insights = [];
  bool loading = false, loaded = false;
  String? error;
  DateTime? updated;
  /// Which sections the node answered at all (a 404 means that module is not on the node yet).
  final Set<String> available = {};
  bool _levelsFetched = false;

  /// L2 requests for this phone's own tap, and L3 requests waiting for this phone as a verifier.
  List<Purchase> get mine => pending.where((p) => p.level != Level.family).toList();
  List<Purchase> get forFamily => pending.where((p) => p.level == Level.family).toList();

  /// Post the Approve / Decline notification for everything waiting (each request once), when this app is the one
  /// that posts them. Also called the moment this app takes over, without waiting for the next refresh.
  void notifyPending() {
    if (postNotifications && enabled) { for (final p in pending) { PurchaseAlerts.notify(p); } }
  }

  Future<void> refresh() async {
    if (!api.linked || loading || !enabled) return;
    loading = true;
    notifyListeners();
    final errors = <String>[];
    Future<void> part(String name, Future<void> Function() f) async {
      try { await f(); available.add(name); } catch (e) { errors.add(plainError(e)); }
    }
    await Future.wait([
      part('pending', () async => pending = listIn(await api.purchasesPending(), ['pending', 'requests', 'items']).map(Purchase.fromJson).where((p) => p.id.isNotEmpty).toList()),
      part('history', () async {
        history = listIn(await api.purchases(days: 30, limit: 100), ['purchases', 'requests', 'items', 'history']).map(Purchase.fromJson).toList()
          ..sort((a, b) => (b.at ?? DateTime(0)).compareTo(a.at ?? DateTime(0)));
      }),
      part('budget', () async => budget = Budget.fromJson(await api.budget())),
      part('cards', () async => cards = listIn(await api.cards(), ['cards', 'items']).map(CardInfo.fromJson).where((c) => c.id.isNotEmpty).toList()),
      part('agents', () async => agents = listIn(await api.agents(), ['agents', 'items']).map(AgentInfo.fromJson).where((a) => !a.revoked).toList()),
      part('policy', () async => policy = Policy.fromJson(await api.purchasePolicy())),
      part('insights', () async => _readInsights(await api.advisorInsights())),
      if (!_levelsFetched) part('levels', () async { LevelTexts.apply(await api.purchaseLevels()); _levelsFetched = true; }),
    ]);
    if (briefing == null) { try { _readInsights(await api.budgetInsights()); } catch (_) {} }
    error = available.isEmpty && errors.isNotEmpty ? errors.first : null;
    loading = false; loaded = true; updated = DateTime.now();
    notifyListeners();
    notifyPending();
  }

  void _readInsights(Map<String, dynamic> r) {
    String pick(Map<String, dynamic> m) => str(m['briefing'] ?? m['headline'] ?? m['one_liner'] ?? m['summary'] ?? m['text'] ?? m['title']);
    final b = pick(r);
    final items = r['lines'] ?? r['insights'] ?? r['items'] ?? r['notes'];
    final list = items is List ? items.map((e) => e is Map ? pick(e.cast<String, dynamic>()) : str(e)).where((s) => s.isNotEmpty).toList() : <String>[];
    if (b.isNotEmpty) { briefing = b; } else if (list.isNotEmpty) { briefing = list.first; }
    if (list.isNotEmpty) insights = list.where((s) => s != briefing).toList();
  }

  /// The advisor's words for a request (GET /api/f/advisor/advice/{id}), fetched once per request; null when there are none.
  final Map<String, Map<String, dynamic>?> _advice = {};
  Map<String, dynamic>? adviceFor(String id) => _advice[id];
  Future<Map<String, dynamic>?> loadAdvice(String id) async {
    if (id.isEmpty) return null;
    if (_advice.containsKey(id)) return _advice[id];
    _advice[id] = null;
    try {
      final r = await api.advisorAdvice(id);
      if (str(r['explanation']).isNotEmpty || str(r['best_option']).isNotEmpty) { _advice[id] = r; notifyListeners(); }
    } catch (_) { /* the rules' own reasons stay on screen */ }
    return _advice[id];
  }

  Purchase? byId(String id) {
    for (final p in pending) { if (p.id == id) return p; }
    for (final p in history) { if (p.id == id) return p; }
    return null;
  }

  /// Approve (after the fingerprint / face check) or decline a waiting request. Returns a plain message.
  Future<String?> decide(BuildContext context, Purchase p, bool approve, {String? note}) async {
    if (approve) {
      final ok = await Unlock.instance.confirm(context, 'Approve ${money(p.amount, currency: p.currency)} at ${p.merchant.isEmpty ? 'this shop' : p.merchant}');
      if (!ok) return 'Not approved. Nothing was paid.';
    }
    try {
      final r = await api.purchaseDecide(p.id, approve ? 'approve' : 'decline', note: note);
      pending.removeWhere((x) => x.id == p.id);
      notifyListeners();
      PurchaseAlerts.cancel(p.id);
      refresh();
      final m = str(r['message']);
      return m.isNotEmpty ? m : approve ? 'Approved. Guardian will let this purchase through.' : 'Declined. Nothing was paid.';
    } catch (e) { return plainError(e); }
  }

  void clear() { pending = []; history = []; budget = null; cards = []; agents = []; policy = null; briefing = null; insights = []; available.clear(); loaded = false; notifyListeners(); }
}
