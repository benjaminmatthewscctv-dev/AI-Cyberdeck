// Guardian 2 — Explore → Manage → "Approvals and limits": the household admin's view of every waiting purchase and
// each member's approval limits. Approving stays on the member's or a verifier's own phone (fingerprint first); the
// admin can decline a waiting request and edit the three thresholds and blocked categories.
import 'package:flutter/material.dart';
import '../admin_api.dart';
import '../assurance.dart';
import 'decision.dart';
import 'levels.dart';
import 'models.dart';
import 'ui.dart';

class HouseholdMoneyScreen extends StatefulWidget {
  final AdminApi admin;
  const HouseholdMoneyScreen({super.key, required this.admin});
  @override
  State<HouseholdMoneyScreen> createState() => _HouseholdMoneyScreenState();
}

class _HouseholdMoneyScreenState extends State<HouseholdMoneyScreen> {
  List<Purchase> pending = [];
  List<Map<String, dynamic>> members = [];
  final policies = <String, Policy>{};
  String? err; bool loaded = false;

  @override
  void initState() { super.initState(); _load(); }

  Future<void> _load() async {
    try { pending = listIn(await widget.admin.purchasesPending(), ['pending', 'requests', 'items']).map(Purchase.fromJson).toList(); err = null; }
    catch (e) { err = e.toString(); }
    try { members = maps((await widget.admin.api.members())['members']).where((m) => str(m['type']) != 'guest').toList(); } catch (_) {}
    for (final m in members) {
      final d = str(m['device']);
      try { policies[d] = Policy.fromJson(await widget.admin.purchasePolicy(d)); } catch (_) { policies[d] = Policy.defaultsFor(str(m['type'])); }
    }
    if (mounted) setState(() => loaded = true);
  }

  Future<void> _decline(Purchase p) async {
    try { await widget.admin.purchaseDecide(p.id, 'decline', note: 'Declined by the household admin'); if (mounted) say(context, 'Declined'); }
    catch (e) { if (mounted) say(context, e.toString()); }
    _load();
  }

  Future<void> _edit(Map<String, dynamic> m) async {
    final d = str(m['device']);
    final p = policies[d] ?? Policy.defaultsFor(str(m['type']));
    final a = TextEditingController(text: '${p.autoUnder}'), c = TextEditingController(text: '${p.confirmOver}'), f = TextEditingController(text: '${p.familyOver}');
    final blocked = {...p.blocked};
    final ok = await showModalBottomSheet<bool>(context: context, isScrollControlled: true, showDragHandle: true, builder: (s) => StatefulBuilder(builder: (s, set) => SafeArea(child: SingleChildScrollView(
      padding: EdgeInsets.fromLTRB(Gap.xl, 0, Gap.xl, Gap.xl + MediaQuery.of(s).viewInsets.bottom), child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Text('Limits for ${str(m['label'] ?? d)}', style: Theme.of(s).textTheme.headlineSmall?.copyWith(fontWeight: FontWeight.w800)),
        const SizedBox(height: Gap.l),
        TextField(controller: a, keyboardType: TextInputType.number, decoration: const InputDecoration(labelText: 'Approved quietly up to', prefixText: '\$ ')),
        const SizedBox(height: Gap.m),
        TextField(controller: c, keyboardType: TextInputType.number, decoration: const InputDecoration(labelText: 'Their own OK over', prefixText: '\$ ')),
        const SizedBox(height: Gap.m),
        TextField(controller: f, keyboardType: TextInputType.number, decoration: const InputDecoration(labelText: 'Family OK over', prefixText: '\$ ')),
        const SizedBox(height: Gap.m),
        Text('Blocked for them', style: Theme.of(s).textTheme.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
        Wrap(spacing: Gap.s, runSpacing: Gap.s, children: [
          for (final e in kCategories.entries) FilterChip(label: Text(e.value.$1), selected: blocked.contains(e.key), onSelected: (v) => set(() => v ? blocked.add(e.key) : blocked.remove(e.key))),
        ]),
        const SizedBox(height: Gap.l),
        FilledButton(onPressed: () => Navigator.pop(s, true), child: const Text('Save limits')),
      ])))));
    if (ok != true) return;
    final np = Policy(autoUnder: num.tryParse(a.text) ?? p.autoUnder, confirmOver: num.tryParse(c.text) ?? p.confirmOver, familyOver: num.tryParse(f.text) ?? p.familyOver,
        blocked: blocked.toList(), allow: p.allow, deny: p.deny, memberType: p.memberType, quietHours: p.quietHours);
    try { await widget.admin.setPurchasePolicy(d, np.toJson()); policies[d] = np; if (mounted) { setState(() {}); say(context, 'Limits saved'); } }
    catch (e) { if (mounted) say(context, e.toString()); }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return Scaffold(appBar: AppBar(title: const Text('Approvals and limits')), body: PageBody(onRefresh: _load, maxWidth: 820, children: [
      if (err != null) Text(err!, style: TextStyle(color: Level.confirm.ink(context))),
      const G2Section('Waiting across the household'),
      if (!loaded) Skeleton.card()
      else if (pending.isEmpty) const G2Card(child: EmptyState(icon: Icons.task_alt, title: 'Nothing is waiting'))
      else for (final p in pending) Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: G2Card(child: Column(children: [
        PurchaseRow(p: p),
        Align(alignment: Alignment.centerRight, child: TextButton.icon(onPressed: () => _decline(p), icon: const Icon(Icons.close), label: const Text('Decline'))),
      ]))),
      const G2Section('Limits per member'),
      for (final m in members) Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: G2Card(onTap: () => _edit(m), child: Row(children: [
        IconTile(Icons.person_outline, color: cs.primary, size: 40), const SizedBox(width: Gap.m),
        Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('${str(m['label'] ?? m['device'])} · ${kMemberTypes[str(m['type'])] ?? 'member'}', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
          Builder(builder: (_) { final p = policies[str(m['device'])]; return Text(p == null ? '' :
              'Quiet ≤ ${moneyShort(p.autoUnder)} · own OK > ${moneyShort(p.confirmOver)} · family > ${moneyShort(p.familyOver)}${p.blocked.isEmpty ? '' : ' · ${p.blocked.length} blocked'}',
              style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)); }),
        ])),
        const Icon(Icons.edit_outlined),
      ]))),
    ]));
  }
}
