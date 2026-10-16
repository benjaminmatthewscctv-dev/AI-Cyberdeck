// Everyday safety tools, mirroring the web app's Protect tab:
//   • Before you pay   — three questions before money leaves (payment pause)
//   • Is it really family? — check a caller against the family safe word
//   • I got scammed    — an ordered recovery checklist with progress
//   • Letters and bills — scan a letter, known payees, checks I mailed, the tax-season checklist (area 6)
//   • Protected computers — the sentinel's remote-access reports (area 4)
//   • Home devices     — what the house resolver sees, with rename and admin quarantine (area 1)
//   • Money            — bank/payment alerts, crypto ATMs, people allowed near the money (Part 3 #1/#3/#4)
//   • Your accounts    — account health, the mailbox watch, "someone pretending to be me" (Part 3 #5/#7/#12)
// All use the existing linked Api; nothing new is sent beyond the answers.
import 'package:flutter/material.dart';
import 'account_health.dart';
import 'accounts_extras.dart';
import 'api.dart';
import 'computers_screen.dart';
import 'devices_screen.dart';
import 'docs_screens.dart';
import 'money_screen.dart';
import 'photo_check.dart';
import 'theme.dart';

class ProtectScreen extends StatelessWidget {
  final Api api;
  /// A caregiver's phone (Part 3 #23) reads but may not add payees or authorised people.
  final bool caregiver;
  const ProtectScreen({super.key, required this.api, this.caregiver = false});

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('Protect')),
      body: ListView(padding: const EdgeInsets.fromLTRB(16, 8, 16, 32), children: [
        if (!api.linked)
          Panel(child: Text('Link this phone in Settings to use these tools.',
              style: Theme.of(context).textTheme.titleMedium)),
        if (api.linked) ...[
          const SectionHeader('Before you pay'),
          _PaymentPause(api: api),
          const SectionHeader('Is it really family?'),
          _SafeWord(api: api),
          const SectionHeader('I got scammed'),
          _Recovery(api: api),
          const SectionHeader('Letters, bills and payees'),
          _Documents(api: api),
          TaxSeasonCard(api: api),
          const SectionHeader('Money'),
          _Tool(icon: Icons.account_balance_outlined, title: 'Money', subtitle: 'Bank and payment alerts, crypto ATM warnings, and the people allowed near the money',
              onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => MoneyScreen(api: api, canAdd: !caregiver)))),
          const SectionHeader('Your accounts'),
          _Tool(icon: Icons.manage_accounts_outlined, title: 'Account health', subtitle: 'SIM swap, breaches, passkeys and what to do if you lose this phone',
              onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => AccountChecklistScreen(api: api)))),
          const SizedBox(height: 10),
          MailboxCard(api: api),
          const SizedBox(height: 10),
          Panel(padding: const EdgeInsets.symmetric(vertical: 4), child: ImpersonationWatchTile(api: api)),
          const SectionHeader('Your computers and home'),
          _Tool(icon: Icons.computer_outlined, title: 'Protected computers', subtitle: 'Remote-control sessions the family PCs reported, and the payment pause',
              onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => ProtectedComputersScreen(api: api)))),
          const SizedBox(height: 10),
          _Tool(icon: Icons.devices_other_outlined, title: 'Home devices', subtitle: 'TVs, cameras and speakers on your network: name them, cut one off if it misbehaves',
              onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => HomeDevicesScreen(api: api)))),
        ],
      ]),
    );
  }
}

Color _decisionColor(String d) =>
    switch (d) { 'stop' => Risk.danger, 'slow_down' => Risk.warning, _ => Risk.ok };

/// One tappable row that opens a full screen.
class _Tool extends StatelessWidget {
  final IconData icon; final String title, subtitle; final VoidCallback onTap;
  const _Tool({required this.icon, required this.title, required this.subtitle, required this.onTap});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return Panel(onTap: onTap, child: Row(children: [
      Icon(icon, color: cs.primary, size: 28), const SizedBox(width: 14),
      Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(title, style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700)),
        Text(subtitle, style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
      ])),
      const Icon(Icons.chevron_right),
    ]));
  }
}

// --------------------------------------------------------------------- letters, bills and payees (area 6)
class _Documents extends StatelessWidget {
  final Api api;
  const _Documents({required this.api});

  Future<void> _scanLetter(BuildContext context) async {
    final bytes = await pickPhoto(context, title: 'Scan a letter or bill');
    if (bytes == null || !context.mounted) return;
    Navigator.of(context).push(MaterialPageRoute(builder: (_) => ImageCheckScreen(api: api, bytes: bytes, kind: 'letter')));
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    return Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text('A letter from "the IRS", a bill with a new account number, a notice that your mortgage moved: photograph it and the reader '
          'checks the phone numbers, the agency and how it asks to be paid.', style: t.bodyMedium),
      const SizedBox(height: 12),
      SizedBox(width: double.infinity, child: FilledButton.icon(onPressed: () => _scanLetter(context), icon: const Icon(Icons.document_scanner_outlined), label: const Text('Scan a letter or bill'))),
      const SizedBox(height: 8),
      Row(children: [
        Expanded(child: OutlinedButton.icon(onPressed: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => PayeesScreen(api: api))),
            icon: const Icon(Icons.people_outline), label: const Text('Known payees'))),
        const SizedBox(width: 8),
        Expanded(child: OutlinedButton.icon(onPressed: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => ChecksScreen(api: api))),
            icon: const Icon(Icons.receipt_long_outlined), label: const Text('Checks I mailed'))),
      ]),
    ]));
  }
}

// --------------------------------------------------------------------- payment pause
class _PaymentPause extends StatefulWidget {
  final Api api;
  const _PaymentPause({required this.api});
  @override
  State<_PaymentPause> createState() => _PaymentPauseState();
}

class _PaymentPauseState extends State<_PaymentPause> {
  List<dynamic> _questions = [];
  List<String> _methods = [], _amounts = [];
  final Set<String> _yes = {};
  String _method = 'other', _amount = '100_999';
  Map<String, dynamic>? _result;
  String? _err;
  bool _busy = false;

  static const _label = {
    'gift_card': 'Gift cards', 'crypto': 'Crypto', 'crypto_atm': 'Bitcoin ATM', 'wire': 'Wire transfer',
    'cash_mail': 'Mailing cash', 'zelle': 'Zelle', 'cash_app': 'Cash App', 'venmo': 'Venmo',
    'check': 'A check', 'card': 'Debit or credit card', 'other': 'Something else',
    'under_100': 'Under \$100', '100_999': '\$100 to \$999', '1000_4999': '\$1,000 to \$4,999',
    '5000_plus': '\$5,000 or more',
  };

  @override
  void initState() {
    super.initState();
    widget.api.payQuestions().then((q) {
      if (!mounted) return;
      setState(() {
        _questions = q['questions'] as List<dynamic>;
        _methods = (q['methods'] as List).cast<String>();
        _amounts = (q['amounts'] as List).cast<String>();
        if (_methods.isNotEmpty) _method = _methods.contains('other') ? 'other' : _methods.first;
        if (_amounts.isNotEmpty && !_amounts.contains(_amount)) _amount = _amounts.first;
      });
    }).catchError((e) { if (mounted) setState(() => _err = e.toString()); });
  }

  Future<void> _assess() async {
    setState(() { _busy = true; _err = null; _result = null; });
    try {
      final answers = {for (final q in _questions) q['id'] as String: _yes.contains(q['id'])};
      _result = await widget.api.payAssess(answers, _method, _amount);
    } catch (e) {
      _err = e.toString();
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    return Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text('About to send money because someone asked you to? Answer these first.', style: t.bodyMedium),
      const SizedBox(height: 8),
      for (final q in _questions)
        CheckboxListTile(
          contentPadding: EdgeInsets.zero,
          controlAffinity: ListTileControlAffinity.leading,
          value: _yes.contains(q['id']),
          title: Text(q['text'] as String, style: t.bodyLarge),
          onChanged: (v) => setState(() => v == true ? _yes.add(q['id'] as String) : _yes.remove(q['id'])),
        ),
      const SizedBox(height: 8),
      DropdownButtonFormField<String>(
        initialValue: _method,
        decoration: const InputDecoration(labelText: 'How would you pay?'),
        items: [for (final m in _methods) DropdownMenuItem(value: m, child: Text(_label[m] ?? m))],
        onChanged: (v) => setState(() => _method = v ?? _method),
      ),
      const SizedBox(height: 12),
      DropdownButtonFormField<String>(
        initialValue: _amounts.contains(_amount) ? _amount : null,
        decoration: const InputDecoration(labelText: 'About how much?'),
        items: [for (final a in _amounts) DropdownMenuItem(value: a, child: Text(_label[a] ?? a))],
        onChanged: (v) => setState(() => _amount = v ?? _amount),
      ),
      const SizedBox(height: 14),
      FilledButton(onPressed: _busy ? null : _assess, child: Text(_busy ? 'Checking…' : 'Check before paying')),
      if (_err != null) Padding(padding: const EdgeInsets.only(top: 10), child: Text(_err!, style: const TextStyle(color: Risk.danger))),
      if (_result != null) _Verdict(
        color: _decisionColor(_result!['decision'] as String),
        headline: _result!['message'] as String,
        reasons: (_result!['reasons'] as List?)?.cast<String>() ?? const [],
      ),
    ]));
  }
}

// --------------------------------------------------------------------- safe word
class _SafeWord extends StatefulWidget {
  final Api api;
  const _SafeWord({required this.api});
  @override
  State<_SafeWord> createState() => _SafeWordState();
}

class _SafeWordState extends State<_SafeWord> {
  final _word = TextEditingController();
  bool? _set;
  Map<String, dynamic>? _result;
  bool _busy = false;

  @override
  void initState() {
    super.initState();
    widget.api.safewordStatus().then((s) { if (mounted) setState(() => _set = s['set'] == true); }).catchError((_) {});
  }

  Future<void> _verify() async {
    if (_word.text.trim().isEmpty) return;
    setState(() { _busy = true; _result = null; });
    try {
      _result = await widget.api.safewordVerify(_word.text.trim());
      _word.clear();
    } catch (e) {
      _result = {'match': false, 'message': e.toString()};
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  void dispose() { _word.dispose(); super.dispose(); }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final ready = _set == true;
    return Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(ready
          ? "A caller says they're family and need money? Ask them your family safe word, then type what they said."
          : _set == null
              ? 'Checking…'
              : 'No family safe word is set yet. Ask whoever looks after Security Center to set one on the dashboard.',
          style: t.bodyMedium),
      const SizedBox(height: 10),
      TextField(controller: _word, enabled: ready, autocorrect: false, enableSuggestions: false,
          decoration: const InputDecoration(labelText: 'The word they said')),
      const SizedBox(height: 12),
      FilledButton(onPressed: (!ready || _busy) ? null : _verify, child: const Text('Check the word')),
      if (_result != null) _Verdict(
        color: _result!['match'] == true ? Risk.ok : Risk.danger,
        headline: _result!['message'] as String,
        reasons: const [],
      ),
    ]));
  }
}

// --------------------------------------------------------------------- recovery
class _Recovery extends StatefulWidget {
  final Api api;
  const _Recovery({required this.api});
  @override
  State<_Recovery> createState() => _RecoveryState();
}

class _RecoveryState extends State<_Recovery> {
  List<dynamic> _options = [];
  final Set<String> _picks = {};
  Map<String, dynamic>? _plan;
  bool _busy = false;

  @override
  void initState() {
    super.initState();
    widget.api.recoveryOptions().then((o) { if (mounted) setState(() => _options = o['options'] as List<dynamic>); }).catchError((_) {});
  }

  Future<void> _build() async {
    if (_picks.isEmpty) return;
    setState(() => _busy = true);
    try {
      _plan = await widget.api.recoveryBuild(_picks.toList());
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _mark(String step, bool done) async {
    final plan = _plan?['plan'] as String?;
    if (plan == null) return;
    final updated = await widget.api.recoveryStep(plan, step, done);
    if (mounted) setState(() => _plan = updated);
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final steps = (_plan?['steps'] as List?) ?? const [];
    return Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text("It happens to careful people every day. Pick what happened and you'll get the steps, most urgent first.",
          style: t.bodyMedium),
      const SizedBox(height: 8),
      for (final o in _options)
        CheckboxListTile(
          contentPadding: EdgeInsets.zero,
          controlAffinity: ListTileControlAffinity.leading,
          value: _picks.contains(o['id']),
          title: Text(o['label'] as String, style: t.bodyLarge),
          onChanged: (v) => setState(() => v == true ? _picks.add(o['id'] as String) : _picks.remove(o['id'])),
        ),
      const SizedBox(height: 10),
      FilledButton(onPressed: _busy ? null : _build, child: Text(_busy ? 'Working…' : 'Show my steps')),
      if (steps.isNotEmpty) ...[
        const SizedBox(height: 12),
        Text('${_plan!['remaining']} step${_plan!['remaining'] == 1 ? '' : 's'} left', style: t.titleMedium),
        for (final s in steps)
          CheckboxListTile(
            contentPadding: EdgeInsets.zero,
            controlAffinity: ListTileControlAffinity.leading,
            value: s['done'] == true,
            title: Text('${s['urgent'] == true ? '⚠ ' : ''}${s['title']}',
                style: t.bodyLarge?.copyWith(fontWeight: FontWeight.w600)),
            subtitle: Text(s['detail'] as String, style: t.bodyMedium),
            isThreeLine: true,
            onChanged: (v) => _mark(s['id'] as String, v == true),
          ),
      ],
    ]));
  }
}

// --------------------------------------------------------------------- shared verdict box
class _Verdict extends StatelessWidget {
  final Color color;
  final String headline;
  final List<String> reasons;
  const _Verdict({required this.color, required this.headline, required this.reasons});

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    return Container(
      margin: const EdgeInsets.only(top: 14),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(color: color.withValues(alpha: 0.12), borderRadius: BorderRadius.circular(14)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(headline, style: t.titleMedium?.copyWith(color: color, fontWeight: FontWeight.w700)),
        for (final r in reasons) Padding(padding: const EdgeInsets.only(top: 6), child: Text('• $r', style: t.bodyMedium)),
      ]),
    );
  }
}
