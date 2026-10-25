// Part 7 (CONTRACT-PART7.md, phone): Protect → "My exposure", a self-check of the member's OWN exposed information with
// the steps to fix each thing. It is never a people-search tool:
//   • only "Add what to check" for yourself — the node ties every identifier to this phone's member;
//   • identifiers are shown masked (b•••@gmail.com, •••-0142), and masked again here if a reply ever carries more;
//   • there is no free-text "search a person" anywhere;
//   • people-search sites are links the person opens and marks; Guardian never searches them;
//   • "Let my circle check my exposure" is the member's own switch.
// The server (exposure.py) is built in parallel, so every reply is read defensively: a missing key is a calm blank.
import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:url_launcher/url_launcher.dart';
import '../api.dart';
import 'exposure_tools.dart';
import 'levels.dart';
import 'models.dart';
import 'covered.dart';
import 'optout.dart';
import 'presence.dart';
import 'ui.dart';

/// Opens a link outside the app. Tests hand in a fake.
typedef LinkOpener = Future<bool> Function(Uri uri);
Future<bool> openOutside(Uri u) async { try { return await launchUrl(u, mode: LaunchMode.externalApplication); } catch (_) { return false; } }

/// Only real web links are ever opened.
Uri? webLink(dynamic v) {
  final u = Uri.tryParse(str(v));
  return u != null && (u.scheme == 'https' || u.scheme == 'http') && u.host.isNotEmpty ? u : null;
}

// ------------------------------------------------------------------ identifiers
const kIdentifierKinds = {
  'email': ('Email', Icons.alternate_email), 'phone': ('Phone number', Icons.phone_outlined), 'username': ('Username', Icons.badge_outlined),
  'name': ('Name', Icons.person_outline), 'city_state': ('City', Icons.location_city_outlined),
};
String identifierKindWord(String k) => kIdentifierKinds[k]?.$1 ?? (k.isEmpty ? 'Detail' : k.replaceAll('_', ' '));

/// Masks an identifier for display: b•••@gmail.com, •••-0142, j•••s, M••• J•••. Already-masked text is left alone.
String maskIdentifier(String kind, String value) {
  final v = value.trim();
  if (v.isEmpty) return '';
  if (v.contains('•') || v.contains('*')) return v;
  switch (kind) {
    case 'email':
      final at = v.lastIndexOf('@');
      return at <= 0 ? '•••' : '${v[0]}•••${v.substring(at)}';
    case 'phone':
      final d = v.replaceAll(RegExp(r'\D'), '');
      return d.length >= 4 ? '•••-${d.substring(d.length - 4)}' : '•••';
    case 'username':
      final u = v.startsWith('@') ? v.substring(1) : v;
      if (u.isEmpty) return '•••';
      return u.length <= 2 ? '${u[0]}•••' : '${u[0]}•••${u[u.length - 1]}';
    case 'name':
      return v.split(RegExp(r'\s+')).where((p) => p.isNotEmpty).map((p) => '${p[0]}•••').join(' ');
    default:
      return v;   // a city and state is not an identifier on its own
  }
}

class ExposureIdentifier {
  final String id, kind, label, how; final bool verified;
  const ExposureIdentifier({required this.id, required this.kind, required this.label, required this.verified, required this.how});
  factory ExposureIdentifier.fromMap(Map<String, dynamic> m) {
    final kind = str(m['kind']).toLowerCase();
    return ExposureIdentifier(id: str(m['id']), kind: kind, label: maskIdentifier(kind, str(m['label'] ?? m['masked'])),
        verified: m['verified'] == true || m['verified'] == 1, how: str(m['verified_how'] ?? m['how']).toLowerCase());
  }
  bool get selfDeclared => how.contains('self');
  /// An email waiting for the 6-digit code.
  bool get awaitingCode => kind == 'email' && !verified && !selfDeclared;
  String get statusWords {
    if (kind != 'email') return 'Used only to fill in links you open';
    if (selfDeclared) return 'Breach check only (not confirmed as yours)';
    if (!verified) return 'Waiting for the code from the email';
    return how.contains('mail') ? 'Confirmed by your linked mailbox' : 'Confirmed as yours';
  }
}

// ------------------------------------------------------------------ findings
enum ExpSeverity { high, medium, low }

ExpSeverity severityOf(dynamic v) {
  final n = numOf(v);
  if (v is num || (n != null && str(v).isNotEmpty && RegExp(r'^\d').hasMatch(str(v)))) {
    final x = n!.toDouble();
    if (x > 3) return x >= 70 ? ExpSeverity.high : x >= 40 ? ExpSeverity.medium : ExpSeverity.low;
    return x >= 3 ? ExpSeverity.high : x >= 2 ? ExpSeverity.medium : ExpSeverity.low;
  }
  return switch (str(v).toLowerCase()) {
    'critical' || 'high' || 'urgent' || 'red' || 'severe' => ExpSeverity.high,
    'medium' || 'moderate' || 'amber' || 'warn' || 'warning' => ExpSeverity.medium,
    _ => ExpSeverity.low };
}

extension ExpSeverityLook on ExpSeverity {
  Level get level => switch (this) { ExpSeverity.high => Level.block, ExpSeverity.medium => Level.confirm, ExpSeverity.low => Level.notify };
  String get words => switch (this) { ExpSeverity.high => 'Act now', ExpSeverity.medium => 'Fix soon', ExpSeverity.low => 'Good to tidy up' };
}

/// Kind → (heading, icon, order).
const kFindingKinds = {
  'paste': ('Posted publicly', Icons.content_paste_off_outlined, 0),
  'breach': ('Data breaches', Icons.lock_open_outlined, 1),
  'profile': ('Accounts using your username or email', Icons.account_circle_outlined, 2),
  'broker': ('People-search sites', Icons.person_search_outlined, 3),
  'search': ('Search results', Icons.travel_explore_outlined, 4),
  'account': ('Your accounts', Icons.manage_accounts_outlined, 5),
  'phone': ('Your phone number', Icons.phonelink_lock_outlined, 6),
  'google': ('Google', Icons.g_mobiledata, 7),
  'credit': ('Credit', Icons.credit_score_outlined, 8),
  'gov': ('Government records', Icons.account_balance_outlined, 9),
};
(String, IconData, int) findingKind(String k) => kFindingKinds[k] ?? ('Other', Icons.info_outline, 99);

class ExposureLink { final String label; final Uri uri; const ExposureLink(this.label, this.uri); }

Map<String, dynamic> _details(dynamic v) {
  if (v is Map) return v.cast<String, dynamic>();
  if (v is String && v.trim().startsWith('{')) { try { return mapOf(jsonDecode(v)); } catch (_) {} }
  return <String, dynamic>{};
}

List<String> _steps(dynamic v) {
  if (v is String) return v.trim().isEmpty ? const [] : [v.trim()];
  return ((v is List) ? v : const []).map((e) => e is Map ? str(e['text'] ?? e['step'] ?? e['title'] ?? e['label']) : str(e)).where((s) => s.isNotEmpty).toList();
}

/// The plain steps when the node sent none (the same advice as the contract's remediation text).
List<String> defaultSteps(String kind) => switch (kind) {
  'paste' => const ['Do this today: change the password for that site.', 'Turn on 2-step sign-in there.',
      'If you used the same password anywhere else, change it there too.'],
  'breach' => const ['Change the password for that site.', 'Turn on 2-step sign-in there.',
      'If you used the same password anywhere else, change it there too.'],
  'profile' => const ['Is this your account? If you no longer use it, delete it.', 'If it is not yours, tap "Not me".'],
  'broker' => const ['Open the site and find your listing.', 'Ask the site to remove it on its opt-out page.', 'Check back in a few weeks that it is gone.'],
  _ => const ['Open the link and follow the steps on that page.'],
};

class ExposureFinding {
  final String id, kind, title, site, status, identifierLabel; final ExpSeverity severity; final DateTime? found;
  final List<String> steps; final List<ExposureLink> links;
  const ExposureFinding({required this.id, required this.kind, required this.title, required this.site, required this.status,
      required this.identifierLabel, required this.severity, required this.found, required this.steps, required this.links});

  factory ExposureFinding.fromMap(Map<String, dynamic> m) {
    final d = _details(m['details'] ?? m['details_json']);
    final kind = str(m['kind']).toLowerCase();
    final site = str(m['site'] ?? m['source_name'] ?? d['site'] ?? d['name'] ?? m['source'] ?? m['source_id']);
    final rem = m['remediation'] ?? d['remediation'];
    var steps = _steps(m['steps'] ?? d['steps'] ?? (rem is Map ? rem['steps'] : rem));
    if (steps.isEmpty) steps = defaultSteps(kind);
    final links = <ExposureLink>[];
    void add(String label, dynamic url) {
      final u = webLink(url);
      if (u != null && !links.any((l) => l.uri.toString() == u.toString())) links.add(ExposureLink(label, u));
    }
    for (final src in [m['links'], d['links'], if (rem is Map) rem['links']]) {
      for (final l in maps(src)) { add(str(l['label'] ?? l['title'] ?? l['name']).isEmpty ? 'Open the page' : str(l['label'] ?? l['title'] ?? l['name']), l['url'] ?? l['href']); }
    }
    for (final k in const [('fix_url', 'Open the fix page'), ('security_url', "Open the site's security page"), ('password_url', 'Change the password there'),
        ('delete_url', 'Delete the account'), ('deletion_url', 'Delete the account'), ('optout_url', 'Open the opt-out page')]) {
      add(k.$2, m[k.$1] ?? d[k.$1]);
    }
    add(kind == 'profile' ? 'See the account' : kind == 'broker' ? 'See the listing' : 'Open the site', m['url'] ?? d['url']);
    return ExposureFinding(
      id: str(m['id']), kind: kind, site: site,
      title: str(m['title']).isNotEmpty ? str(m['title']) : site.isNotEmpty ? site : findingKind(kind).$1,
      status: str(m['status']).toLowerCase().isEmpty ? 'open' : str(m['status']).toLowerCase(),
      identifierLabel: _maskAny(str(m['identifier_kind'] ?? d['identifier_kind']).toLowerCase(), str(m['identifier_label'] ?? d['identifier_label'])),
      severity: severityOf(m['severity'] ?? d['severity']), found: whenOf(m['found_ts'] ?? m['found'] ?? m['ts']), steps: steps, links: links);
  }

  bool get isOpen => status == 'open' || status == 'fixing' || status == 'new';
  String get statusWords => switch (status) { 'fixing' => 'Working on it', 'fixed' => 'Done', 'ignored' => 'Dismissed', _ => '' };
}

/// A finding's identifier label, masked even when the reply does not say what kind it is.
String _maskAny(String kind, String label) => maskIdentifier(kind.isNotEmpty ? kind : label.contains('@') ? 'email' : RegExp(r'\d{4}').hasMatch(label) ? 'phone' : '', label);

class NextStep {
  final String text, findingId, action, identifierId; final Uri? link;
  const NextStep(this.text, this.findingId, this.link, {this.action = '', this.identifierId = ''});
  bool get tappable => findingId.isNotEmpty || link != null || action.isNotEmpty;
}

class ExposureView {
  final int? score; final Map<String, num> summary; final List<ExposureIdentifier> identifiers; final List<ExposureFinding> findings;
  final List<NextStep> nextSteps; final DateTime? lastScan; final bool circleOk;
  const ExposureView({this.score, this.summary = const {}, this.identifiers = const [], this.findings = const [], this.nextSteps = const [],
      this.lastScan, this.circleOk = false});

  factory ExposureView.fromMap(Map<String, dynamic> r) {
    final sum = <String, num>{};
    mapOf(r['summary']).forEach((k, v) { final n = v is num ? v : (v is List ? v.length : null); if (n != null) sum[k] = n; });
    final steps = <NextStep>[];
    for (final e in (r['next_steps'] is List ? r['next_steps'] as List : const [])) {
      if (e is Map) {
        final text = str(e['text'] ?? e['title'] ?? e['step'] ?? e['label']);
        if (text.isNotEmpty) {
          steps.add(NextStep(text, str(e['finding_id'] ?? e['finding']), webLink(e['url']),
              action: str(e['action']).toLowerCase(), identifierId: str(e['identifier_id'])));
        }
      } else if (str(e).isNotEmpty) { steps.add(NextStep(str(e), '', null)); }
    }
    final consent = r['consent'];
    final s = numOf(r['score']);
    final last = r['last_scan'];
    return ExposureView(
      score: s?.round().clamp(0, 100).toInt(), summary: sum,
      identifiers: maps(r['identifiers']).map(ExposureIdentifier.fromMap).toList(),
      findings: maps(r['findings']).map(ExposureFinding.fromMap).toList(),
      nextSteps: steps.take(3).toList(),
      lastScan: whenOf(last is Map ? (last['ts'] ?? last['finished'] ?? last['started']) : last),
      circleOk: r['circle_ok'] == true || consent == true || (consent is Map && consent['circle_ok'] == true));
  }

  List<ExposureFinding> get open => findings.where((f) => f.isOpen).toList();
  int get openCount => open.length;
  bool get anyHigh => open.any((f) => f.severity == ExpSeverity.high);
}

Color scoreColor(int? s) => s == null ? Level.notify.accent : s >= 80 ? Level.auto.accent : s >= 50 ? Level.confirm.accent : Level.block.accent;

// ------------------------------------------------------------------ scan progress
/// 0..1 from {progress: 0.4 | 40} or {done, total} or {checked, of}; null when unknown.
double? scanProgressOf(Map<String, dynamic> s) {
  final pr = s['progress'];
  if (pr is Map) return scanProgressOf(pr.cast<String, dynamic>());
  final p = pr is num ? pr : s['percent'] is num ? s['percent'] as num : null;
  if (p != null) return (p > 1 ? p / 100 : p).clamp(0, 1).toDouble();
  final done = numOf(s['done_steps'] ?? s['checked'] ?? s['completed'] ?? (s['done'] is num ? s['done'] : null));
  final total = numOf(s['total'] ?? s['steps'] ?? s['of']);
  if (done != null && total != null && total > 0) return (done / total).clamp(0, 1).toDouble();
  return null;
}

bool scanFinished(Map<String, dynamic> s) {
  if (s['done'] == true || s['finished'] == true || s['complete'] == true) return true;
  final st = str(s['status'] ?? s['state']).toLowerCase();
  if (const {'done', 'finished', 'complete', 'completed', 'error', 'failed', 'ok'}.contains(st)) return true;
  return s['finished_ts'] != null || s['finished'] is num || s['result'] is Map;
}

// ------------------------------------------------------------------ the screen
class ExposureScreen extends StatefulWidget {
  final Api api; final LinkOpener? opener;
  /// How often a running scan is asked how it is going.
  final Duration pollEvery;
  const ExposureScreen({super.key, required this.api, this.opener, this.pollEvery = const Duration(milliseconds: 1500)});
  @override
  State<ExposureScreen> createState() => _ExposureScreenState();
}

class _ExposureScreenState extends State<ExposureScreen> {
  ExposureView? v; List<Map<String, dynamic>>? brokers; String? err;
  bool scanning = false, consentBusy = false; double? scanP; String scanLine = '';
  LinkOpener get _opener => widget.opener ?? openOutside;

  @override
  void initState() { super.initState(); _load(); }

  Future<void> _load() async {
    if (!widget.api.linked) { if (mounted) setState(() => err = 'This phone is not linked to Security Center.'); return; }
    try {
      final r = ExposureView.fromMap(await widget.api.exposure());
      List<Map<String, dynamic>>? b;
      try { b = listIn(await widget.api.exposureBrokers(), const ['brokers', 'sites', 'items']); } catch (_) {}
      if (mounted) setState(() { v = r; brokers = b; err = null; });
    } catch (e) { if (mounted) setState(() => err = e.toString()); }
  }

  Future<void> _scan() async {
    if (scanning) return;
    setState(() { scanning = true; scanP = null; scanLine = 'Starting the check…'; });
    try {
      final r = await widget.api.exposureScan();
      final id = str(r['scan_id'] ?? r['id']);
      if (id.isNotEmpty && !scanFinished(r)) {
        final deadline = DateTime.now().add(const Duration(minutes: 6));
        var misses = 0;
        while (mounted && DateTime.now().isBefore(deadline)) {
          await Future.delayed(widget.pollEvery);
          Map<String, dynamic> s;
          try { s = await widget.api.exposureScanStatus(id); misses = 0; } catch (_) { if (++misses >= 3) break; continue; }
          if (!mounted) return;
          setState(() {
            scanP = scanProgressOf(s);
            final line = str(s['message'] ?? s['step'] ?? s['current']);
            if (line.isNotEmpty) {
              scanLine = line;
            } else if (scanP != null) {
              scanLine = 'Checking… ${(scanP! * 100).round()}%';
            }
          });
          if (scanFinished(s)) {
            final e = str(s['error']);
            if (e.isNotEmpty && mounted) say(context, e);
            break;
          }
        }
      }
      if (mounted) say(context, 'Check finished.');
    } catch (e) { if (mounted) say(context, e.toString()); }
    if (mounted) setState(() { scanning = false; scanP = null; });
    await _load();
  }

  Future<void> _consent(bool on) async {
    final before = v;
    if (before == null || consentBusy) return;
    setState(() { consentBusy = true; v = ExposureView(score: before.score, summary: before.summary, identifiers: before.identifiers, findings: before.findings,
        nextSteps: before.nextSteps, lastScan: before.lastScan, circleOk: on); });
    try {
      // Part 8B: switching it on means every verifier may check you, so it needs the fingerprint; switching off never does
      String? tok;
      if (on) {
        tok = await Presence.instance.token(context, widget.api, 'covered_consent', why: 'Let every verifier in your circle check your exposure');
        if (tok == null) { if (mounted) setState(() { v = before; consentBusy = false; }); return; }
      }
      await widget.api.exposureConsent(on, presence: tok);
      if (mounted) say(context, on ? 'Every verifier in your circle can now run a check for you. You are told each time.' : 'Only you can check your exposure now.');
    } catch (e) {
      if (mounted) { setState(() => v = before); say(context, e.toString()); }
    }
    if (mounted) setState(() => consentBusy = false);
  }

  Future<void> _remove(ExposureIdentifier i) async {
    final sure = await showDialog<bool>(context: context, builder: (d) => AlertDialog(
      title: Text('Stop checking ${i.label.isEmpty ? 'this' : i.label}?'),
      content: const Text('Guardian forgets it, and what was found for it.'),
      actions: [TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')),
                FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Remove'))]));
    if (sure != true || !mounted) return;
    try { await widget.api.exposureRemove(i.id); } catch (e) { if (mounted) say(context, e.toString()); }
    await _load();
  }

  Future<void> _code(ExposureIdentifier i) async {
    final ok = await askEmailCode(context, widget.api, i.id, i.label);
    if (ok) await _load();
  }

  Future<void> _add([String kind = 'email']) async {
    final added = await push<bool>(context, AddExposureScreen(api: widget.api, initialKind: kind));
    if (added == true) await _load();
  }

  Future<void> _finding(ExposureFinding f) async {
    final changed = await showFindingSheet(context, widget.api, f, opener: _opener);
    if (changed) await _load();
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final x = v;
    final children = <Widget>[];
    if (x == null && err == null) {
      children.addAll([Skeleton.card(lines: 3), const SizedBox(height: Gap.m), Skeleton.card()]);
    } else if (x == null) {
      children.add(G2Card(child: EmptyState(icon: Icons.cloud_off_outlined, title: "Couldn't load your exposure", body: err, action: 'Try again', onAction: _load)));
    } else {
      // ---- score
      final s = x.score;
      children.add(G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Ring(value: (s ?? 0) / 100, color: scoreColor(s), size: 96, stroke: 10, center: Column(mainAxisSize: MainAxisSize.min, children: [
            Text(s == null ? '–' : '$s', key: const ValueKey('exposure-score'), style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800)),
            Text('of 100', style: t.labelSmall?.copyWith(color: cs.onSurfaceVariant)),
          ])),
          const SizedBox(width: Gap.l),
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(x.identifiers.isEmpty ? 'Nothing checked yet' : x.openCount == 0 ? 'Nothing open right now' : '${x.openCount} thing${x.openCount == 1 ? '' : 's'} to fix',
                style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
            const SizedBox(height: 2),
            Text(s == null ? '100 means nothing about you was found exposed.' : s >= 80 ? 'Good. Keep it that way.' : s >= 50 ? 'Some of your details are out there.' : 'Quite a lot of your details are out there.',
                style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
            if (x.lastScan != null) Text('Last checked ${agoOf(x.lastScan)}', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
          ])),
        ]),
        if (x.summary.isNotEmpty) ...[
          const SizedBox(height: Gap.m),
          Wrap(spacing: Gap.s, runSpacing: Gap.s, children: [
            for (final e in const [('breaches', 'Breaches'), ('pastes', 'Pastes'), ('brokers_open', 'People-search'), ('profiles', 'Accounts'), ('fixed', 'Fixed')])
              if (x.summary[e.$1] != null) _Count('${x.summary[e.$1]!.round()}', e.$2),
          ]),
        ],
        const SizedBox(height: Gap.m),
        if (scanning) ...[
          Bar(value: scanP ?? 0.05, color: cs.primary),
          if (scanP == null) const Padding(padding: EdgeInsets.only(top: 4), child: LinearProgressIndicator(minHeight: 3)),
          Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text(scanLine, key: const ValueKey('exposure-scan-line'), style: t.bodyMedium)),
        ] else SizedBox(width: double.infinity, child: FilledButton.icon(key: const ValueKey('exposure-scan'),
            onPressed: x.identifiers.isEmpty ? null : _scan, icon: const Icon(Icons.radar), label: const Text('Scan now'))),
        if (x.identifiers.isEmpty) Padding(padding: const EdgeInsets.only(top: Gap.s),
            child: Text('Add your email first, then Guardian can check it.', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
      ])));

      // ---- most important next
      if (x.nextSteps.isNotEmpty) {
        children.add(const G2Section('Most important first'));
        children.add(G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
          for (var i = 0; i < x.nextSteps.length; i++) G2Row(dense: true,
            leading: CircleAvatar(radius: 14, backgroundColor: cs.primaryContainer, child: Text('${i + 1}', style: TextStyle(color: cs.onPrimaryContainer, fontWeight: FontWeight.w800))),
            title: x.nextSteps[i].text,
            trailing: x.nextSteps[i].tappable ? const Icon(Icons.chevron_right) : null,
            onTap: () => _nextStep(x, x.nextSteps[i])),
        ])));
      }

      // ---- what's exposed, by kind
      children.add(const G2Section("What's exposed"));
      final open = x.open..sort((a, b) => a.severity.index - b.severity.index);
      if (open.isEmpty) {
        children.add(G2Card(child: Row(children: [
          IconTile(Icons.verified_user_outlined, color: Level.auto.ink(context)), const SizedBox(width: Gap.m),
          Expanded(child: Text(x.identifiers.isEmpty ? 'Add what to check below, then tap Scan now.' : 'Nothing open. Guardian checks again every month and tells you if something new turns up.',
              style: t.bodyLarge)),
        ])));
      } else {
        final kinds = open.map((f) => f.kind).toSet().toList()..sort((a, b) => findingKind(a).$3 - findingKind(b).$3);
        for (final k in kinds) {
          final items = open.where((f) => f.kind == k).toList();
          final info = findingKind(k);
          children.add(Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: G2Card(padding: const EdgeInsets.fromLTRB(Gap.l, Gap.m, Gap.l, Gap.s), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(children: [Icon(info.$2, color: cs.primary), const SizedBox(width: Gap.s),
              Expanded(child: Text(info.$1, style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800))),
              Text('${items.length}', style: t.titleSmall?.copyWith(color: cs.onSurfaceVariant))]),
            for (final f in items) G2Row(key: ValueKey('finding-${f.id}'), onTap: () => _finding(f),
              leading: StatusDot(f.severity.level.accent, size: 12),
              title: f.title,
              subtitle: [f.severity.words, if (f.identifierLabel.isNotEmpty) f.identifierLabel, if (f.found != null) 'found ${agoOf(f.found)}', if (f.statusWords.isNotEmpty) f.statusWords].join(' · '),
              trailing: const Icon(Icons.chevron_right)),
          ]))));
        }
      }
      final done = x.findings.where((f) => !f.isOpen).toList();
      if (done.isNotEmpty) {
        children.add(G2Card(padding: EdgeInsets.zero, child: ExpansionTile(shape: const Border(), collapsedShape: const Border(),
          leading: Icon(Icons.task_alt, color: Level.auto.ink(context)),
          title: Text('Done and dismissed (${done.length})', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
          children: [for (final f in done) ListTile(title: Text(f.title), subtitle: Text(f.statusWords), onTap: () => _finding(f))])));
      }

      // ---- people-search sites
      children.add(G2Section('People-search sites', action: 'Open the list', onAction: _openBrokers));
      children.add(_BrokerSummary(brokers: brokers, onTap: _openBrokers));
      // Part 7B: "Opt me out" — Guardian writes the removal letters, the member sends them from their own email
      children.add(Padding(padding: const EdgeInsets.only(top: Gap.m), child: OptoutEntryCard(onTap: _openOptout)));

      // ---- what Guardian checks
      children.add(G2Section('What Guardian checks', action: 'Add', onAction: _add));
      children.add(G2Card(padding: const EdgeInsets.fromLTRB(Gap.l, Gap.s, Gap.l, Gap.m), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        if (x.identifiers.isEmpty) Padding(padding: const EdgeInsets.symmetric(vertical: Gap.s),
            child: Text('Nothing yet. Add your own email, phone, usernames, and your name and city.', style: t.bodyMedium)),
        for (final i in x.identifiers) G2Row(key: ValueKey('ident-${i.id}'),
          leading: IconTile(kIdentifierKinds[i.kind]?.$2 ?? Icons.label_outline, color: cs.primary, size: 38),
          title: i.label.isEmpty ? identifierKindWord(i.kind) : i.label,
          subtitle: '${identifierKindWord(i.kind)} · ${i.statusWords}',
          trailing: Row(mainAxisSize: MainAxisSize.min, children: [
            if (i.awaitingCode) TextButton(onPressed: () => _code(i), child: const Text('Enter code')),
            IconButton(tooltip: 'Stop checking', onPressed: () => _remove(i), icon: const Icon(Icons.delete_outline)),
          ])),
        const SizedBox(height: Gap.s),
        OutlinedButton.icon(key: const ValueKey('exposure-add'), onPressed: _add, icon: const Icon(Icons.add), label: const Text('Add what to check')),
      ])));

      // ---- tools that run on this phone only, and the guides
      children.add(const G2Section('Check it yourself'));
      children.add(TileGrid(min: 160, children: [
        _ToolTile(Icons.password, 'Is my password leaked?', 'Checked on this phone only', () => push(context, const PasswordCheckScreen())),
        _ToolTile(Icons.phone_forwarded_outlined, 'Call forwarding', 'Is someone getting my calls?', () => push(context, const ForwardingCheckScreen())),
        _ToolTile(Icons.image_search, 'A photo before posting', 'Where and when it was taken', () => push(context, const PhotoMetaScreen())),
        _ToolTile(Icons.checklist_rtl, 'Lock-down guides', 'Google, Apple ID, passwords', () => push(context, GuidesScreen(api: widget.api, opener: _opener))),
      ]));

      // ---- consent
      children.add(const G2Section('Your circle'));
      children.add(G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        SwitchListTile(key: const ValueKey('exposure-consent'), contentPadding: EdgeInsets.zero,
          title: Text('Let my circle check my exposure', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
          subtitle: const Text('Every verifier in your trusted circle can run a check for you. You are told each time, and nobody can add details for you.'),
          value: x.circleOk, onChanged: consentBusy ? null : _consent),
        G2Row(key: const ValueKey('exposure-who-may'), dense: true, leading: Icon(Icons.how_to_reg_outlined, color: cs.primary), title: 'Choose exactly who may check me',
            trailing: const Icon(Icons.chevron_right), onTap: () async { await push(context, WhoMayCheckMeScreen(api: widget.api)); await _load(); }),
        G2Row(key: const ValueKey('exposure-check-family'), dense: true, leading: Icon(Icons.person_search_outlined, color: cs.primary), title: 'Check a family member',
            trailing: const Icon(Icons.chevron_right), onTap: () => push(context, FamilyChecksScreen(api: widget.api, opener: widget.opener))),
      ])));
      children.add(Padding(padding: const EdgeInsets.only(top: Gap.l), child: Text(
          'Your name, city and phone number never leave your home: Guardian only uses them to fill in links that you open yourself. '
          'An email is checked against breach lists once you confirm it is yours.',
          style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))));
    }
    return Scaffold(appBar: AppBar(title: const Text('My exposure')), body: PageBody(onRefresh: _load, maxWidth: 760, children: children));
  }

  Future<void> _nextStep(ExposureView x, NextStep n) async {
    final f = x.findings.where((f) => f.id == n.findingId).firstOrNull;
    final ident = x.identifiers.where((i) => i.id == n.identifierId).firstOrNull;
    if (n.action == 'verify' && ident != null) { await _code(ident); }
    else if (n.action == 'add_identifier') { await _add(n.text.toLowerCase().contains('name') ? 'name' : 'email'); }
    else if (n.action == 'brokers') { await _openBrokers(); }
    else if (n.action == 'optout' || n.action == 'opt_out') { await _openOptout(); }
    else if (f != null) { await _finding(f); }
    else if (n.link != null) { await _opener(n.link!); }
  }

  Future<void> _openOptout() async {
    await push(context, OptoutScreen(api: widget.api, opener: widget.opener));
    await _load();
  }

  Future<void> _openBrokers() async {
    await push(context, BrokersScreen(api: widget.api, opener: _opener));
    await _load();
  }
}

class _Count extends StatelessWidget {
  final String n, label;
  const _Count(this.n, this.label);
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return Container(padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
      decoration: BoxDecoration(color: cs.surfaceContainerHighest, borderRadius: BorderRadius.circular(14)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: [
        Text(n, style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
        Text(label, style: t.labelSmall?.copyWith(color: cs.onSurfaceVariant)),
      ]));
  }
}

class _ToolTile extends StatelessWidget {
  final IconData icon; final String title, sub; final VoidCallback onTap;
  const _ToolTile(this.icon, this.title, this.sub, this.onTap);
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return G2Card(onTap: onTap, padding: const EdgeInsets.all(Gap.l), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      IconTile(icon, color: cs.primary, size: 40),
      const SizedBox(height: Gap.s),
      Text(title, style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800), maxLines: 2, overflow: TextOverflow.ellipsis),
      Text(sub, style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant), maxLines: 2, overflow: TextOverflow.ellipsis),
    ]));
  }
}

// ------------------------------------------------------------------ one finding
/// The plain steps, the exact links and "I did this" / "Not me" / "Ignore". True when something changed.
Future<bool> showFindingSheet(BuildContext context, Api api, ExposureFinding f, {LinkOpener? opener}) async {
  var changed = false;
  final open = opener ?? openOutside;
  Future<void> set(BuildContext c, String status, {String? reason, String? said}) async {
    try {
      await api.exposureFinding(f.id, status, reason: reason);
      changed = true;
      if (c.mounted) Navigator.pop(c);
      if (context.mounted && said != null) say(context, said);
    } catch (e) { if (context.mounted) say(context, e.toString()); }
  }
  await showModalBottomSheet<void>(context: context, isScrollControlled: true, showDragHandle: true, builder: (c) {
    final t = Theme.of(c).textTheme; final cs = Theme.of(c).colorScheme;
    final info = findingKind(f.kind);
    return SafeArea(child: ConstrainedBox(constraints: BoxConstraints(maxHeight: MediaQuery.sizeOf(c).height * .88), child: SingleChildScrollView(
      padding: const EdgeInsets.fromLTRB(Gap.xl, 0, Gap.xl, Gap.xl),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          IconTile(info.$2, color: f.severity.level.ink(c)), const SizedBox(width: Gap.m),
          Expanded(child: Text(f.title, style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800))),
        ]),
        const SizedBox(height: Gap.s),
        Wrap(spacing: Gap.s, runSpacing: Gap.xs, children: [
          Chip(label: Text(f.severity.words), backgroundColor: f.severity.level.wash(c), side: BorderSide.none, visualDensity: VisualDensity.compact),
          Chip(label: Text(info.$1), side: BorderSide.none, visualDensity: VisualDensity.compact),
          if (f.statusWords.isNotEmpty) Chip(label: Text(f.statusWords), side: BorderSide.none, visualDensity: VisualDensity.compact),
        ]),
        if (f.identifierLabel.isNotEmpty || f.found != null) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text(
            [if (f.identifierLabel.isNotEmpty) 'Which of yours: ${f.identifierLabel}', if (f.found != null) 'Found ${agoOf(f.found)}'].join(' · '),
            style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant))),
        const SizedBox(height: Gap.l),
        Text('What to do', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
        for (var i = 0; i < f.steps.length; i++) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          SizedBox(width: 26, child: Text('${i + 1}.', style: t.bodyLarge?.copyWith(fontWeight: FontWeight.w800))),
          Expanded(child: Text(f.steps[i], style: t.bodyLarge)),
        ])),
        if (f.links.isNotEmpty) const SizedBox(height: Gap.l),
        for (final l in f.links) Padding(padding: const EdgeInsets.only(bottom: Gap.s), child: SizedBox(width: double.infinity, child: FilledButton.tonalIcon(
          key: ValueKey('finding-link-${l.uri}'),
          onPressed: () async {
            final ok = await open(l.uri);
            if (!ok) { if (context.mounted) say(context, 'No browser could open the page.'); return; }
            if (f.status == 'open') { try { await api.exposureFinding(f.id, 'fixing'); changed = true; } catch (_) {} }
          },
          icon: const Icon(Icons.open_in_new), label: Text(l.label, maxLines: 2, overflow: TextOverflow.ellipsis)))),
        const SizedBox(height: Gap.m),
        if (f.isOpen) ...[
          SizedBox(width: double.infinity, child: FilledButton.icon(key: const ValueKey('finding-fixed'), icon: const Icon(Icons.check),
              onPressed: () => set(c, 'fixed', said: 'Marked as done. Well done.'), label: const Text('I did this'))),
          const SizedBox(height: Gap.s),
          Row(children: [
            Expanded(child: OutlinedButton(key: const ValueKey('finding-notme'), onPressed: () => set(c, 'ignored', reason: 'not_me', said: 'Noted: not you.'),
                child: Text(f.kind == 'profile' ? 'Not my account' : 'Not me'))),
            const SizedBox(width: Gap.s),
            Expanded(child: TextButton(key: const ValueKey('finding-ignore'), onPressed: () => set(c, 'ignored', said: 'Dismissed.'), child: const Text('Ignore'))),
          ]),
        ] else SizedBox(width: double.infinity, child: OutlinedButton(key: const ValueKey('finding-reopen'), onPressed: () => set(c, 'open', said: 'Back on the list.'),
            child: const Text('Put it back on the list'))),
      ]))));
  });
  return changed;
}

// ------------------------------------------------------------------ add what to check
/// Validates one identifier the person typed. Null when fine, else the words to show.
String? validateIdentifier(String kind, String value) {
  final v = value.trim();
  switch (kind) {
    case 'email': return RegExp(r'^[^@\s]+@[^@\s]+\.[^@\s]{2,}$').hasMatch(v) ? null : 'That does not look like an email address.';
    case 'phone': final d = v.replaceAll(RegExp(r'\D'), ''); return d.length >= 7 && d.length <= 15 ? null : 'Enter the whole number, with the area code.';
    case 'username': final u = v.startsWith('@') ? v.substring(1) : v;
      return RegExp(r'^[A-Za-z0-9._\-]{2,40}$').hasMatch(u) ? null : 'A username has letters, numbers, dots, dashes or underscores.';
    case 'name': return v.length >= 2 && v.contains(RegExp(r'[A-Za-z]')) ? null : 'Enter your name as people know it.';
    case 'city_state': return v.length >= 2 ? null : 'Enter your city and state, like Madison, AL.';
  }
  return 'Pick what to add.';
}

class AddExposureScreen extends StatefulWidget {
  final Api api; final String initialKind;
  const AddExposureScreen({super.key, required this.api, this.initialKind = 'email'});
  @override
  State<AddExposureScreen> createState() => _AddExposureScreenState();
}

class _AddExposureScreenState extends State<AddExposureScreen> {
  late String kind = const {'email', 'phone', 'username', 'name'}.contains(widget.initialKind) ? widget.initialKind : widget.initialKind == 'city_state' ? 'name' : 'email';
  final value = TextEditingController(), city = TextEditingController();
  String? error; bool busy = false;

  @override
  void dispose() { value.dispose(); city.dispose(); super.dispose(); }

  Future<void> _save() async {
    final v = value.text.trim(), c = city.text.trim();
    final e = validateIdentifier(kind, v) ?? (kind == 'name' ? validateIdentifier('city_state', c) : null);
    if (e != null) { setState(() => error = e); return; }
    setState(() { busy = true; error = null; });
    try {
      final send = kind == 'username' && v.startsWith('@') ? v.substring(1) : v;
      final r = await widget.api.exposureAdd(kind, send);
      if (kind == 'name') await widget.api.exposureAdd('city_state', c);
      if (!mounted) return;
      if (kind == 'email') {
        final inner = mapOf(r['identifier']);
        final id = str(r['id'] ?? inner['id']);
        final ver = mapOf(r['verification']);
        final how = str(ver['method'] ?? r['verified_how'] ?? r['how'] ?? inner['verified_how'] ?? (r['verification'] is String ? r['verification'] : null)).toLowerCase();
        final verified = r['verified'] == true || inner['verified'] == true || ver['verified'] == true;
        final msg = str(ver['message'] ?? r['message'] ?? inner['message']);
        final label = maskIdentifier('email', v);
        if (verified) {
          say(context, msg.isNotEmpty ? msg : '$label is confirmed as yours. It is checked in the next scan.');
        } else if (how.contains('self')) {
          await showDialog<void>(context: context, builder: (d) => AlertDialog(
            icon: const Icon(Icons.mark_email_unread_outlined),
            title: const Text('Checked for breaches only'),
            content: Text(msg.isNotEmpty ? msg
                : 'Guardian at home cannot send email yet, so it cannot confirm that $label is yours. It will check it against breach lists, but not look for accounts that use it.'),
            actions: [FilledButton(onPressed: () => Navigator.pop(d), child: const Text('OK'))]));
        } else if (id.isNotEmpty) {
          await askEmailCode(context, widget.api, id, label, message: msg);
        }
      } else {
        say(context, kind == 'name' ? 'Saved. Your name and city fill in the people-search links you open.' : 'Saved: ${maskIdentifier(kind, v)}');
      }
      if (mounted) Navigator.pop(context, true);
    } catch (e) {
      if (mounted) setState(() { error = e.toString(); busy = false; });
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final (hint, keyboard, auto, help) = switch (kind) {
      'phone' => ('Your phone number', TextInputType.phone, AutofillHints.telephoneNumber,
          'Never sent anywhere. Guardian uses it only to fill in the people-search links you open.'),
      'username' => ('A username you use, like on Instagram', TextInputType.text, AutofillHints.username,
          'Guardian looks for public accounts with this name, so you can delete old ones you no longer use.'),
      'name' => ('Your name as people know it', TextInputType.name, AutofillHints.name,
          'Never sent anywhere. Your name and city only fill in the people-search links you open yourself.'),
      _ => ('Your email address', TextInputType.emailAddress, AutofillHints.email,
          'Checked against public breach lists. Guardian first makes sure it is yours.'),
    };
    return Scaffold(
      appBar: AppBar(title: const Text('Add what to check')),
      body: PageBody(maxWidth: 640, children: [
        Text('Only your own details. Nobody can add these for someone else.', style: t.bodyLarge?.copyWith(color: cs.onSurfaceVariant)),
        const SizedBox(height: Gap.l),
        Wrap(spacing: Gap.s, runSpacing: Gap.s, children: [
          for (final k in const [('email', 'Email'), ('phone', 'Phone'), ('username', 'Username'), ('name', 'Name + city')])
            ChoiceChip(key: ValueKey('kind-${k.$1}'), label: Text(k.$2), selected: kind == k.$1,
                onSelected: busy ? null : (_) => setState(() { kind = k.$1; error = null; value.clear(); })),
        ]),
        const SizedBox(height: Gap.l),
        TextField(key: const ValueKey('exposure-value'), controller: value, keyboardType: keyboard, autofillHints: [auto], autocorrect: false,
            textCapitalization: kind == 'name' ? TextCapitalization.words : TextCapitalization.none,
            decoration: InputDecoration(labelText: hint)),
        if (kind == 'name') Padding(padding: const EdgeInsets.only(top: Gap.m), child: TextField(key: const ValueKey('exposure-city'), controller: city,
            autofillHints: const [AutofillHints.addressCity], textCapitalization: TextCapitalization.words,
            decoration: const InputDecoration(labelText: 'Your city and state, like Madison, AL'))),
        const SizedBox(height: Gap.s),
        Text(help, style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
        if (error != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text(error!, key: const ValueKey('exposure-add-error'), style: t.bodyMedium?.copyWith(color: cs.error))),
        const SizedBox(height: Gap.l),
        FilledButton.icon(key: const ValueKey('exposure-add-save'), onPressed: busy ? null : _save, icon: const Icon(Icons.add), label: const Text('Add')),
      ]),
    );
  }
}

/// The email-code step: the node sent a 6-digit code to the address; the person types it here. True when confirmed.
Future<bool> askEmailCode(BuildContext context, Api api, String id, String label, {String message = ''}) async {
  final ok = await showDialog<bool>(context: context, builder: (d) => _CodeDialog(api: api, id: id, label: label, message: message));
  if (ok == true && context.mounted) say(context, 'Confirmed. It is checked in the next scan.');
  return ok == true;
}

class _CodeDialog extends StatefulWidget {
  final Api api; final String id, label, message;
  const _CodeDialog({required this.api, required this.id, required this.label, required this.message});
  @override
  State<_CodeDialog> createState() => _CodeDialogState();
}

class _CodeDialogState extends State<_CodeDialog> {
  final code = TextEditingController();
  String? err; bool busy = false;

  @override
  void dispose() { code.dispose(); super.dispose(); }

  Future<void> _confirm() async {
    final c = code.text.replaceAll(RegExp(r'\D'), '');
    if (c.length != 6) { setState(() => err = 'The code has 6 digits.'); return; }
    setState(() { busy = true; err = null; });
    try {
      final r = await widget.api.exposureVerify(widget.id, c);
      if (!mounted) return;
      if (r['verified'] == false || r['ok'] == false) {
        setState(() { busy = false; err = str(r['message']).isEmpty ? 'That code did not match.' : str(r['message']); });
        return;
      }
      Navigator.pop(context, true);
    } catch (e) { if (mounted) setState(() { busy = false; err = e.toString(); }); }
  }

  Future<void> _resend() async {
    setState(() { busy = true; err = null; });
    try {
      final r = await widget.api.exposureVerify(widget.id, '', resend: true);
      if (mounted) say(context, str(mapOf(r['verification'])['message'] ?? r['message']).isEmpty ? 'A new code is on its way.' : str(mapOf(r['verification'])['message'] ?? r['message']));
    } catch (e) { if (mounted) setState(() => err = e.toString()); }
    if (mounted) setState(() => busy = false);
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
    icon: const Icon(Icons.mark_email_read_outlined),
    title: const Text('Is this email yours?'),
    content: SingleChildScrollView(child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(widget.message.isNotEmpty ? widget.message
          : 'Guardian sent a 6-digit code to ${widget.label.isEmpty ? 'that address' : widget.label}. Find the email and type the code here.'),
      const SizedBox(height: Gap.m),
      TextField(key: const ValueKey('exposure-code'), controller: code, keyboardType: TextInputType.number, maxLength: 6, autofocus: true,
          autofillHints: const [AutofillHints.oneTimeCode], onSubmitted: (_) => busy ? null : _confirm(),
          decoration: InputDecoration(labelText: '6-digit code', errorText: err)),
    ])),
    actions: [
      TextButton(onPressed: busy ? null : () => Navigator.pop(context, false), child: const Text('Later')),
      TextButton(key: const ValueKey('exposure-code-resend'), onPressed: busy ? null : _resend, child: const Text('Send the code again')),
      FilledButton(key: const ValueKey('exposure-code-ok'), onPressed: busy ? null : _confirm, child: const Text('Confirm')),
    ]);
}

// ------------------------------------------------------------------ people-search sites
const kBrokerStatus = {'found': 'Found me', 'requested': 'Removal requested', 'gone': 'Gone', 'not_listed': 'Not listed'};

class BrokerItem {
  final String id, name, status; final Uri? search, optout; final List<String> steps, missing; final bool due;
  const BrokerItem({required this.id, required this.name, required this.status, this.search, this.optout, this.steps = const [], this.missing = const [], this.due = false});
  factory BrokerItem.fromMap(Map<String, dynamic> m) {
    final status = str(m['status']).toLowerCase();
    final checked = whenOf(m['status_ts'] ?? m['checked_ts'] ?? m['updated']);
    final next = whenOf(m['recheck_ts'] ?? m['next_check'] ?? m['due_ts']);
    final now = DateTime.now();
    // the node re-asks every 90 days ("check again"); worked out here as well when it only sends the dates
    final again = status == 'check_again' || status == 'recheck' || status == 'due';
    final due = m['recheck_due'] == true || m['due'] == true || again ||
        (next != null && !next.isAfter(now)) ||
        (next == null && checked != null && kBrokerStatus.containsKey(status) && now.difference(checked).inDays >= 90);
    return BrokerItem(id: str(m['id']), name: str(m['name']).isEmpty ? str(m['id']) : str(m['name']),
        status: again ? str(m['last_status']).toLowerCase() : status,
        search: webLink(m['search_url']), optout: webLink(m['optout_url'] ?? m['opt_out_url'] ?? m['site_url']), steps: _steps(m['steps']),
        missing: strs(m['missing']), due: due);
  }
  bool get checked => kBrokerStatus.containsKey(status);
}

class _BrokerSummary extends StatelessWidget {
  final List<Map<String, dynamic>>? brokers; final VoidCallback onTap;
  const _BrokerSummary({required this.brokers, required this.onTap});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final list = (brokers ?? const []).map(BrokerItem.fromMap).toList();
    final checked = list.where((b) => b.checked).length, due = list.where((b) => b.due).length;
    return G2Card(onTap: onTap, child: Row(children: [
      IconTile(Icons.person_search_outlined, color: cs.primary), const SizedBox(width: Gap.m),
      Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(list.isEmpty ? 'Find and remove your listings' : '$checked of ${list.length} sites checked', key: const ValueKey('broker-summary'),
            style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
        if (list.isNotEmpty) Padding(padding: const EdgeInsets.symmetric(vertical: 6), child: Bar(value: checked / list.length, color: Level.auto.accent, height: 8)),
        Text(due > 0 ? '$due to check again' : 'Sites that list names, addresses and relatives. You search, Guardian keeps the list.',
            style: t.bodySmall?.copyWith(color: due > 0 ? Level.confirm.ink(context) : cs.onSurfaceVariant)),
      ])),
      const Icon(Icons.chevron_right),
    ]));
  }
}

class BrokersScreen extends StatefulWidget {
  final Api api; final LinkOpener? opener;
  const BrokersScreen({super.key, required this.api, this.opener});
  @override
  State<BrokersScreen> createState() => _BrokersScreenState();
}

class _BrokersScreenState extends State<BrokersScreen> {
  List<BrokerItem>? items; List<Map<String, dynamic>> searches = const []; String? err; bool needsName = false; final busy = <String>{};
  LinkOpener get _opener => widget.opener ?? openOutside;

  @override
  void initState() { super.initState(); _load(); }

  Future<void> _load() async {
    try {
      final r = await widget.api.exposureBrokers();
      final list = listIn(r, const ['brokers', 'sites', 'items']).map(BrokerItem.fromMap).toList();
      final searches = listIn(r, const ['searches']);
      if (mounted) {
        setState(() {
          items = list; err = null; this.searches = searches;
          needsName = r['needs_name'] == true || list.any((b) => b.missing.any((x) => x == 'name' || x == 'city' || x == 'city_state' || x == 'state')) ||
              (list.isNotEmpty && list.every((b) => b.search == null));
        });
      }
    } catch (e) { if (mounted) setState(() => err = e.toString()); }
  }

  Future<void> _mark(BrokerItem b, String status) async {
    if (busy.contains(b.id)) return;
    setState(() => busy.add(b.id));
    try {
      await widget.api.exposureBroker(b.id, status);
      final i = items!.indexWhere((x) => x.id == b.id);
      if (i >= 0 && mounted) {
        setState(() => items![i] = BrokerItem(id: b.id, name: b.name, status: status, search: b.search, optout: b.optout, steps: b.steps));
      }
    } catch (e) { if (mounted) say(context, e.toString()); }
    if (mounted) setState(() => busy.remove(b.id));
  }

  Future<void> _go(Uri? u) async {
    if (u == null) return;
    if (!await _opener(u) && mounted) say(context, 'No browser could open the page.');
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final list = items;
    final children = <Widget>[
      Text('These sites list names, addresses, phone numbers and relatives. Open each search yourself (Guardian never searches them for you), '
          'mark what you found, and ask them to remove you.', style: t.bodyLarge?.copyWith(color: cs.onSurfaceVariant)),
      const SizedBox(height: Gap.l),
    ];
    if (list == null && err == null) {
      children.add(Skeleton.card(lines: 4));
    } else if (list == null) {
      children.add(G2Card(child: EmptyState(icon: Icons.cloud_off_outlined, title: "Couldn't load the list", body: err, action: 'Try again', onAction: _load)));
    } else if (list.isEmpty) {
      children.add(const G2Card(child: EmptyState(icon: Icons.person_search_outlined, title: 'No sites on the list yet', body: 'Guardian at home has not sent its list of people-search sites.')));
    } else {
      final checked = list.where((b) => b.checked).length, gone = list.where((b) => b.status == 'gone' || b.status == 'not_listed').length;
      final waiting = list.where((b) => b.status == 'requested').length, found = list.where((b) => b.status == 'found').length;
      children.add(G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('$checked of ${list.length} checked', key: const ValueKey('broker-progress'), style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
        const SizedBox(height: Gap.s),
        Bar(value: checked / list.length, color: Level.auto.accent),
        const SizedBox(height: Gap.s),
        Text([if (gone > 0) '$gone clear', if (waiting > 0) '$waiting removal${waiting == 1 ? '' : 's'} waiting', if (found > 0) '$found still listing you'].join(' · ').ifEmpty('Start with the first site below.'),
            style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
      ])));
      if (needsName) {
        children.add(Padding(padding: const EdgeInsets.only(top: Gap.m), child: G2Card(color: Level.confirm.wash(context), child: Row(children: [
          Icon(Icons.edit_note, color: Level.confirm.ink(context)), const SizedBox(width: Gap.m),
          Expanded(child: Text('Add your name and city so each search opens already filled in.', style: t.bodyMedium)),
          TextButton(onPressed: () async { final ok = await push<bool>(context, AddExposureScreen(api: widget.api, initialKind: 'name')); if (ok == true) _load(); },
              child: const Text('Add')),
        ]))));
      }
      final due = list.where((b) => b.due).toList();
      if (due.isNotEmpty) {
        children.add(const G2Section('Check again'));
        children.add(Padding(padding: const EdgeInsets.only(bottom: Gap.s), child: Text('Listings come back. It has been 90 days since you last looked at these.',
            style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant))));
        for (final b in due) { children.add(_brokerCard(context, b)); }
        children.add(const G2Section('All sites'));
      } else {
        children.add(const SizedBox(height: Gap.m));
      }
      for (final b in list.where((b) => !b.due)) { children.add(_brokerCard(context, b)); }
      // search engines: Google "Results about you" and the removal forms, also links the person opens
      final engines = searches.where((e) => str(e['name']).isNotEmpty).toList();
      if (engines.isNotEmpty) {
        children.add(const G2Section('Search engines'));
        for (final e in engines) {
          final links = <ExposureLink>[
            if (webLink(e['search_url']) != null) ExposureLink('Search for me', webLink(e['search_url'])!),
            if (webLink(e['url']) != null) ExposureLink('Open the page', webLink(e['url'])!),
            for (final l in maps(e['links'])) if (webLink(l['url']) != null) ExposureLink(str(l['label']).isEmpty ? 'Open' : str(l['label']), webLink(l['url'])!),
          ];
          final steps = _steps(e['steps']);
          children.add(Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: G2Card(key: ValueKey('search-${str(e['id'])}'),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(str(e['name']), style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
            for (var i = 0; i < steps.length; i++) Padding(padding: const EdgeInsets.only(top: 4), child: Text('${i + 1}. ${steps[i]}', style: t.bodyMedium)),
            if (links.isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Wrap(spacing: Gap.s, runSpacing: Gap.xs, children: [
              for (final l in links) OutlinedButton.icon(onPressed: () => _go(l.uri), icon: const Icon(Icons.open_in_new, size: 18), label: Text(l.label),
                  style: OutlinedButton.styleFrom(minimumSize: const Size(0, 42))),
            ])),
          ]))));
        }
      }
    }
    return Scaffold(appBar: AppBar(title: const Text('People-search sites')), body: PageBody(onRefresh: _load, maxWidth: 760, children: children));
  }

  Widget _brokerCard(BuildContext context, BrokerItem b) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final color = switch (b.status) { 'gone' || 'not_listed' => Level.auto.accent, 'requested' => Level.notify.accent, 'found' => Level.block.accent, _ => null };
    return Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: G2Card(key: ValueKey('broker-${b.id}'), padding: const EdgeInsets.fromLTRB(Gap.l, Gap.m, Gap.l, Gap.s),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        StatusDot(color, size: 11), const SizedBox(width: Gap.s),
        Expanded(child: Text(b.name, style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800))),
        if (b.due) Pill2('Check again', color: Level.confirm.ink(context)),
        if (!b.due) Text(kBrokerStatus[b.status] ?? 'Not checked yet', style: t.labelMedium?.copyWith(color: cs.onSurfaceVariant)),
      ]),
      const SizedBox(height: Gap.s),
      Wrap(spacing: Gap.s, runSpacing: Gap.xs, children: [
        FilledButton.tonalIcon(key: ValueKey('broker-search-${b.id}'), onPressed: b.search == null ? null : () => _go(b.search),
            icon: const Icon(Icons.search, size: 18), label: const Text('Search for me'), style: FilledButton.styleFrom(minimumSize: const Size(0, 42))),
        if (b.optout != null) OutlinedButton.icon(key: ValueKey('broker-optout-${b.id}'), onPressed: () => _go(b.optout),
            icon: const Icon(Icons.open_in_new, size: 18), label: const Text('Opt-out page'), style: OutlinedButton.styleFrom(minimumSize: const Size(0, 42))),
      ]),
      const SizedBox(height: Gap.s),
      Wrap(spacing: Gap.xs, runSpacing: 0, children: [
        for (final s in kBrokerStatus.entries) ChoiceChip(key: ValueKey('broker-${b.id}-${s.key}'), label: Text(s.value), selected: b.status == s.key && !b.due,
            visualDensity: VisualDensity.compact, onSelected: busy.contains(b.id) ? null : (_) => _mark(b, s.key)),
      ]),
      if (b.steps.isNotEmpty) Theme(data: Theme.of(context).copyWith(dividerColor: Colors.transparent), child: ExpansionTile(tilePadding: EdgeInsets.zero,
          title: Text('How to remove me', style: t.bodyMedium?.copyWith(fontWeight: FontWeight.w700)),
          childrenPadding: const EdgeInsets.only(bottom: Gap.s), expandedCrossAxisAlignment: CrossAxisAlignment.start,
          children: [for (var i = 0; i < b.steps.length; i++) Padding(padding: const EdgeInsets.only(top: 4), child: Text('${i + 1}. ${b.steps[i]}', style: t.bodyMedium))])),
    ])));
  }
}

extension on String { String ifEmpty(String other) => isEmpty ? other : this; }

/// A small outlined pill.
class Pill2 extends StatelessWidget {
  final String text; final Color color;
  const Pill2(this.text, {super.key, required this.color});
  @override
  Widget build(BuildContext context) => Container(padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 3),
      decoration: BoxDecoration(color: color.withValues(alpha: .12), borderRadius: BorderRadius.circular(999), border: Border.all(color: color.withValues(alpha: .45))),
      child: Text(text, style: TextStyle(color: color, fontWeight: FontWeight.w700, fontSize: 12)));
}

// ------------------------------------------------------------------ Today
/// Today: a card while something about the person is exposed and not fixed yet.
class ExposureTodayCard extends StatefulWidget {
  final Api api; final VoidCallback onOpen; final DateTime? stamp;
  /// Tests hand in a view instead of asking the node.
  final ExposureView? view;
  const ExposureTodayCard({super.key, required this.api, required this.onOpen, this.stamp, this.view});
  @override
  State<ExposureTodayCard> createState() => _ExposureTodayCardState();
}

class _ExposureTodayCardState extends State<ExposureTodayCard> {
  ExposureView? v;
  @override
  void initState() { super.initState(); v = widget.view; if (v == null) _load(); }
  @override
  void didUpdateWidget(ExposureTodayCard old) { super.didUpdateWidget(old); if (old.stamp != widget.stamp && widget.view == null) _load(); }
  Future<void> _load() async {
    if (!widget.api.linked) return;
    try { final r = ExposureView.fromMap(await widget.api.exposure()); if (mounted) setState(() => v = r); } catch (_) {}
  }

  @override
  Widget build(BuildContext context) {
    final x = v;
    if (x == null || x.openCount == 0) return const SizedBox.shrink();
    final t = Theme.of(context).textTheme;
    final lv = x.anyHigh ? Level.block : Level.confirm;
    final n = x.openCount;
    return Padding(padding: const EdgeInsets.only(top: Gap.m), child: G2Card(key: const ValueKey('exposure-today'), color: lv.wash(context), border: lv.accent.withValues(alpha: .5),
        onTap: widget.onOpen, child: Row(children: [
      Icon(Icons.person_search_outlined, color: lv.ink(context), size: 30), const SizedBox(width: Gap.m),
      Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('$n thing${n == 1 ? '' : 's'} about you ${n == 1 ? 'is' : 'are'} exposed online', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
        Text(x.score == null ? 'See how to fix ${n == 1 ? 'it' : 'them'}' : 'Your exposure score is ${x.score}. See how to fix ${n == 1 ? 'it' : 'them'}.', style: t.bodyMedium),
      ])),
      const Icon(Icons.chevron_right),
    ])));
  }
}
