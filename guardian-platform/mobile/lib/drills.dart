// Part 3 #27 family drills. Nothing is ever sent to the person being drilled: the verifier reads or shows the
// script in person, the app only tracks consent, scripts and outcomes.
//   • DrillConsentTile — Settings, on the member's own phone: "Family drills" consent
//   • RunDrillScreen   — Circle, verifier: pick a script and a member, read the script, record what happened
import 'package:flutter/material.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'api.dart';
import 'theme.dart';

const kDrillOutcomes = {
  'checked_with_circle': ('Checked with the circle first', 'The best answer: they asked before acting.'),
  'used_safe_word': ('Asked for the safe word', 'They tested the caller the way we practised.'),
  'ignored': ('Ignored it', 'Fine for a text; for a call, hanging up is the right move.'),
  'fell_for_it': ('Went along with it', 'No blame. This is exactly what the drill is for: talk it through together.'),
};

class DrillConsentTile extends StatefulWidget {
  final Api api;
  const DrillConsentTile({super.key, required this.api});
  @override
  State<DrillConsentTile> createState() => _DrillConsentTileState();
}

class _DrillConsentTileState extends State<DrillConsentTile> {
  static const _pref = 'drill_consent';
  bool on = false, busy = false; String? err;
  @override
  void initState() {
    super.initState();
    SharedPreferences.getInstance().then((p) { if (mounted) setState(() => on = p.getBool(_pref) ?? false); }).catchError((_) {});
  }
  Future<void> _set(bool v) async {
    setState(() { busy = true; err = null; });
    try {
      await widget.api.drillConsent(v);
      on = v;
      try { await (await SharedPreferences.getInstance()).setBool(_pref, v); } catch (_) {}
    } catch (e) { err = e.toString(); }
    if (mounted) setState(() => busy = false);
  }
  @override
  Widget build(BuildContext context) => Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
    SwitchListTile(secondary: const Icon(Icons.theater_comedy_outlined), value: on, onChanged: (busy || !widget.api.linked) ? null : _set,
      title: const Text('Family drills', style: TextStyle(fontWeight: FontWeight.w600)),
      subtitle: Text(on ? 'A trusted person may practise a pretend scam with you in person now and then. Nothing is ever sent to your phone.'
          : 'Let a trusted person practise a pretend scam with you, in person, so the real one is easy to spot. Nothing is sent to your phone.')),
    if (err != null) Padding(padding: const EdgeInsets.fromLTRB(16, 0, 16, 8), child: Text(err!, style: const TextStyle(color: Risk.caution))),
  ]);
}

class RunDrillScreen extends StatefulWidget {
  final Api api;
  /// Circle members who can be drilled: {name, device?}. Verifiers and this phone are already left out by the caller.
  final List<Map<String, dynamic>> members;
  const RunDrillScreen({super.key, required this.api, required this.members});
  @override
  State<RunDrillScreen> createState() => _RunDrillScreenState();
}

class _RunDrillScreenState extends State<RunDrillScreen> {
  List<Map<String, dynamic>> scripts = [];
  String? err, picked, member, outcome; bool started = false, busy = false, done = false;

  @override
  void initState() {
    super.initState();
    if (widget.members.length == 1) member = _key(widget.members.first);
    _load();
  }

  static String _key(Map<String, dynamic> m) => (m['device'] ?? m['name'] ?? '').toString();

  Future<void> _load() async {
    try {
      final r = await widget.api.drillScripts();
      final list = r['scripts'] ?? r['items'] ?? const [];
      scripts = (list is List ? list : const []).whereType<Map>().map((e) => e.cast<String, dynamic>()).toList();
      err = null;
    } catch (e) { err = e.toString(); }
    if (mounted) setState(() {});
  }

  Map<String, dynamic>? get script { for (final s in scripts) { if (_id(s) == picked) return s; } return null; }
  static String _id(Map<String, dynamic> s) => (s['id'] ?? s['key'] ?? s['script'] ?? '').toString();
  static String _title(Map<String, dynamic> s) => (s['title'] ?? s['label'] ?? s['name'] ?? _id(s)).toString();
  static String _text(Map<String, dynamic> s) => (s['text'] ?? s['script'] ?? s['body'] ?? '').toString();

  Future<void> _start() async {
    if (picked == null || member == null) return;
    setState(() { busy = true; err = null; });
    try { await widget.api.drillStart(picked!, member!); started = true; }
    catch (e) { err = e.toString(); }
    if (mounted) setState(() => busy = false);
  }

  Map<String, dynamic>? result;
  Future<void> _record() async {
    if (picked == null || member == null || outcome == null) return;
    setState(() { busy = true; err = null; });
    try { result = await widget.api.drillResult(picked!, member!, outcome!); done = true; }
    catch (e) { err = e.toString(); }
    if (mounted) setState(() => busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final s = script;
    return Scaffold(
      appBar: AppBar(title: const Text('Run a drill')),
      body: ListView(padding: const EdgeInsets.fromLTRB(20, 8, 20, 32), children: [
        Panel(child: Text('A drill is practice, done together and in person. You read a pretend scam out loud or show it on your own phone, '
            'and see what they do. Nothing is ever sent to their phone, and the person must have turned on "Family drills" in their '
            'Settings first. Afterwards you note how it went, so the family knows what to practise next.', style: t.bodyLarge)),
        if (err != null) Padding(padding: const EdgeInsets.only(top: 12), child: Text(err!, style: t.bodyMedium?.copyWith(color: Risk.caution))),

        const SectionHeader('1. Who are you practising with?'),
        Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: RadioGroup<String>(groupValue: member, onChanged: done ? (_) {} : (v) => setState(() => member = v), child: Column(children: [
          if (widget.members.isEmpty) Padding(padding: const EdgeInsets.all(14), child: Text('Nobody in your circle can be drilled yet.', style: t.bodyLarge)),
          for (final m in widget.members) RadioListTile<String>(value: _key(m), enabled: !done,
              title: Text((m['name'] ?? m['label'] ?? _key(m)).toString(), style: const TextStyle(fontWeight: FontWeight.w600))),
        ]))),

        const SectionHeader('2. Which pretend scam?'),
        Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: RadioGroup<String>(groupValue: picked, onChanged: done ? (_) {} : (v) => setState(() => picked = v), child: Column(children: [
          if (scripts.isEmpty && err == null) const Padding(padding: EdgeInsets.all(14), child: LinearProgressIndicator()),
          for (final x in scripts) RadioListTile<String>(value: _id(x), enabled: !done,
              title: Text(_title(x), style: const TextStyle(fontWeight: FontWeight.w600)),
              subtitle: (x['kind'] ?? x['summary']) != null ? Text((x['summary'] ?? x['kind']).toString()) : null),
        ]))),

        if (s != null) ...[
          const SectionHeader('3. The script'),
          Panel(color: cs.tertiaryContainer, child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(_title(s), style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700, color: cs.onTertiaryContainer)),
            const SizedBox(height: 8),
            SelectableText(_text(s), style: t.bodyLarge?.copyWith(color: cs.onTertiaryContainer)),
            if ((s['how'] ?? s['instructions']) != null) Padding(padding: const EdgeInsets.only(top: 10), child: Text((s['how'] ?? s['instructions']).toString(),
                style: t.bodyMedium?.copyWith(color: cs.onTertiaryContainer, fontStyle: FontStyle.italic))),
          ])),
          if (s['tells'] is List && (s['tells'] as List).isNotEmpty) ...[
            const SizedBox(height: 10),
            Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text('The tells to point out afterwards', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
              for (final x in (s['tells'] as List)) Padding(padding: const EdgeInsets.only(top: 4), child: Text('• $x', style: t.bodyMedium)),
              if ((s['good_answer'] ?? '').toString().isNotEmpty) Padding(padding: const EdgeInsets.only(top: 10), child: Text('The right move: ${s['good_answer']}', style: t.bodyMedium?.copyWith(fontWeight: FontWeight.w600))),
            ])),
          ],
          const SizedBox(height: 10),
          if (!started) FilledButton.icon(onPressed: (busy || member == null) ? null : _start, icon: const Icon(Icons.play_arrow_outlined),
              label: Text(busy ? 'Checking consent…' : 'Start: I am reading this to them now')),
        ],

        if (started) ...[
          const SectionHeader('4. What did they do?'),
          Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: RadioGroup<String>(groupValue: outcome, onChanged: done ? (_) {} : (v) => setState(() => outcome = v), child: Column(children: [
            for (final e in kDrillOutcomes.entries) RadioListTile<String>(value: e.key, enabled: !done,
                title: Text(e.value.$1, style: const TextStyle(fontWeight: FontWeight.w600)), subtitle: Text(e.value.$2)),
          ]))),
          const SizedBox(height: 10),
          if (!done) FilledButton(onPressed: (busy || outcome == null) ? null : _record, child: Text(busy ? 'Saving…' : 'Record the outcome')),
          if (done) Panel(color: Risk.ok.withValues(alpha: .13), child: Row(children: [
            const Icon(Icons.check_circle_outline, color: Risk.ok), const SizedBox(width: 12),
            Expanded(child: Text('Recorded. ${(result?['message'] ?? '').toString().isNotEmpty ? result!['message'] : outcome == 'fell_for_it' ? 'Talk it through kindly; practising is how it sticks.' : 'Well done, both of you.'}', style: t.bodyLarge)),
          ])),
        ],
      ]));
  }
}
