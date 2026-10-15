// Area 6: letters, bills and the people you pay.
//   • Known payees   — the names, numbers and account endings you already have on file, and "Is this payee new?"
//   • Checks I mailed — a log of mailed checks with an "It cleared for…" prompt (a washed check clears for more)
//   • Tax season      — a short checklist card while the node says it is January–April
import 'package:flutter/material.dart';
import 'api.dart';
import 'theme.dart';

List<Map<String, dynamic>> _items(Map<String, dynamic> r, List<String> keys) {
  for (final k in keys) { final v = r[k]; if (v is List) return v.whereType<Map>().map((e) => e.cast<String, dynamic>()).toList(); }
  return const [];
}

String _s(dynamic v) => (v ?? '').toString().trim();

Future<Map<String, String>?> _form(BuildContext context, String title, List<(String key, String label, TextInputType? type)> fields,
    {String ok = 'Save', Map<String, String> initial = const {}}) async {
  final cs = {for (final f in fields) f.$1: TextEditingController(text: initial[f.$1] ?? '')};
  final go = await showDialog<bool>(context: context, builder: (d) => AlertDialog(
    title: Text(title),
    content: SingleChildScrollView(child: Column(mainAxisSize: MainAxisSize.min, children: [
      for (final f in fields) Padding(padding: const EdgeInsets.only(bottom: 10), child: TextField(controller: cs[f.$1], keyboardType: f.$3,
          autofocus: f == fields.first, textCapitalization: f.$3 == null ? TextCapitalization.words : TextCapitalization.none,
          decoration: InputDecoration(labelText: f.$2))),
    ])),
    actions: [TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')),
              FilledButton(onPressed: () => Navigator.pop(d, true), child: Text(ok))]));
  if (go != true) return null;
  return {for (final e in cs.entries) e.key: e.value.text.trim()};
}

// --------------------------------------------------------------------- known payees
class PayeesScreen extends StatefulWidget {
  final Api api;
  const PayeesScreen({super.key, required this.api});
  @override
  State<PayeesScreen> createState() => _PayeesScreenState();
}

class _PayeesScreenState extends State<PayeesScreen> {
  List<Map<String, dynamic>> payees = [];
  String? err; bool loaded = false;
  Map<String, dynamic>? verdict;

  @override
  void initState() { super.initState(); _load(); }

  Future<void> _load() async {
    try { payees = _items(await widget.api.payees(), ['payees', 'items']); err = null; }
    catch (e) { err = e.toString(); }
    if (mounted) setState(() => loaded = true);
  }

  Future<void> _add() async {
    final f = await _form(context, 'Add a payee', [('name', 'Who you pay (bank, utility, landlord…)', null), ('phone', 'Their phone number you have on file', TextInputType.phone),
        ('last4', 'Last 4 digits of the account you pay to', TextInputType.number), ('note', 'A note (optional)', TextInputType.text)], ok: 'Add');
    if (f == null || f['name']!.isEmpty) return;
    try { await widget.api.addPayee(f['name']!, phone: f['phone']!, last4: f['last4']!, note: f['note']!); await _load(); }
    catch (e) { if (mounted) setState(() => err = e.toString()); }
  }

  Future<void> _delete(Map<String, dynamic> p) async {
    final ok = await showDialog<bool>(context: context, builder: (d) => AlertDialog(title: Text('Remove ${_s(p['name'])}?'),
        content: const Text('You can add them again any time.'),
        actions: [TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Keep')), FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Remove'))]));
    if (ok != true) return;
    try { await widget.api.deletePayee(p['id']); await _load(); } catch (e) { if (mounted) setState(() => err = e.toString()); }
  }

  /// "New account number", "our phone number changed", "pay your mortgage here now": check it against the file first.
  Future<void> _verify() async {
    final f = await _form(context, 'Is this payee new?', [('name', 'The name on the letter or email', null), ('phone', 'The phone number it gives', TextInputType.phone),
        ('last4', 'Last 4 digits of the account it asks you to pay', TextInputType.number)], ok: 'Check');
    if (f == null || f['name']!.isEmpty) return;
    setState(() => verdict = null);
    try { verdict = await widget.api.verifyPayee(f['name']!, phone: f['phone']!, last4: f['last4']!); err = null; }
    catch (e) { err = e.toString(); }
    if (mounted) setState(() {});
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final v = verdict;
    final known = v?['known'] == true;
    final changed = ((v?['changed'] as List?) ?? const []).map((e) => e.toString()).toList();
    final vColor = v == null ? Risk.ok : changed.isNotEmpty ? Risk.danger : known ? Risk.ok : Risk.caution;
    return Scaffold(
      appBar: AppBar(title: const Text('Known payees')),
      body: RefreshIndicator(onRefresh: _load, child: ListView(padding: const EdgeInsets.fromLTRB(20, 8, 20, 32), children: [
        Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('Scammers send letters and emails saying "we moved, pay here now" or "our number changed". '
              'Keep the real details of the people you pay here, and check any change against them before you send a cent.', style: t.bodyLarge),
          const SizedBox(height: 14),
          SizedBox(width: double.infinity, child: FilledButton.icon(onPressed: _verify, icon: const Icon(Icons.help_outline), label: const Text('Is this payee new?'))),
        ])),
        if (v != null) Padding(padding: const EdgeInsets.only(top: 12), child: Panel(color: vColor.withValues(alpha: .13), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Icon(changed.isNotEmpty ? Icons.dangerous_outlined : known ? Icons.check_circle_outline : Icons.warning_amber_rounded, color: vColor, size: 30),
            const SizedBox(width: 12),
            Expanded(child: Text(changed.isNotEmpty ? 'The ${changed.join(' and ').replaceAll('_', ' ')} is different from your file'
                : known ? 'You already pay them, and nothing changed' : 'You have never paid this payee before',
                style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800, color: vColor))),
          ]),
          if (_s(v['advice']).isNotEmpty) Padding(padding: const EdgeInsets.only(top: 10), child: Text(_s(v['advice']), style: t.bodyLarge)),
          if (changed.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 8), child: Text(
              'Do not use the number or account in the letter. Call the number you already have on file and ask.', style: t.bodyLarge?.copyWith(fontWeight: FontWeight.w600))),
        ]))),
        if (err != null) Padding(padding: const EdgeInsets.only(top: 12), child: Text(err!, style: t.bodyLarge?.copyWith(color: Risk.caution))),
        SectionHeader('On file', action: 'Add', onAction: _add),
        if (loaded && payees.isEmpty) Padding(padding: const EdgeInsets.symmetric(vertical: 16), child: Text(
            'Nobody on file yet. Add the bank, utility, landlord or servicer you pay, with the phone number you already use for them.', style: t.bodyLarge, textAlign: TextAlign.center)),
        for (final p in payees) Padding(padding: const EdgeInsets.only(bottom: 10), child: Panel(padding: const EdgeInsets.fromLTRB(18, 10, 6, 10), child: Row(children: [
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(_s(p['name']), style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700)),
            Text([if (_s(p['phone']).isNotEmpty) 'Phone ${_s(p['phone'])}', if (_s(p['account_last4']).isNotEmpty) 'Account ending ${_s(p['account_last4'])}',
                  if (_s(p['note']).isNotEmpty) _s(p['note'])].join(' · '), style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
          ])),
          IconButton(icon: const Icon(Icons.delete_outline), tooltip: 'Remove', onPressed: () => _delete(p)),
        ]))),
      ])));
  }
}

// --------------------------------------------------------------------- checks I mailed
class ChecksScreen extends StatefulWidget {
  final Api api;
  const ChecksScreen({super.key, required this.api});
  @override
  State<ChecksScreen> createState() => _ChecksScreenState();
}

class _ChecksScreenState extends State<ChecksScreen> {
  List<Map<String, dynamic>> checks = [];
  String reminder = ''; String? err; bool loaded = false;

  @override
  void initState() { super.initState(); _load(); }

  Future<void> _load() async {
    try {
      final r = await widget.api.checks();
      checks = _items(r, ['checks', 'items']);
      reminder = _s(r['reminder'] ?? r['tip'] ?? r['advice']);
      err = null;
    } catch (e) { err = e.toString(); }
    if (mounted) setState(() => loaded = true);
  }

  Future<void> _add() async {
    final today = DateTime.now();
    final f = await _form(context, 'A check I mailed', [('payee', 'Who it is made out to', null), ('amount', 'Amount (\$)', const TextInputType.numberWithOptions(decimal: true)),
        ('date', 'Date mailed', TextInputType.datetime)], ok: 'Add',
        initial: {'date': '${today.year}-${today.month.toString().padLeft(2, '0')}-${today.day.toString().padLeft(2, '0')}'});
    if (f == null || f['payee']!.isEmpty || f['amount']!.isEmpty) return;
    try { await widget.api.addCheck(f['payee']!, f['amount']!, date: f['date']!); await _load(); }
    catch (e) { if (mounted) setState(() => err = e.toString()); }
  }

  Future<void> _cleared(Map<String, dynamic> c) async {
    final f = await _form(context, 'It cleared for…', [('amount', 'The amount your bank shows (\$)', const TextInputType.numberWithOptions(decimal: true))],
        ok: 'Record', initial: {'amount': _s(c['amount'])});
    if (f == null || f['amount']!.isEmpty) return;
    try {
      final r = await widget.api.checkCleared(c['id'], f['amount']!);
      await _load();
      final mismatch = r['mismatch'] == true || r['flag'] == true;
      final msg = _s(r['message'] ?? r['advice']);
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(SnackBar(duration: const Duration(seconds: 8),
            content: Text(msg.isNotEmpty ? msg : mismatch ? 'That is not the amount you wrote. Call your bank today and ask them to stop payment.' : 'Recorded. The amounts match.')));
      }
    } catch (e) { if (mounted) setState(() => err = e.toString()); }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return Scaffold(
      appBar: AppBar(title: const Text('Checks I mailed')),
      body: RefreshIndicator(onRefresh: _load, child: ListView(padding: const EdgeInsets.fromLTRB(20, 8, 20, 32), children: [
        Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('Thieves fish checks out of mailboxes, wash off the ink and write in a new name and amount. '
              'Note each check here; when it clears, compare the amount.', style: t.bodyLarge),
          if (reminder.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 10), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Icon(Icons.edit_outlined, color: cs.primary), const SizedBox(width: 10),
            Expanded(child: Text(reminder, style: t.bodyMedium)),
          ])),
          const SizedBox(height: 14),
          SizedBox(width: double.infinity, child: FilledButton.icon(onPressed: _add, icon: const Icon(Icons.add), label: const Text('I mailed a check'))),
        ])),
        if (err != null) Padding(padding: const EdgeInsets.only(top: 12), child: Text(err!, style: t.bodyLarge?.copyWith(color: Risk.caution))),
        const SectionHeader('Checks'),
        if (loaded && checks.isEmpty) Padding(padding: const EdgeInsets.symmetric(vertical: 16), child: Text('No checks logged yet.', style: t.bodyLarge, textAlign: TextAlign.center)),
        for (final c in checks) Padding(padding: const EdgeInsets.only(bottom: 10), child: _CheckRow(c: c, onCleared: () => _cleared(c))),
      ])));
  }
}

class _CheckRow extends StatelessWidget {
  final Map<String, dynamic> c; final VoidCallback onCleared;
  const _CheckRow({required this.c, required this.onCleared});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final cleared = _s(c['cleared_amount'] ?? c['cleared']);
    final mismatch = c['mismatch'] == true;
    final done = cleared.isNotEmpty && cleared != 'false';
    final color = mismatch ? Risk.danger : done ? Risk.ok : Risk.caution;
    return Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        Expanded(child: Text('${_s(c['payee'])} · \$${_s(c['amount'])}', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700))),
        Pill(mismatch ? 'Amount differs' : done ? 'Cleared' : 'In the mail', color: color),
      ]),
      if (_s(c['date']).isNotEmpty) Text('Mailed ${_s(c['date'])}${done ? ', cleared for \$$cleared' : ''}', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
      if (mismatch) Padding(padding: const EdgeInsets.only(top: 6), child: Text('Call your bank today and ask them to stop payment on this check.', style: t.bodyLarge?.copyWith(color: Risk.danger, fontWeight: FontWeight.w600))),
      if (!done) Padding(padding: const EdgeInsets.only(top: 10), child: OutlinedButton(onPressed: onCleared, child: const Text('It cleared for…'))),
    ]));
  }
}

// --------------------------------------------------------------------- tax season
/// Shown only while the node says it is tax season; otherwise takes no space.
class TaxSeasonCard extends StatefulWidget {
  final Api api;
  const TaxSeasonCard({super.key, required this.api});
  @override
  State<TaxSeasonCard> createState() => _TaxSeasonCardState();
}

class _TaxSeasonCardState extends State<TaxSeasonCard> {
  Map<String, dynamic>? season;
  @override
  void initState() { super.initState(); _load(); }
  Future<void> _load() async {
    if (!widget.api.linked) return;
    try { final r = await widget.api.docsSeason(); if (mounted) setState(() => season = r); } catch (_) {}
  }
  @override
  Widget build(BuildContext context) {
    final s = season;
    if (s == null || s['tax_season'] != true) return const SizedBox.shrink();
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final items = ((s['checklist'] as List?) ?? const []).map((e) => e is Map ? _s(e['text'] ?? e['title']) : e.toString()).where((x) => x.isNotEmpty).toList();
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      const SectionHeader('Tax season'),
      Panel(color: cs.primaryContainer, child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Icon(Icons.account_balance_outlined, color: cs.onPrimaryContainer), const SizedBox(width: 12),
          Expanded(child: Text('Scammers pretend to be the IRS now', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800, color: cs.onPrimaryContainer))),
        ]),
        const SizedBox(height: 8),
        Text('The real IRS writes first, never calls or texts first, and never asks for gift cards, crypto or a wire. Its number is 800-829-1040.',
            style: t.bodyMedium?.copyWith(color: cs.onPrimaryContainer)),
        for (final x in items) Padding(padding: const EdgeInsets.only(top: 8), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Icon(Icons.check_box_outline_blank, size: 20, color: cs.onPrimaryContainer), const SizedBox(width: 8),
          Expanded(child: Text(x, style: t.bodyLarge?.copyWith(color: cs.onPrimaryContainer))),
        ])),
      ])),
    ]);
  }
}
