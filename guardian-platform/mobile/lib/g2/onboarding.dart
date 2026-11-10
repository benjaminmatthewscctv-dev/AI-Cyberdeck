// Guardian 2 — first launch after the update: the advisor's five questions (GET /api/f/advisor/onboarding; a bundled
// copy when the node has not got them yet), posted to /api/f/advisor/profile, then the limits that follow and the
// suggested envelopes to keep.
import 'package:flutter/material.dart';
import 'package:shared_preferences/shared_preferences.dart';
import '../api.dart';
import '../assurance.dart';
import 'levels.dart';
import 'models.dart';
import 'ui.dart';

const kOnboardedPref = 'g2_onboarded';

class OnboardingQuestion {
  final String id, text, help; final bool multi; final List<(String, String)> options;
  const OnboardingQuestion(this.id, this.text, this.options, {this.help = '', this.multi = false});
  factory OnboardingQuestion.fromJson(Map<String, dynamic> q) {
    final opts = <(String, String)>[];
    for (final o in (q['options'] ?? q['choices'] ?? q['answers'] ?? const []) as List) {
      if (o is Map) { final id = str(o['id'] ?? o['value'] ?? o['key']); final label = str(o['label'] ?? o['text'] ?? id); if (id.isNotEmpty || label.isNotEmpty) opts.add((id.isEmpty ? label : id, label)); }
      else if (str(o).isNotEmpty) { opts.add((str(o), str(o))); }
    }
    final kind = str(q['kind'] ?? q['type']).toLowerCase();
    return OnboardingQuestion(str(q['id'] ?? q['key']), str(q['text'] ?? q['question'] ?? q['title']), opts,
        help: str(q['help'] ?? q['hint'] ?? q['why']), multi: q['multi'] == true || kind == 'multi' || kind == 'multiple' || kind == 'checkbox');
  }
}

/// The contract's five questions, used when the node does not send its own.
const kDefaultQuestions = [
  OnboardingQuestion('member_type', 'Who is this phone for?', [('adult', 'Me'), ('elder', 'An older family member'), ('teen', 'A teenager'), ('child', 'A child'),
      ('caregiver', 'I am a caregiver for someone')], help: 'This sets sensible limits. You can change them later.'),
  OnboardingQuestion('comfort', 'How comfortable are you with technology?', [('plain', 'Keep it simple'), ('standard', 'Comfortable'), ('detailed', 'Show me the details')],
      help: 'Guardian explains things in the way you prefer.'),
  OnboardingQuestion('goals', 'What matters most with money?', [('stay_safe', 'Stay safe from scams'), ('save', 'Save more each month'), ('teach_kids', 'Teach the kids about money'),
      ('watch_subscriptions', 'Keep an eye on subscriptions')], multi: true, help: 'Pick as many as you like.'),
  OnboardingQuestion('signoff', 'Who should sign off on big purchases?', [('family', 'A family member I trust'), ('me', 'Only me'), ('none', 'Nobody, just tell me')],
      help: 'Big or unusual purchases can wait for a second pair of eyes.'),
  OnboardingQuestion('agents', 'Does an AI assistant buy things for you?', [('none', 'No'), ('yes', 'Yes, sometimes'), ('later', 'Not yet, maybe later')],
      help: 'If one does, Guardian gives it its own key and limits.'),
];

class OnboardingScreen extends StatefulWidget {
  final Api api; final int initialStep;
  const OnboardingScreen({super.key, required this.api, this.initialStep = 0});

  /// Whether to show it on this launch: linked, and not answered (or skipped) yet.
  static Future<bool> due(Api api) async {
    if (!api.linked) return false;
    try {
      final p = await SharedPreferences.getInstance();
      if (p.getBool(kOnboardedPref) ?? false) return false;
      // build 17: answered already in the other app (or before the apps were split)? The node remembers; don't ask twice.
      try {
        final r = await api.advisorProfile();
        if (r['onboarded'] == true || (r['profile'] is Map && (r['profile'] as Map)['onboarded'] == true)) {
          await p.setBool(kOnboardedPref, true);
          return false;
        }
      } catch (_) { /* node not answering: ask as before */ }
      return true;
    } catch (_) { return false; }
  }

  @override
  State<OnboardingScreen> createState() => _OnboardingScreenState();
}

class _OnboardingScreenState extends State<OnboardingScreen> {
  List<OnboardingQuestion> qs = kDefaultQuestions;
  final answers = <String, Set<String>>{};
  late int step = widget.initialStep;
  bool saving = false;
  Policy? policy;
  List<Map<String, dynamic>> suggested = [];
  final keep = <int>{};
  String? err;

  @override
  void initState() {
    super.initState();
    widget.api.advisorOnboarding().then((r) {
      final list = listIn(r, ['questions', 'items']).map(OnboardingQuestion.fromJson).where((q) => q.id.isNotEmpty && q.text.isNotEmpty && q.options.isNotEmpty).toList();
      if (list.isNotEmpty && mounted) setState(() => qs = list);
    }).catchError((_) {});
  }

  bool get _onSummary => step >= qs.length;

  String? _derived(String key) {
    for (final q in qs) {
      final a = answers[q.id];
      if (a == null || a.isEmpty) continue;
      final id = q.id.toLowerCase();
      if (key == 'member_type' && (id.contains('member') || id.contains('who') || id.contains('for')) && kMemberTypes.containsKey(a.first)) return a.first;
      if (key == 'comfort' && id.contains('comfort')) return a.first;
      if (key == 'signoff' && id.contains('sign')) return a.first;
      if (key == 'agents' && (id.contains('agent') || id.contains('assist'))) return a.first;
    }
    return null;
  }

  Future<void> _submit() async {
    setState(() { saving = true; err = null; });
    final type = _derived('member_type'), comfort = _derived('comfort'), signoff = _derived('signoff'), agents = _derived('agents');
    final goals = <String>[for (final q in qs) if (q.id.toLowerCase().contains('goal')) ...?answers[q.id]];
    try {
      await widget.api.setAdvisorProfile({
        'answers': {for (final q in qs) if (answers[q.id] != null) q.id: q.multi ? answers[q.id]!.toList() : answers[q.id]!.first},
        if (type != null) 'member_type': type, if (comfort != null) 'comfort': comfort, if (goals.isNotEmpty) 'goals': goals,
        if (signoff != null) 'signoff': signoff, if (agents != null) 'agents': agents,
      });
    } catch (e) {
      // e.g. 403: a member sets their own type only once, and a child cannot change their own. The node's words are calm already.
      err = isOffline(e) || plainError(e) != (e is ApiError ? e.message.trim() : '')
          ? 'Your answers could not be saved just now. You can answer again from Explore.' : '${plainError(e)} The rest of your answers still help.';
    }
    try {
      var pol = Policy.fromJson(await widget.api.purchasePolicy());
      if (type != null && pol.memberType != type) {
        final d = Policy.defaultsFor(type);
        await widget.api.setPurchasePolicy(d.toJson());
        pol = d;
      }
      policy = pol;
    } catch (_) { policy = type != null ? Policy.defaultsFor(type) : null; }
    try {
      suggested = listIn(await widget.api.budgetSuggest(), ['envelopes', 'suggestions', 'items']).where((r) => str(r['category']).isNotEmpty).toList();
      keep..clear()..addAll([for (var i = 0; i < suggested.length; i++) i]);
    } catch (_) { suggested = []; }
    if (mounted) setState(() { saving = false; step = qs.length; });
  }

  Future<void> _finish({bool skipped = false}) async {
    if (!skipped) {
      for (final i in keep) {
        final r = suggested[i];
        final lim = numOf(r['limit'] ?? r['amount']);
        if (lim != null) { try { await widget.api.setBudget(str(r['category']), lim); } catch (_) {} }
      }
    }
    try { await (await SharedPreferences.getInstance()).setBool(kOnboardedPref, true); } catch (_) {}
    if (mounted) Navigator.of(context).pop(!skipped);
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final total = qs.length + 1;
    return Scaffold(
      appBar: AppBar(title: const Text('Money safety'), actions: [if (!_onSummary) TextButton(onPressed: () => _finish(skipped: true), child: const Text('Later'))]),
      body: SafeArea(child: Center(child: ConstrainedBox(constraints: const BoxConstraints(maxWidth: 680), child: Padding(padding: const EdgeInsets.fromLTRB(Gap.xl, Gap.s, Gap.xl, Gap.l),
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          TweenAnimationBuilder<double>(tween: Tween(end: (step + 1) / total), duration: motion(context, 350),
              builder: (_, v, __) => ClipRRect(borderRadius: BorderRadius.circular(6), child: LinearProgressIndicator(value: v, minHeight: 8))),
          const SizedBox(height: Gap.s),
          Text(_onSummary ? 'All set' : 'Question ${step + 1} of ${qs.length}', style: t.labelLarge?.copyWith(color: cs.onSurfaceVariant)),
          const SizedBox(height: Gap.l),
          Expanded(child: AnimatedSwitcher(duration: motion(context, 280),
            transitionBuilder: (c, a) => FadeTransition(opacity: a, child: SlideTransition(position: Tween(begin: const Offset(.06, 0), end: Offset.zero).animate(a), child: c)),
            child: KeyedSubtree(key: ValueKey(step), child: _onSummary ? _summary(context) : _question(context, qs[step])))),
          if (!_onSummary) Row(children: [
            if (step > 0) Expanded(child: OutlinedButton(onPressed: () => setState(() => step--), child: const Text('Back'))),
            if (step > 0) const SizedBox(width: Gap.m),
            Expanded(flex: 2, child: FilledButton(onPressed: (answers[qs[step].id]?.isEmpty ?? true) || saving ? null
                : step == qs.length - 1 ? _submit : () => setState(() => step++),
                child: Text(saving ? 'Saving…' : step == qs.length - 1 ? 'Finish' : 'Next'))),
          ]) else FilledButton(onPressed: () => _finish(), child: Text(keep.isEmpty ? 'Start using Guardian' : 'Keep ${keep.length} envelope${keep.length == 1 ? '' : 's'} and start')),
        ]))))));
  }

  Widget _question(BuildContext context, OnboardingQuestion q) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final picked = answers[q.id] ?? <String>{};
    return ListView(children: [
      Text(q.text, style: t.headlineMedium?.copyWith(fontWeight: FontWeight.w800, height: 1.15)),
      if (q.help.isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text(q.help, style: t.bodyLarge?.copyWith(color: cs.onSurfaceVariant))),
      const SizedBox(height: Gap.xl),
      for (final o in q.options) Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: G2Card(
        color: picked.contains(o.$1) ? cs.primaryContainer : null, border: picked.contains(o.$1) ? cs.primary : null,
        onTap: () => setState(() {
          final s = answers.putIfAbsent(q.id, () => <String>{});
          if (q.multi) { s.contains(o.$1) ? s.remove(o.$1) : s.add(o.$1); } else { s..clear()..add(o.$1); }
        }),
        child: Row(children: [
          Icon(q.multi ? (picked.contains(o.$1) ? Icons.check_box : Icons.check_box_outline_blank) : (picked.contains(o.$1) ? Icons.radio_button_checked : Icons.radio_button_off),
              color: picked.contains(o.$1) ? cs.primary : cs.onSurfaceVariant),
          const SizedBox(width: Gap.m),
          Expanded(child: Text(o.$2, style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700, color: picked.contains(o.$1) ? cs.onPrimaryContainer : null))),
        ]))),
    ]);
  }

  Widget _summary(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final p = policy;
    return ListView(children: [
      Text('Here is how Guardian will look after your money', style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800)),
      if (err != null) ErrorNote(err),
      const SizedBox(height: Gap.l),
      if (p != null) G2Card(child: Column(children: [
        for (final (l, text) in [
          (Level.auto, p.autoUnder <= 0 ? 'Nothing is approved without a note' : 'Up to ${moneyShort(p.autoUnder)}: approved quietly'),
          (Level.notify, 'Up to ${moneyShort(p.confirmOver)}: approved, and you are told'),
          (Level.confirm, 'Up to ${moneyShort(p.familyOver)}: waits for your fingerprint'),
          (Level.family, 'Over ${moneyShort(p.familyOver)}: waits for family'),
        ]) Padding(padding: const EdgeInsets.symmetric(vertical: 6), child: Row(children: [LevelBadge(l, compact: true), const SizedBox(width: Gap.m), Expanded(child: Text(text, style: t.bodyLarge))])),
      ])),
      const SizedBox(height: Gap.l),
      Text('Suggested envelopes', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
      if (suggested.isEmpty) Padding(padding: const EdgeInsets.only(top: Gap.xs), child: Text('Guardian will suggest a budget once it has seen a few weeks of spending.', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)))
      else for (var i = 0; i < suggested.length; i++) CheckboxListTile(contentPadding: EdgeInsets.zero, value: keep.contains(i),
          onChanged: (v) => setState(() => v == true ? keep.add(i) : keep.remove(i)), secondary: Icon(categoryIcon(str(suggested[i]['category']))),
          title: Text('${categoryName(str(suggested[i]['category']))} · ${moneyShort(numOf(suggested[i]['limit'] ?? suggested[i]['amount']))} a month', style: const TextStyle(fontWeight: FontWeight.w700)),
          subtitle: str(suggested[i]['why']).isEmpty ? null : Text(str(suggested[i]['why']))),
    ]);
  }
}
