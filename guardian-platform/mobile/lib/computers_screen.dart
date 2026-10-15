// Area 4: remote-access interrupt, phone side.
//   • Protected computers — every machine the sentinel reports on, its last event, and "Clear" once it is over
//   • ArmedBanner          — a red banner on Home while the household payment pause is armed
import 'package:flutter/material.dart';
import 'api.dart';
import 'theme.dart';

const _kindWords = {
  'remote_tool': 'A remote-control tool was running', 'screen_share': 'The screen was being shared', 'danger': 'A money site was open during remote control',
  'ended': 'The session was ended', 'cleared': 'Cleared', 'user_started': 'They started it themselves', 'accessibility_grant': 'An app was given control of the screen',
};

/// Seconds since the epoch, or an ISO date, or nothing → a DateTime or null.
DateTime? parseWhen(dynamic v) {
  if (v is num) return DateTime.fromMillisecondsSinceEpoch((v > 1e11 ? v : v * 1000).round());
  if (v is String && v.isNotEmpty) { final n = num.tryParse(v); return n != null ? parseWhen(n) : DateTime.tryParse(v); }
  return null;
}

class ProtectedComputersScreen extends StatefulWidget {
  final Api api;
  const ProtectedComputersScreen({super.key, required this.api});
  @override
  State<ProtectedComputersScreen> createState() => _ProtectedComputersScreenState();
}

class _ProtectedComputersScreenState extends State<ProtectedComputersScreen> {
  List<Map<String, dynamic>> computers = [];
  Map<String, dynamic>? pay;
  String? err; bool loaded = false;

  @override
  void initState() { super.initState(); _load(); }

  Future<void> _load() async {
    try {
      final r = await widget.api.computers();
      computers = ((r['computers'] as List?) ?? const []).whereType<Map>().map((e) => e.cast<String, dynamic>()).toList();
      err = null;
    } catch (e) { err = e.toString(); }
    try { pay = await widget.api.payStatus(); } catch (_) {}
    if (mounted) setState(() => loaded = true);
  }

  Future<void> _clear(String machine) async {
    try { await widget.api.computerClear(machine); await _load(); }
    catch (e) { if (mounted) setState(() => err = e.toString()); }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final until = parseWhen(pay?['armed_until']);
    final armed = until != null && until.isAfter(DateTime.now());
    return Scaffold(
      appBar: AppBar(title: const Text('Protected computers')),
      body: RefreshIndicator(onRefresh: _load, child: ListView(padding: const EdgeInsets.fromLTRB(20, 8, 20, 32), children: [
        if (armed) Padding(padding: const EdgeInsets.only(bottom: 12), child: Panel(color: Risk.danger.withValues(alpha: .14), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          const Icon(Icons.pause_circle_outline, color: Risk.danger, size: 30), const SizedBox(width: 14),
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text('Payments are paused for this household', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800, color: Risk.danger)),
            Text('${(pay?['reason'] ?? 'A remote-control session was detected on a family computer.').toString()} The pause lifts ${timeUntil(until)}.', style: t.bodyMedium),
          ])),
        ]))),
        Panel(child: Text('Scammers talk people into installing a remote-control tool, then watch the screen while a bank site is open. '
            'Each family computer running the Security Center sentinel reports here, and a risky session pauses payments for 24 hours.', style: t.bodyLarge)),
        if (err != null) Padding(padding: const EdgeInsets.only(top: 12), child: Text(err!, style: t.bodyLarge?.copyWith(color: Risk.caution))),
        const SectionHeader('Computers'),
        if (loaded && computers.isEmpty) Padding(padding: const EdgeInsets.symmetric(vertical: 16), child: Text(
            'No computer has reported yet. Install the sentinel from the Security Center dashboard on each family PC.', style: t.bodyLarge, textAlign: TextAlign.center)),
        for (final c in computers) Padding(padding: const EdgeInsets.only(bottom: 10), child: _ComputerRow(c: c, onClear: () => _clear(c['machine'].toString()))),
        const SizedBox(height: 8),
        Text('"Clear" tells the node the session is over and understood. It does not uninstall anything: remove any remote tool you did not set up yourself.',
            style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
      ])));
  }
}

class _ComputerRow extends StatelessWidget {
  final Map<String, dynamic> c; final VoidCallback onClear;
  const _ComputerRow({required this.c, required this.onClear});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final score = ((c['score'] as num?) ?? 0).toInt();
    final cleared = c['cleared'] == true;
    final kind = (c['last_kind'] ?? '').toString();
    final color = cleared ? Risk.ok : Risk.of(Risk.levelFor(score));
    final when = parseWhen(c['last_event'] ?? c['last_seen']);
    return Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        Icon(Icons.computer_outlined, color: color), const SizedBox(width: 12),
        Expanded(child: Text(c['machine'].toString(), style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700))),
        Pill(cleared ? 'Cleared' : kind.isEmpty ? 'Quiet' : 'Score $score', color: color),
      ]),
      const SizedBox(height: 6),
      Text(kind.isEmpty ? 'Nothing unusual reported.' : '${_kindWords[kind] ?? kind}${c['tool'] != null ? ' (${c['tool']})' : ''}'
          '${when != null ? ' · ${timeAgo(when.millisecondsSinceEpoch / 1000)}' : ''}', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
      if (!cleared && kind.isNotEmpty && kind != 'cleared') Padding(padding: const EdgeInsets.only(top: 10), child: OutlinedButton(onPressed: onClear, child: const Text('Clear'))),
    ]));
  }
}

/// "in 3 h", "in 2 d", "any minute".
String timeUntil(DateTime d) {
  final s = d.difference(DateTime.now()).inSeconds;
  if (s < 120) return 'any minute';
  if (s < 3600) return 'in ${(s / 60).round()} min';
  if (s < 86400) return 'in ${(s / 3600).round()} h';
  return 'in ${(s / 86400).round()} d';
}

/// Red banner on Home while the payment pause is armed. Fetches on first build and whenever [stamp] changes.
class ArmedBanner extends StatefulWidget {
  final Api api; final DateTime? stamp;
  const ArmedBanner({super.key, required this.api, this.stamp});
  @override
  State<ArmedBanner> createState() => _ArmedBannerState();
}

class _ArmedBannerState extends State<ArmedBanner> {
  Map<String, dynamic>? pay;
  @override
  void initState() { super.initState(); _load(); }
  @override
  void didUpdateWidget(ArmedBanner old) { super.didUpdateWidget(old); if (old.stamp != widget.stamp) _load(); }
  Future<void> _load() async {
    if (!widget.api.linked) return;
    try { final r = await widget.api.payStatus(); if (mounted) setState(() => pay = r); } catch (_) {}
  }
  @override
  Widget build(BuildContext context) {
    final until = parseWhen(pay?['armed_until']);
    if (until == null || !until.isAfter(DateTime.now())) return const SizedBox.shrink();
    final t = Theme.of(context).textTheme;
    return Padding(padding: const EdgeInsets.only(top: 12), child: Panel(color: Risk.danger.withValues(alpha: .16),
      onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => ProtectedComputersScreen(api: widget.api))),
      child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
        const Icon(Icons.pause_circle_outline, color: Risk.danger, size: 30), const SizedBox(width: 14),
        Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('Payments are paused', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800, color: Risk.danger)),
          Text('${(pay?['reason'] ?? 'A remote-control session was detected on a family computer.').toString()} Do not send money until a trusted person has checked. Lifts ${timeUntil(until)}.',
              style: t.bodyMedium),
        ])),
        const Icon(Icons.chevron_right),
      ])));
  }
}
