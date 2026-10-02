import 'package:flutter/material.dart';
import 'api.dart';
import 'theme.dart';
import 'updater.dart';

/// Corrections: tell the people running Security Center when it got something wrong, straight from where it
/// happened. A report carries what the engine saw (kind, score, cue names, matched phrases), an optional
/// note and the app build. Never a phone number, a sender or a transcript.
Future<bool> sendCorrection(BuildContext context, Api api, {required String kind, required String verdict, int score = 0,
    List<String> cues = const [], List<String> evidence = const [], String note = '', bool quiet = false}) async {
  if (!api.linked) return false;
  try {
    await api.correction({'kind': kind, 'verdict': verdict, 'score': score, 'cues': cues, 'evidence': evidence, 'note': note,
        'build': await Updater.installedLabel().catchError((_) => '')});
    if (!quiet && context.mounted) ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Thanks. Reported for correction.')));
    return true;
  } catch (e) {
    if (!quiet && context.mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Could not send the report: $e')));
    return false;
  }
}

const _kindNames = {'call': 'A phone call', 'message': 'A text or message', 'site': 'A website or link', 'app': 'The app itself'};

/// Ask for a few words, then send. [verdict] is 'missed' (a scam got through) or 'problem' (the app got in the way).
Future<void> reportSheet(BuildContext context, Api api, {required String verdict, String kind = 'call'}) async {
  final r = await showModalBottomSheet<(String, String)>(context: context, showDragHandle: true, isScrollControlled: true,
      builder: (_) => _ReportSheet(verdict: verdict, kind: verdict == 'problem' ? 'app' : kind));
  if (r == null || !context.mounted) return;
  await sendCorrection(context, api, kind: r.$1, verdict: verdict, note: r.$2);
}

class _ReportSheet extends StatefulWidget {
  final String verdict, kind;
  const _ReportSheet({required this.verdict, required this.kind});
  @override
  State<_ReportSheet> createState() => _ReportSheetState();
}

class _ReportSheetState extends State<_ReportSheet> {
  late String kind = widget.kind;
  final c = TextEditingController();
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final missed = widget.verdict == 'missed';
    return SafeArea(child: Padding(padding: EdgeInsets.fromLTRB(24, 0, 24, 24 + MediaQuery.of(context).viewInsets.bottom),
      child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(missed ? 'A scam got through' : 'Something went wrong', style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800)),
        const SizedBox(height: 4),
        Text(missed ? 'What did they say or ask for? A few of their words help most. Leave out names and numbers; they are removed anyway.'
            : 'What were you doing, and what happened? It goes to the person who looks after your Security Center.', style: t.bodyMedium),
        if (missed) ...[
          const SizedBox(height: 12),
          Wrap(spacing: 8, runSpacing: 8, children: [
            for (final k in const ['call', 'message', 'site']) ChoiceChip(label: Text(_kindNames[k]!), selected: kind == k, onSelected: (_) => setState(() => kind = k)),
          ]),
        ],
        const SizedBox(height: 12),
        TextField(controller: c, maxLength: 500, minLines: 3, maxLines: 6, autofocus: true,
            decoration: InputDecoration(hintText: missed ? '"He said my grandson was in jail and needed bail money."' : '"Listening stopped by itself after a minute."')),
        const SizedBox(height: 8),
        SizedBox(width: double.infinity, child: FilledButton(
            onPressed: () { if (c.text.trim().isNotEmpty) Navigator.pop(context, (kind, c.text.trim())); }, child: const Text('Send report'))),
      ])));
  }
}

// ------------------------------------------------------------------ Feedback screen
class CorrectionsScreen extends StatefulWidget {
  final Api api;
  const CorrectionsScreen({super.key, required this.api});
  @override
  State<CorrectionsScreen> createState() => _CorrectionsScreenState();
}

class _CorrectionsScreenState extends State<CorrectionsScreen> {
  List<Map<String, dynamic>> items = [];
  String? error; bool loading = true;

  @override
  void initState() { super.initState(); _load(); }

  Future<void> _load() async {
    if (!widget.api.linked) { setState(() { loading = false; error = 'Link this phone first.'; }); return; }
    try {
      final r = await widget.api.correctionsMine();
      items = ((r['items'] as List?) ?? []).cast<Map<String, dynamic>>(); error = null;
    } catch (e) { error = e.toString(); }
    if (mounted) setState(() => loading = false);
  }

  Future<void> _report(String verdict) async { await reportSheet(context, widget.api, verdict: verdict); await _load(); }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return Scaffold(
      appBar: AppBar(title: const Text('Corrections')),
      body: RefreshIndicator(onRefresh: _load, child: ListView(padding: const EdgeInsets.fromLTRB(20, 8, 20, 32), children: [
        Text('Security Center gets better from what really happens to you. Tell it when it was wrong.', style: t.bodyLarge),
        const SizedBox(height: 14),
        Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: Column(children: [
          ListTile(leading: const Icon(Icons.report_gmailerrorred, color: Risk.danger), title: const Text('A scam got through', style: TextStyle(fontWeight: FontWeight.w600)),
              subtitle: const Text('A call, message or site that should have been flagged'), trailing: const Icon(Icons.chevron_right), onTap: () => _report('missed')),
          ListTile(leading: const Icon(Icons.bug_report_outlined, color: Risk.warning), title: const Text('Something in the app went wrong', style: TextStyle(fontWeight: FontWeight.w600)),
              subtitle: const Text('It froze, confused you, or got in the way'), trailing: const Icon(Icons.chevron_right), onTap: () => _report('problem')),
          const ListTile(leading: Icon(Icons.verified_outlined, color: Risk.ok), title: Text('It flagged something that was fine', style: TextStyle(fontWeight: FontWeight.w600)),
              subtitle: Text('Use "False detection" on the call, or "It was fine" on the message: that reports it with the details')),
        ])),
        const SectionHeader('Your reports'),
        if (loading) const Center(child: Padding(padding: EdgeInsets.all(24), child: CircularProgressIndicator())),
        if (error != null) Text(error!, style: TextStyle(color: cs.error)),
        if (!loading && error == null && items.isEmpty) Padding(padding: const EdgeInsets.symmetric(vertical: 20), child: Text('Nothing reported yet.', style: t.bodyLarge, textAlign: TextAlign.center)),
        for (final c in items) Padding(padding: const EdgeInsets.only(bottom: 10), child: Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Expanded(child: Text('${switch (c['verdict']) { 'false_alarm' => 'False alarm', 'missed' => 'Missed scam', _ => 'App problem' }} · ${timeAgo(c['ts'] as num?)}',
                style: t.labelLarge?.copyWith(color: cs.onSurfaceVariant))),
            Pill(switch (c['status']) { 'open' => 'Being looked at', 'applied' => 'Fixed', 'resolved' => 'Resolved', _ => 'Closed' },
                color: switch (c['status']) { 'open' => Risk.caution, 'dismissed' => cs.outline, _ => Risk.ok }),
          ]),
          if ((c['note'] as String? ?? '').isNotEmpty) Padding(padding: const EdgeInsets.only(top: 8), child: Text(c['note'] as String, style: t.bodyLarge)),
          if ((c['evidence'] as List? ?? []).isNotEmpty) Padding(padding: const EdgeInsets.only(top: 6), child: Text(
              'Matched: ${(c['evidence'] as List).take(4).map((e) => '"$e"').join(', ')}', style: t.bodyMedium?.copyWith(fontStyle: FontStyle.italic))),
          if ((c['resolution'] as String? ?? '').isNotEmpty) Padding(padding: const EdgeInsets.only(top: 8), child: Text('Outcome: ${c['resolution']}', style: t.bodyMedium)),
        ]))),
      ])));
  }
}
