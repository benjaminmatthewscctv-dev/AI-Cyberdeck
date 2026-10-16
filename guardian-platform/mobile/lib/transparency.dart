// Part 3 #32: what Guardian did in the last 30 days and what it keeps, from GET /api/f/transparency.
// Every section is optional: a missing key is simply not shown.
import 'package:flutter/material.dart';
import 'api.dart';
import 'theme.dart';

String _s(dynamic v) => (v ?? '').toString().trim();
int _i(dynamic v) => v is num ? v.toInt() : int.tryParse(_s(v)) ?? 0;

/// {"a": 3, "b": 1} or [{"category": "a", "n": 3}] → [(label, count)], biggest first.
List<(String, int)> countsOf(dynamic v) {
  final out = <(String, int)>[];
  if (v is Map) { for (final e in v.entries) { out.add((e.key.toString(), _i(e.value))); } }
  if (v is List) {
    for (final x in v) {
      if (x is Map) {
        final label = _s(x['label'] ?? x['category'] ?? x['kind'] ?? x['name'] ?? x['id']);
        out.add((label, _i(x['n'] ?? x['count'] ?? x['total'] ?? x['value'])));
      }
    }
  }
  out.sort((a, b) => b.$2.compareTo(a.$2));
  return out;
}

/// The retention table: [{store, keeps, days|retention}] or {store: "30 days"} → [(store, what, how long)].
List<(String, String, String)> retentionOf(dynamic v) {
  final out = <(String, String, String)>[];
  if (v is Map) { for (final e in v.entries) { final x = e.value; out.add((e.key.toString(), x is Map ? _s(x['what'] ?? x['keeps']) : '', x is Map ? _s(x['retention'] ?? x['days'] ?? x['for']) : _s(x))); } }
  if (v is List) {
    for (final x in v) {
      if (x is Map) out.add((_s(x['store'] ?? x['name'] ?? x['table']), _s(x['what'] ?? x['keeps'] ?? x['contents']), _s(x['kept_for'] ?? x['retention'] ?? x['for'] ?? (x['days'] != null ? '${x['days']} days' : ''))));
    }
  }
  return out;
}

class TransparencyScreen extends StatefulWidget {
  final Api api;
  const TransparencyScreen({super.key, required this.api});
  @override
  State<TransparencyScreen> createState() => _TransparencyScreenState();
}

class _TransparencyScreenState extends State<TransparencyScreen> {
  Map<String, dynamic>? r; String? err;
  @override
  void initState() { super.initState(); _load(); }
  Future<void> _load() async {
    try { r = await widget.api.transparency(); err = null; } catch (e) { err = e.toString(); }
    if (mounted) setState(() {});
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final blocked = countsOf(r?['blocked'] ?? r?['blocked_by_category']);
    final checks = countsOf(r?['checks'] ?? r?['checks_by_kind']);
    final holds = r?['holds'];
    final alerts = (r?['alerts'] as Map?)?.cast<String, dynamic>() ?? const {};
    final drills = r?['drills'];
    final retention = retentionOf(r?['retention'] ?? r?['stores'] ?? r?['keeps']);
    final days = _i(r?['days']) == 0 ? 30 : _i(r?['days']);
    final plain = ((r?['plain'] as List?) ?? const []).map((e) => e.toString()).where((s) => s.isNotEmpty).toList();
    final top = blocked.isEmpty ? 1 : blocked.first.$2.clamp(1, 1 << 30);
    return Scaffold(
      appBar: AppBar(title: const Text('What Guardian did and keeps')),
      body: RefreshIndicator(onRefresh: _load, child: ListView(padding: const EdgeInsets.fromLTRB(20, 8, 20, 32), children: [
        Panel(child: Text('The last $days days in plain numbers, straight from your node, and a list of exactly what it stores and for how long. '
            'Nothing here is a message, a name or a web address: Guardian keeps kinds and counts, not content.', style: t.bodyLarge)),
        if (err != null) Padding(padding: const EdgeInsets.only(top: 12), child: Text(err!, style: t.bodyMedium?.copyWith(color: Risk.caution))),
        if (r == null && err == null) const Padding(padding: EdgeInsets.all(20), child: LinearProgressIndicator()),
        if (plain.isNotEmpty) ...[
          const SectionHeader('In plain words'),
          Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            for (final p in plain) Padding(padding: const EdgeInsets.only(bottom: 6), child: Text(p, style: t.bodyLarge)),
          ])),
        ],

        if (blocked.isNotEmpty) ...[
          const SectionHeader('Blocked, by kind'),
          Panel(child: Column(children: [for (final b in blocked.take(12)) ShareBar(label: b.$1.replaceAll('_', ' '), value: b.$2, top: top, color: cs.primary)])),
        ],
        if (holds != null) ...[
          const SectionHeader('Held sites decided'),
          Panel(child: holds is Map && holds['decided'] != null && holds['approved'] == null && holds['allowed'] == null
              ? Text('${_i(holds['decided'])} decided by the circle', style: t.bodyLarge)
              : holds is Map
              ? Row(children: [
                  Expanded(child: _Count('Allowed', _i(holds['approved'] ?? holds['allowed']), Risk.ok)),
                  Expanded(child: _Count('Kept blocked', _i(holds['denied'] ?? holds['blocked']), Risk.danger)),
                  Expanded(child: _Count('Expired', _i(holds['expired']), cs.onSurfaceVariant)),
                ])
              : Text('${_i(holds)} decided by the circle', style: t.bodyLarge)),
        ],
        if (alerts.isNotEmpty) ...[
          const SectionHeader('Serious alerts'),
          Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(children: [
              Expanded(child: _Count('Pushed to you', _i(alerts['pushed']), Risk.caution)),
              Expanded(child: _Count('Refuted by the court', _i(alerts['refuted']), cs.onSurfaceVariant)),
              if (alerts['verified'] != null) Expanded(child: _Count('Verified', _i(alerts['verified']), Risk.ok)),
            ]),
            const SizedBox(height: 8),
            Text('A separate judge tries to disprove every serious alert first. Refuted ones never reach a phone; they stay in the ledger as the credibility record.',
                style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
          ])),
        ],
        if (checks.isNotEmpty) ...[
          const SectionHeader('Checks you asked for'),
          Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: Column(children: [
            for (final c in checks) ListTile(dense: true, title: Text(c.$1.replaceAll('_', ' ')), trailing: Text('${c.$2}', style: const TextStyle(fontWeight: FontWeight.w700))),
          ])),
        ],
        if (drills != null) ...[
          const SectionHeader('Drills'),
          Panel(child: drills is Map
              ? Text('${_i(drills['run'] ?? drills['n'] ?? drills['count'])} drill${_i(drills['run'] ?? drills['n'] ?? drills['count']) == 1 ? '' : 's'}'
                  '${drills['passed'] != null ? ', ${_i(drills['passed'])} passed' : ''}'
                  '${drills['family'] != null ? ', ${_i(drills['family'])} family drill${_i(drills['family']) == 1 ? '' : 's'} in person' : ''}.', style: t.bodyLarge)
              : Text('${_i(drills)} drills', style: t.bodyLarge)),
        ],
        if (retention.isNotEmpty) ...[
          const SectionHeader('What is stored, and for how long'),
          Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: Column(children: [
            for (final x in retention) ListTile(
              title: Text(x.$1.replaceAll('_', ' '), style: const TextStyle(fontWeight: FontWeight.w600)),
              subtitle: Text([if (x.$2.isNotEmpty) x.$2, if (x.$3.isNotEmpty) 'Kept for: ${x.$3}'].join('\n')),
              isThreeLine: x.$2.isNotEmpty && x.$3.isNotEmpty),
          ])),
        ],
        if (r != null && blocked.isEmpty && holds == null && alerts.isEmpty && checks.isEmpty && retention.isEmpty)
          Padding(padding: const EdgeInsets.only(top: 16), child: Text('Your node sent no figures yet. Pull down to try again.', style: t.bodyLarge, textAlign: TextAlign.center)),
      ])));
  }
}

class _Count extends StatelessWidget {
  final String label; final int n; final Color color;
  const _Count(this.label, this.n, this.color);
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    return Column(children: [
      Text('$n', style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800, color: color)),
      Text(label, style: t.bodySmall?.copyWith(color: Theme.of(context).colorScheme.onSurfaceVariant), textAlign: TextAlign.center),
    ]);
  }
}
