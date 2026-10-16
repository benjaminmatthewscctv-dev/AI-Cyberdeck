// Part 3 #1/#3/#4, phone side of "Money":
//   • MoneyScreen — Protect → Money: how bank and payment alerts are watched (nothing but amount buckets
//     leave the phone), the crypto-ATM warning, and the list of people allowed near the money (#4).
// Adding an authorised person tells every verifier; the node keeps the list.
import 'package:flutter/material.dart';
import 'api.dart';
import 'theme.dart';

const kAuthorisedRoles = {'poa': 'Power of attorney', 'joint': 'Joint account holder', 'caregiver_card': 'Carries a caregiver card'};

class MoneyScreen extends StatefulWidget {
  final Api api;
  /// A caregiver's phone may read the list but not add to it (#23).
  final bool canAdd;
  const MoneyScreen({super.key, required this.api, this.canAdd = true});
  @override
  State<MoneyScreen> createState() => _MoneyScreenState();
}

class _MoneyScreenState extends State<MoneyScreen> {
  List<Map<String, dynamic>> people = [];
  Map<String, dynamic>? templates;
  String? err; bool loaded = false;

  @override
  void initState() { super.initState(); _load(); }

  Future<void> _load() async {
    try {
      final r = await widget.api.moneyAuthorised();
      final list = r['authorised'] ?? r['people'] ?? r['items'] ?? const [];
      people = (list is List ? list : const []).whereType<Map>().map((e) => e.cast<String, dynamic>()).toList();
      err = null;
    } catch (e) { err = e.toString(); }
    try { templates = await widget.api.moneyTemplates(); } catch (_) {}
    if (mounted) setState(() => loaded = true);
  }

  Future<void> _add() async {
    final name = TextEditingController();
    var role = 'poa';
    final go = await showDialog<bool>(context: context, builder: (d) => StatefulBuilder(builder: (d, set) => AlertDialog(
      title: const Text('Add a person allowed near the money'),
      content: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
        const Text('Everyone in the circle is told when someone is added here, so nobody can be slipped onto an account quietly.'),
        const SizedBox(height: 12),
        TextField(controller: name, maxLength: 60, autofocus: true, textCapitalization: TextCapitalization.words, decoration: const InputDecoration(labelText: 'Their name')),
        DropdownButtonFormField<String>(initialValue: role, isExpanded: true, decoration: const InputDecoration(labelText: 'How they are allowed'),
            items: [for (final e in kAuthorisedRoles.entries) DropdownMenuItem(value: e.key, child: Text(e.value))],
            onChanged: (v) => set(() => role = v ?? role)),
      ]),
      actions: [TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')),
                FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Add and tell the circle'))])));
    if (go != true || name.text.trim().isEmpty || !mounted) return;
    try { await widget.api.addAuthorised(name.text.trim(), role); await _load(); }
    catch (e) { if (mounted) setState(() => err = e.toString()); }
  }

  Future<void> _remove(Map<String, dynamic> p) async {
    final ok = await showDialog<bool>(context: context, builder: (d) => AlertDialog(
      title: Text('Remove ${p['name']}?'),
      content: const Text('They will no longer be listed as allowed near the money.'),
      actions: [TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')), FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Remove'))]));
    if (ok != true || !mounted) return;
    try { await widget.api.deleteAuthorised(p['id']); await _load(); } catch (e) { if (mounted) setState(() => err = e.toString()); }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final apps = _templateNames(templates);
    final operators = ((templates?['atm_operators'] as List?) ?? const []).map((e) => e is Map ? (e['name'] ?? '').toString() : e.toString()).where((s) => s.isNotEmpty).toList();
    return Scaffold(
      appBar: AppBar(title: const Text('Money')),
      body: RefreshIndicator(onRefresh: _load, child: ListView(padding: const EdgeInsets.fromLTRB(20, 8, 20, 32), children: [
        Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [Icon(Icons.account_balance_outlined, color: cs.primary), const SizedBox(width: 12),
            Expanded(child: Text('Bank and payment alerts', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700)))]),
          const SizedBox(height: 8),
          Text('With Connected apps on, this phone reads the alerts your bank, Zelle, Venmo, Cash App or PayPal app shows: '
              '"you sent money to a new person", a large transfer, a gift card bought at a store. Only the kind of event and a rough '
              'amount range reach your node, never the person\'s name or any account number. Money leaving to someone new right after '
              'a scam warning is what the circle is told about.', style: t.bodyMedium),
          if (apps.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 8), child: Text('Watched when installed: ${apps.join(', ')}.', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
        ])),
        const SizedBox(height: 10),
        Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [Icon(Icons.currency_bitcoin, color: cs.primary), const SizedBox(width: 12),
            Expanded(child: Text('Crypto ATMs', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700)))]),
          const SizedBox(height: 8),
          Text('Scammers send people to a Bitcoin machine while keeping them on the phone. Turn on "Warn me near crypto ATMs" in '
              'Settings and this phone warns you (and pauses payments for a day) if you are standing at one during a call.'
              '${operators.isNotEmpty ? ' Known operators: ${operators.join(', ')}.' : ''}', style: t.bodyMedium),
        ])),

        SectionHeader('People allowed near the money', action: widget.canAdd ? 'Add' : null, onAction: _add),
        if (err != null) Padding(padding: const EdgeInsets.only(bottom: 10), child: Text(err!, style: t.bodyMedium?.copyWith(color: Risk.caution))),
        Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: Column(children: [
          if (loaded && people.isEmpty) Padding(padding: const EdgeInsets.all(14), child: Text(
              'Nobody is listed yet. A power of attorney, a joint account holder or someone carrying a caregiver card belongs here, '
              'so the whole circle knows who is allowed and notices anyone who is not.', style: t.bodyLarge)),
          for (final p in people) ListTile(
            leading: CircleAvatar(backgroundColor: cs.primaryContainer, child: Icon(Icons.person_outline, color: cs.onPrimaryContainer)),
            title: Text((p['name'] ?? '').toString(), style: const TextStyle(fontWeight: FontWeight.w600)),
            subtitle: Text([(p['role_text'] ?? kAuthorisedRoles[(p['role'] ?? '').toString()] ?? p['role'] ?? '').toString(),
                if ((p['added_by'] ?? '').toString().isNotEmpty) 'added by ${p['added_by']}',
                if (p['ts'] is num || p['added'] is num) 'added ${timeAgo((p['ts'] ?? p['added']) as num)}'].where((s) => s.isNotEmpty).join(' · ')),
            trailing: widget.canAdd ? IconButton(icon: const Icon(Icons.person_remove_outlined), tooltip: 'Remove', onPressed: () => _remove(p)) : null),
        ])),
        if (!widget.canAdd) Padding(padding: const EdgeInsets.only(top: 10), child: Text('A caregiver can see this list but not change it; the family does that.',
            style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
      ])));
  }

  /// App names from the templates reply, whichever shape it takes (a map by package or a list of entries).
  static List<String> _templateNames(Map<String, dynamic>? tpl) {
    final raw = tpl?['templates'] ?? tpl?['apps'] ?? tpl?['packages'];
    final out = <String>[];
    if (raw is Map) { for (final e in raw.entries) { final v = e.value; out.add(v is Map && (v['name'] ?? v['app'] ?? v['label']) != null ? (v['name'] ?? v['app'] ?? v['label']).toString() : e.key.toString()); } }
    if (raw is List) { for (final v in raw) { if (v is Map) out.add((v['name'] ?? v['app'] ?? v['label'] ?? v['package'] ?? '').toString()); } }
    return out.where((s) => s.isNotEmpty).toList();
  }
}
