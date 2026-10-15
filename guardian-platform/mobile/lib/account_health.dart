// Area 3: account takeover and SIM swap, phone side.
//   • AccountHealthCard     — green / amber / red with the one next thing to do, on Home
//   • AccountChecklistScreen — the five protections, tap to tick them off
import 'package:flutter/material.dart';
import 'api.dart';
import 'theme.dart';

Color healthColor(String? status) => switch (status) { 'red' => Risk.danger, 'amber' => Risk.caution, 'green' => Risk.ok, _ => Risk.caution };
String healthWords(String? status) => switch (status) {
  'red' => 'Your accounts need attention now', 'amber' => 'A few protections are still open', 'green' => 'Your accounts look well protected', _ => 'Checking your accounts…' };

const _ids = {
  'port_out_pin': 'Ask your carrier for a port-out PIN (stops a thief moving your number)',
  'authenticator': 'Use an authenticator app, not texted codes, for email and bank',
  'carrier_account_pin': 'Put an account PIN on your mobile carrier account',
  'email_recovery': 'Check who the recovery email and phone on your main email account are',
  'breach_password_changed': 'Change the password on any account that was in a breach',
};

class AccountHealthCard extends StatefulWidget {
  final Api api; final DateTime? stamp;
  const AccountHealthCard({super.key, required this.api, this.stamp});
  @override
  State<AccountHealthCard> createState() => _AccountHealthCardState();
}

class _AccountHealthCardState extends State<AccountHealthCard> {
  Map<String, dynamic>? h;
  @override
  void initState() { super.initState(); _load(); }
  @override
  void didUpdateWidget(AccountHealthCard old) { super.didUpdateWidget(old); if (old.stamp != widget.stamp) _load(); }
  Future<void> _load() async {
    if (!widget.api.linked) return;
    try { final r = await widget.api.accountHealth(); if (mounted) setState(() => h = r); } catch (_) {}
  }
  @override
  Widget build(BuildContext context) {
    if (!widget.api.linked) return const SizedBox.shrink();
    final t = Theme.of(context).textTheme;
    final status = h?['status']?.toString();
    final color = healthColor(status);
    final next = (h?['next_action'] ?? '').toString();
    return Padding(padding: const EdgeInsets.only(top: 10), child: Panel(color: status == 'red' ? Risk.danger.withValues(alpha: .14) : null,
      onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => AccountChecklistScreen(api: widget.api))).then((_) => _load()),
      child: Row(children: [
        Icon(status == 'green' ? Icons.verified_user_outlined : Icons.manage_accounts_outlined, color: color), const SizedBox(width: 14),
        Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('Account health', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
          Text(next.isNotEmpty ? next : healthWords(status), style: t.bodyMedium, maxLines: 3, overflow: TextOverflow.ellipsis),
        ])),
        const Icon(Icons.chevron_right),
      ])));
  }
}

class AccountChecklistScreen extends StatefulWidget {
  final Api api;
  const AccountChecklistScreen({super.key, required this.api});
  @override
  State<AccountChecklistScreen> createState() => _AccountChecklistScreenState();
}

class _AccountChecklistScreenState extends State<AccountChecklistScreen> {
  Map<String, dynamic>? h; String? err;
  @override
  void initState() { super.initState(); _load(); }
  Future<void> _load() async {
    try { h = await widget.api.accountHealth(); err = null; } catch (e) { err = e.toString(); }
    if (mounted) setState(() {});
  }
  Future<void> _tick(String id, bool done) async {
    final list = (h?['checklist'] as List?) ?? const [];
    for (final c in list) { if (c is Map && c['id'] == id) c['done'] = done; }
    setState(() {});
    try { await widget.api.accountChecklist(id, done); await _load(); } catch (e) { if (mounted) setState(() => err = e.toString()); }
  }
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final status = h?['status']?.toString();
    final color = healthColor(status);
    final list = ((h?['checklist'] as List?) ?? const []).whereType<Map>().map((e) => e.cast<String, dynamic>()).toList();
    final breaches = ((h?['breaches'] as num?) ?? 0).toInt();
    return Scaffold(
      appBar: AppBar(title: const Text('Account health')),
      body: RefreshIndicator(onRefresh: _load, child: ListView(padding: const EdgeInsets.fromLTRB(20, 8, 20, 32), children: [
        Panel(color: color.withValues(alpha: .13), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Icon(status == 'green' ? Icons.check_circle_outline : status == 'red' ? Icons.dangerous_outlined : Icons.warning_amber_rounded, color: color, size: 30),
            const SizedBox(width: 12),
            Expanded(child: Text(healthWords(status), style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800, color: color))),
          ]),
          if ((h?['next_action'] ?? '').toString().isNotEmpty) Padding(padding: const EdgeInsets.only(top: 10), child: Text(h!['next_action'].toString(), style: t.bodyLarge)),
          if (breaches > 0) Padding(padding: const EdgeInsets.only(top: 8), child: Text(
              '$breaches of your watched email ${breaches == 1 ? 'address was' : 'addresses were'} in a data breach. Change that password, then tick it off below.', style: t.bodyMedium)),
        ])),
        if (err != null) Padding(padding: const EdgeInsets.only(top: 12), child: Text(err!, style: t.bodyLarge?.copyWith(color: Risk.caution))),
        const SectionHeader('Protections'),
        Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: Column(children: [
          if (h != null && list.isEmpty) Padding(padding: const EdgeInsets.all(14), child: Text('Nothing to do right now.', style: t.bodyLarge)),
          for (final c in list) CheckboxListTile(
            value: c['done'] == true, controlAffinity: ListTileControlAffinity.leading,
            title: Text((c['text'] ?? _ids[c['id']] ?? c['id']).toString(), style: t.bodyLarge?.copyWith(fontWeight: FontWeight.w600,
                decoration: c['done'] == true ? TextDecoration.lineThrough : null)),
            onChanged: (v) => _tick(c['id'].toString(), v == true)),
        ])),
        const SizedBox(height: 14),
        Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('If your phone suddenly loses service', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
          const SizedBox(height: 4),
          Text('A SIM swap moves your number to a thief\'s phone so they receive your bank codes. If service drops for no reason, call your carrier from another phone right away. '
              'Turn on "SIM swap alerts" in Settings and this phone will warn your circle for you.', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
        ])),
      ])));
  }
}
