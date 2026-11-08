// Part 2 (the assurance layer): "Protected" is a measurement the node makes, not a claim the phone assumes.
//   • CertificateCard   — Home: green only when the node says CERTIFIED; otherwise amber with the first fix
//   • CertificateScreen — the six checks, coverage per member with gaps as next actions, the last drill, courts
//   • MemberTypeChip    — Circle: elder / adult / teen / child / caregiver / guest, with a picker
//   • CoverageBar       — Circle: applicable layers covered, per member
//   • CourtsSection     — Admin → Log: VERIFIED / CONDITIONAL / REFUTED counts, the refuted list, "Run a drill now"
//   • postLaunchFlags   — what this phone has switched on, sent on every launch and after a Settings toggle
// Everything reads the node's reply defensively: a missing key is a calm blank, never a crash or a green badge.
import 'package:flutter/material.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'account_health.dart';
import 'admin_api.dart';
import 'api.dart';
import 'caller_id.dart';
import 'check.dart';
import 'computers_screen.dart';
import 'devices_screen.dart';
import 'docs_screens.dart';
import 'kids.dart';
import 'messages.dart';
import 'phone_guard.dart';
import 'protect_screen.dart';
import 'theme.dart';

// ------------------------------------------------------------------ words
const kMemberTypes = {
  'elder': 'Elder', 'adult': 'Adult', 'teen': 'Teen', 'child': 'Child', 'caregiver': 'Caregiver', 'guest': 'Guest',
};
const kMemberTypeHelp = {
  'elder': 'The person this household protects most. Every layer applies.',
  'adult': 'A grown-up in the house. Every layer applies.',
  'teen': 'A teenager with their own phone.',
  'child': 'A child\'s phone: gaming-scam blocking, purchase alerts and a parent in the circle.',
  'caregiver': 'Someone who helps look after the elder.',
  'guest': 'A visitor\'s phone or a smart TV: nobody\'s person. Only the network and device layers apply.',
};
const kLayerWords = {
  'network': 'Scam sites filtered', 'phone': 'App linked and seen', 'calls': 'Call screening', 'messages': 'Message checking',
  'browser': 'Browser extension', 'computer': 'Computer sentinel', 'money': 'Payment pause and safe word', 'accounts': 'Account health',
  'documents': 'Letters and payees', 'people': 'A trusted person', 'devices': 'Home devices watched', 'child_mode': 'Child mode',
};
const kCheckWords = {
  'C1': 'Every protection surface reported', 'C2': 'Every member covered', 'C3': 'The daily drill found every planted scam',
  'C4': 'Every serious alert was checked by the court', 'C5': 'The background workers are running', 'C6': 'The daily backup is fresh',
};

String _s(dynamic v) => (v ?? '').toString().trim();
List<Map<String, dynamic>> _maps(dynamic v) => ((v is List) ? v : const []).whereType<Map>().map((e) => e.cast<String, dynamic>()).toList();
int _i(dynamic v) => v is num ? v.toInt() : int.tryParse(_s(v)) ?? 0;

/// "04:12" today, "Oct 14, 04:12" on another day, from epoch seconds (or milliseconds, or ISO).
String clockOf(dynamic ts) {
  final d = parseWhen(ts);
  if (d == null) return '';
  final hm = '${d.hour.toString().padLeft(2, '0')}:${d.minute.toString().padLeft(2, '0')}';
  final now = DateTime.now();
  if (d.year == now.year && d.month == now.month && d.day == now.day) return hm;
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  return '${months[d.month - 1]} ${d.day}, $hm';
}

/// The one-line certificate: (title, detail, certified). Only a CERTIFIED verdict from the node yields `certified`.
(String, String, bool) certificateWords(Map<String, dynamic>? card) {
  if (card == null) return ('Checking the certificate…', 'Guardian at home measures protection; the phone never assumes it.', false);
  final verdict = _s(card['verdict']).toUpperCase();
  if (verdict == 'CERTIFIED') {
    final n = (card['checks'] is List && (card['checks'] as List).isNotEmpty) ? (card['checks'] as List).length : 6;
    final when = clockOf(card['checked_at']);
    final seal = _s(card['seal']);
    return ('Protected — checked $n ways${when.isNotEmpty ? ' at $when' : ''}${seal.isNotEmpty ? ', seal ${seal.length > 6 ? seal.substring(0, 6) : seal}' : ''}', '', true);
  }
  final failing = _maps(card['failing']);
  final fix = failing.isNotEmpty ? _s(failing.first['fix']) : '';
  final why = failing.isNotEmpty ? _s(failing.first['why']) : '';
  return ('Not fully protected', fix.isNotEmpty ? fix : why.isNotEmpty ? why : 'One of the checks did not pass. Open to see which.', false);
}

// ------------------------------------------------------------------ Home card
class CertificateCard extends StatefulWidget {
  final Api api; final DateTime? stamp; final void Function(String tab)? onOpenTab;
  const CertificateCard({super.key, required this.api, this.stamp, this.onOpenTab});
  @override
  State<CertificateCard> createState() => _CertificateCardState();
}

class _CertificateCardState extends State<CertificateCard> {
  Map<String, dynamic>? card; String? err;
  @override
  void initState() { super.initState(); _load(); }
  @override
  void didUpdateWidget(CertificateCard old) { super.didUpdateWidget(old); if (old.stamp != widget.stamp) _load(); }
  Future<void> _load() async {
    if (!widget.api.linked) return;
    try { final r = await widget.api.assuranceCard(); if (mounted) setState(() { card = r; err = null; }); }
    catch (e) { if (mounted) setState(() => err = plainError(e)); }
  }
  @override
  Widget build(BuildContext context) {
    if (!widget.api.linked) return const SizedBox.shrink();
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final (title, detail, ok) = certificateWords(card);
    final unknown = card == null;
    final color = ok ? Risk.ok : unknown ? cs.onSurfaceVariant : Risk.caution;
    final sub = unknown && err != null ? 'The certificate could not be fetched: $err' : detail;
    return Padding(padding: const EdgeInsets.only(top: 12), child: Panel(color: color.withValues(alpha: unknown ? .08 : .13),
      onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => CertificateScreen(api: widget.api, onOpenTab: widget.onOpenTab))).then((_) => _load()),
      child: Row(children: [
        Icon(ok ? Icons.workspace_premium_outlined : unknown ? Icons.hourglass_empty : Icons.report_gmailerrorred_outlined, color: color, size: 30), const SizedBox(width: 14),
        Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('Protection certificate', style: t.labelLarge?.copyWith(color: cs.onSurfaceVariant)),
          Text(title, style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800, color: color)),
          if (sub.isNotEmpty) Text(sub, style: t.bodyMedium, maxLines: 3, overflow: TextOverflow.ellipsis),
        ])),
        const Icon(Icons.chevron_right),
      ])));
  }
}

// ------------------------------------------------------------------ the full card
/// A gap's next action opens a screen when the app has one. Tabs (circle, settings, messages, calls) go through
/// [onOpenTab]; everything else is pushed. Unknown names show the words and do nothing more.
Widget? screenForGap(String screen, Api api) {
  final s = screen.toLowerCase();
  if (s.contains('account')) return AccountChecklistScreen(api: api);
  if (s.contains('payee') || s.contains('document') || s.contains('letter')) return PayeesScreen(api: api);
  if (s.contains('check') && s.contains('mail')) return ChecksScreen(api: api);
  if (s.contains('computer') || s.contains('sentinel')) return ProtectedComputersScreen(api: api);
  if (s.contains('device') || s.contains('network')) return HomeDevicesScreen(api: api);
  if (s.contains('money') || s.contains('pay') || s.contains('safeword') || s.contains('safe_word') || s.contains('protect')) return ProtectScreen(api: api);
  if (s.contains('kid') || s.contains('child')) {
    return Scaffold(appBar: AppBar(title: const Text("Child's phone")), body: ListView(padding: const EdgeInsets.all(20), children: [ChildPhonePanel(api: api)]));
  }
  if (s.contains('check') || s.contains('link') || s.contains('browser') || s.contains('extension')) return CheckScreen(api: api);
  return null;
}

String? tabForGap(String screen) {
  final s = screen.toLowerCase();
  if (s.contains('circle') || s.contains('people') || s.contains('verifier') || s.contains('invite')) return 'circle';
  if (s.contains('message') || s.contains('connected')) return 'messages';
  if (s.contains('call')) return 'calls';
  if (s.contains('setting') || s.contains('sim') || s.contains('phone') || s.contains('link')) return 'settings';
  return null;
}

class CertificateScreen extends StatefulWidget {
  final Api api; final void Function(String tab)? onOpenTab;
  const CertificateScreen({super.key, required this.api, this.onOpenTab});
  @override
  State<CertificateScreen> createState() => _CertificateScreenState();
}

class _CertificateScreenState extends State<CertificateScreen> {
  Map<String, dynamic>? card; String? err;
  @override
  void initState() { super.initState(); _load(); }
  Future<void> _load() async {
    try { card = await widget.api.assuranceCard(); err = null; } catch (e) { err = plainError(e); }
    if (mounted) setState(() {});
  }

  void _openGap(Map<String, dynamic> g) {
    final screen = _s(g['screen']);
    if (screen.isEmpty) return;
    final w = screenForGap(screen, widget.api);
    if (w != null) { Navigator.of(context).push(MaterialPageRoute(builder: (_) => w)).then((_) => _load()); return; }
    final tab = tabForGap(screen);
    if (tab != null && widget.onOpenTab != null) { Navigator.of(context).pop(); widget.onOpenTab!(tab); }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final (title, detail, ok) = certificateWords(card);
    final color = ok ? Risk.ok : card == null ? cs.onSurfaceVariant : Risk.caution;
    final checks = _maps(card?['checks']);
    final failing = _maps(card?['failing']);
    final members = _maps((card?['coverage'] as Map?)?['members']);
    final drill = (card?['drill'] as Map?)?.cast<String, dynamic>() ?? const {};
    final court = (card?['court'] as Map?)?.cast<String, dynamic>() ?? const {};
    final seal = _s(card?['seal']);
    return Scaffold(
      appBar: AppBar(title: const Text('Protection certificate')),
      body: RefreshIndicator(onRefresh: _load, child: ListView(padding: const EdgeInsets.fromLTRB(20, 8, 20, 32), children: [
        Panel(color: color.withValues(alpha: .13), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Icon(ok ? Icons.workspace_premium_outlined : Icons.report_gmailerrorred_outlined, color: color, size: 30), const SizedBox(width: 12),
            Expanded(child: Text(title, style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800, color: color))),
          ]),
          if (detail.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 10), child: Text(detail, style: t.bodyLarge)),
          if (card != null) Padding(padding: const EdgeInsets.only(top: 8), child: Text(
              '${ok ? 'Every check passed' : 'Verdict: ${_s(card!['verdict']).isEmpty ? 'not certified' : _s(card!['verdict'])}'}'
              '${clockOf(card!['checked_at']).isNotEmpty ? ' · checked ${clockOf(card!['checked_at'])}' : ''}'
              '${seal.isNotEmpty ? ' · seal $seal' : ''}', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
          if (err != null) ErrorNote(err),
        ])),
        Padding(padding: const EdgeInsets.fromLTRB(4, 12, 4, 0), child: Text(
            'This is a measurement, not a promise: Guardian at home checks its own receipts six ways, plants fake scams every day to see that they are caught, '
            'and asks a separate judge to disprove every serious alert. The seal lets anyone recompute the result.', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),

        if (failing.isNotEmpty) ...[
          const SectionHeader('What to do next'),
          Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: Column(children: [
            for (final f in failing) ListTile(
              leading: const Icon(Icons.arrow_circle_right_outlined, color: Risk.caution),
              title: Text(_s(f['fix']).isNotEmpty ? _s(f['fix']) : _s(f['why']), style: const TextStyle(fontWeight: FontWeight.w600)),
              subtitle: Text([_s(f['check']), if (_s(f['fix']).isNotEmpty) _s(f['why'])].where((x) => x.isNotEmpty).join(' · '))),
          ])),
        ],

        const SectionHeader('The six checks'),
        Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: Column(children: [
          if (card != null && checks.isEmpty) Padding(padding: const EdgeInsets.all(14), child: Text('Guardian at home has not run its checks yet.', style: t.bodyLarge)),
          if (card == null && err == null) const Padding(padding: EdgeInsets.all(14), child: LinearProgressIndicator()),
          for (final c in checks) ListTile(
            leading: Icon(c['ok'] == true ? Icons.check_circle_outline : Icons.cancel_outlined, color: c['ok'] == true ? Risk.ok : Risk.caution),
            title: Text('${_s(c['id']).isNotEmpty ? '${_s(c['id'])} · ' : ''}${_s(c['name']).isNotEmpty ? _s(c['name']) : kCheckWords[_s(c['id'])] ?? 'Check'}', style: const TextStyle(fontWeight: FontWeight.w600)),
            subtitle: _s(c['detail']).isNotEmpty ? Text(_s(c['detail'])) : null),
        ])),

        const SectionHeader('Who is covered'),
        if (card != null && members.isEmpty) Panel(child: Text('No members yet. Link a phone, or set each person\'s type in Circle.', style: t.bodyLarge)),
        for (final m in members) Padding(padding: const EdgeInsets.only(bottom: 10), child: Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Expanded(child: Text(_s(m['label']).isNotEmpty ? _s(m['label']) : _s(m['device']), style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700))),
            if (_s(m['type']).isNotEmpty) Pill(kMemberTypes[_s(m['type'])] ?? _s(m['type']), color: cs.tertiary),
          ]),
          const SizedBox(height: 8),
          CoverageBar(member: m),
          for (final g in _maps(m['gaps'])) InkWell(
            onTap: _s(g['screen']).isNotEmpty ? () => _openGap(g) : null,
            borderRadius: BorderRadius.circular(10),
            child: Padding(padding: const EdgeInsets.symmetric(vertical: 6), child: Row(children: [
              const Icon(Icons.arrow_circle_right_outlined, size: 20, color: Risk.caution), const SizedBox(width: 8),
              Expanded(child: Text(_s(g['text']).isNotEmpty ? _s(g['text']) : (kLayerWords[_s(g['layer'])] ?? _s(g['layer'])), style: t.bodyMedium)),
              if (_s(g['screen']).isNotEmpty) const Icon(Icons.chevron_right, size: 18),
            ]))),
        ]))),

        const SectionHeader('Daily drill'),
        Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(drill.isEmpty ? 'No drill has run yet.' : drill['pass'] == true ? 'Every planted scam was caught' : 'A planted scam was missed',
              style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700, color: drill.isEmpty ? null : drill['pass'] == true ? Risk.ok : Risk.caution)),
          const SizedBox(height: 4),
          Text(drill.isEmpty
              ? 'Every day Guardian at home plants a few obviously fake scams (a text, a letter, a gaming site, a remote-control tool) and checks that each one is caught. Nothing synthetic ever reaches a person.'
              : 'Planted ${_i(drill['planted'])}, found ${_i(drill['found'])}${_i(drill['cured']) > 0 ? ', ${_i(drill['cured'])} caught on the second try' : ''}'
                '${clockOf(drill['ts']).isNotEmpty ? ' · ran ${clockOf(drill['ts'])}' : ''}', style: t.bodyMedium),
        ])),

        const SectionHeader('Courts'),
        Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('Every serious alert goes to a separate judge who tries to disprove it before it reaches you.', style: t.bodyMedium),
          const SizedBox(height: 10),
          Row(children: [
            Expanded(child: _Count('Verified', _i(court['verified']), Risk.ok)),
            Expanded(child: _Count('Possible', _i(court['conditional']), Risk.caution)),
            Expanded(child: _Count('Refuted', _i(court['refuted']), cs.onSurfaceVariant)),
          ]),
        ])),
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
      Text(label, style: t.bodySmall?.copyWith(color: Theme.of(context).colorScheme.onSurfaceVariant)),
    ]);
  }
}

/// Applicable layers covered, as a bar with the percentage. `covered`/`applicable` may be counts or lists.
class CoverageBar extends StatelessWidget {
  final Map<String, dynamic> member;
  const CoverageBar({super.key, required this.member});
  static int percentOf(Map<String, dynamic> m) {
    if (m['percent'] is num) return (m['percent'] as num).round().clamp(0, 100);
    final cov = m['covered'], app = m['applicable'];
    final c = cov is List ? cov.length : _i(cov), a = app is List ? app.length : _i(app);
    return a <= 0 ? 0 : (100 * c / a).round().clamp(0, 100);
  }
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final p = percentOf(member);
    final color = p >= 100 ? Risk.ok : p >= 50 ? Risk.caution : Risk.warning;
    final bar = ClipRRect(borderRadius: BorderRadius.circular(6), child: LinearProgressIndicator(value: p / 100, minHeight: 8, color: color, backgroundColor: color.withValues(alpha: .15)));
    final label = Text('$p% covered', style: t.labelLarge?.copyWith(fontWeight: FontWeight.w700, color: color));
    if (largeText(context)) return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [label, const SizedBox(height: 4), bar]);
    return Row(children: [Expanded(child: bar), const SizedBox(width: 10), label]);
  }
}

// ------------------------------------------------------------------ Circle: member type
class MemberTypeChip extends StatelessWidget {
  final String? type; final void Function(String type)? onPick;
  const MemberTypeChip({super.key, required this.type, this.onPick});
  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final known = type != null && kMemberTypes.containsKey(type);
    return ActionChip(
      avatar: Icon(known ? Icons.person_outline : Icons.help_outline, size: 18, color: cs.onTertiaryContainer),
      label: Text(known ? kMemberTypes[type]! : 'Who is this?'),
      backgroundColor: cs.tertiaryContainer, labelStyle: TextStyle(color: cs.onTertiaryContainer, fontWeight: FontWeight.w600),
      onPressed: onPick == null ? null : () async {
        final picked = await showMemberTypePicker(context, current: type);
        if (picked != null) onPick!(picked);
      });
  }
}

Future<String?> showMemberTypePicker(BuildContext context, {String? current}) => showModalBottomSheet<String>(context: context, showDragHandle: true, isScrollControlled: true,
    builder: (c) => SafeArea(child: SingleChildScrollView(padding: const EdgeInsets.fromLTRB(8, 0, 8, 16), child: Column(mainAxisSize: MainAxisSize.min, children: [
      Padding(padding: const EdgeInsets.fromLTRB(16, 0, 16, 8), child: Text('Who uses this phone?', style: Theme.of(c).textTheme.titleLarge?.copyWith(fontWeight: FontWeight.w700))),
      for (final e in kMemberTypes.entries) ListTile(
        leading: Icon(current == e.key ? Icons.radio_button_checked : Icons.radio_button_off),
        title: Text(e.value, style: const TextStyle(fontWeight: FontWeight.w600)),
        subtitle: Text(kMemberTypeHelp[e.key] ?? ''),
        onTap: () => Navigator.pop(c, e.key)),
    ]))));

// ------------------------------------------------------------------ Admin → Log: courts
class CourtsSection extends StatefulWidget {
  final AdminApi admin; final void Function(String) say;
  const CourtsSection({super.key, required this.admin, required this.say});
  @override
  State<CourtsSection> createState() => _CourtsSectionState();
}

class _CourtsSectionState extends State<CourtsSection> {
  Map<String, dynamic>? court; String? err; bool drilling = false;
  @override
  void initState() { super.initState(); _load(); }
  Future<void> _load() async {
    try { court = await widget.admin.courtLedger(); err = null; } catch (e) { err = plainError(e); }
    if (mounted) setState(() {});
  }
  Future<void> _drill() async {
    setState(() => drilling = true);
    try {
      final r = await widget.admin.runDrill();
      final planted = _i(r['planted']), found = _i(r['found']), cured = _i(r['cured']);
      widget.say(r['pass'] == true ? 'Drill passed: $found of $planted planted scams caught${cured > 0 ? ' ($cured on the second try)' : ''}.'
          : 'Drill: $found of $planted caught. ${_s(r['message']).isNotEmpty ? _s(r['message']) : 'Something was missed; see the certificate.'}');
    } catch (e) { widget.say(plainError(e)); }
    if (mounted) setState(() => drilling = false);
    _load();
  }
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final ledger = _maps(court?['ledger']);
    final counts = (court?['counts'] as Map?)?.cast<String, dynamic>() ?? const {};
    int n(String v) {
      for (final k in [v, v.toUpperCase(), v.toLowerCase()]) { if (counts[k] is num) return (counts[k] as num).toInt(); }
      return ledger.where((e) => _s(e['verdict']).toUpperCase() == v.toUpperCase()).length;
    }
    final refuted = ledger.where((e) => _s(e['verdict']).toUpperCase() == 'REFUTED').toList();
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      const SectionHeader('Courts'),
      Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('Every serious alert is judged by a separate court that tries to disprove it. Refuted claims are never pushed; they are kept here as the credibility record.', style: t.bodySmall),
        const SizedBox(height: 10),
        if (err != null) ErrorNote(err),
        Row(children: [
          Expanded(child: _Count('Verified', n('verified'), Risk.ok)),
          Expanded(child: _Count('Conditional', n('conditional'), Risk.caution)),
          Expanded(child: _Count('Refuted', n('refuted'), cs.onSurfaceVariant)),
        ]),
        const SizedBox(height: 10),
        FilledButton.tonalIcon(onPressed: drilling ? null : _drill, icon: const Icon(Icons.science_outlined), label: Text(drilling ? 'Running the drill…' : 'Run a drill now')),
      ])),
      if (refuted.isNotEmpty) SectionHeader('Refuted (${refuted.length})'),
      for (final e in refuted.take(30)) Panel(padding: const EdgeInsets.symmetric(vertical: 2), child: ListTile(
        title: Text(_s(e['claim']).isNotEmpty ? _s(e['claim']) : _s(e['category']), style: const TextStyle(fontWeight: FontWeight.w600)),
        subtitle: Text('${_s(e['basis']).isNotEmpty ? _s(e['basis']) : 'no basis recorded'} · ${_s(e['category'])} · ${timeAgo(e['ts'] is num ? e['ts'] as num : null)}'),
        trailing: Pill(e['pushed'] == true ? 'pushed' : 'not pushed', color: cs.onSurfaceVariant))),
    ]);
  }
}

// ------------------------------------------------------------------ flags on launch
/// Tell the node what this phone has switched on. Each answer is read from where it lives: the call-screening role
/// from Android, message checking from the notification listener, SIM alerts and the accessibility watch from the
/// native guard, child mode from the kids profile mirrored in prefs. The extension is not known from a phone.
Future<Map<String, bool>> gatherFlags({required MessageStore messages, CallerId? callerId}) async {
  var callsOn = false;
  try { callsOn = callerId == null ? false : await callerId.enabled; } catch (_) {}
  final sim = await PhoneGuard.simStatus();
  final access = await PhoneGuard.accessibilityWatchOn();
  var child = false;
  try { child = (await SharedPreferences.getInstance()).getBool(kChildModePref) ?? false; } catch (_) {}
  return {
    'calls_on': callsOn, 'messages_on': messages.enabled, 'sim_alerts_on': sim.on && sim.permitted,
    'accessibility_watch_on': access, 'child_mode': child, 'extension_on': false,
  };
}

Future<void> postLaunchFlags(Api api, {required MessageStore messages, CallerId? callerId}) async {
  if (!api.linked) return;
  try { await api.postFlags(await gatherFlags(messages: messages, callerId: callerId)); } catch (_) { /* the node measures again next launch */ }
}
