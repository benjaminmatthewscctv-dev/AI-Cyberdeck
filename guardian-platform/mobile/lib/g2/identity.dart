// Part 8 (CONTRACT-PART8.md, Module D) - Identity Shield on the phone: the hub (score, "is it really you?" set-up, every
// tool as a tile), "Verify a contact" with its live answer, the answer screen on the CLAIMED person's phone, "What Guardian
// did for you" (the action ledger), Ask Guardian's action cards and the "What Guardian won't do" note.
// The tools themselves (number, headers, aliases, vault, freezes, photo, canary, safe look, what is this) are in
// identity_tools.dart. Every reply is read defensively: the server modules are built in parallel.
import 'dart:async';
import 'package:flutter/material.dart';
import '../api.dart';
import 'levels.dart';
import 'models.dart';
import 'presence.dart';
import 'ui.dart';
import 'unlock.dart';

// ------------------------------------------------------------------ data
class IdentityPart {
  final String id, label, detail, route; final bool done; final num? points;
  const IdentityPart({required this.id, required this.label, this.detail = '', this.route = '', this.done = false, this.points});
}

/// GET /api/f/identity/summary, read defensively.
class IdentityView {
  final int? score; final List<IdentityPart> parts; final List<String> next; final bool? stepUp, verifyOn;
  final int vaultItems, aliases, frozen, bureaus;
  const IdentityView({this.score, this.parts = const [], this.next = const [], this.stepUp, this.verifyOn,
      this.vaultItems = 0, this.aliases = 0, this.frozen = 0, this.bureaus = 0});

  static const _labels = {
    'vault': 'Identity vault filled in', 'freezes': 'Credit frozen', 'freeze': 'Credit frozen', 'exposure': 'Nothing exposed left open',
    'aliases': 'Email aliases in use', 'step_up': 'Fingerprint check set up', 'stepup': 'Fingerprint check set up',
    'verify_contact': 'Family can check it\'s really you', 'ip_pin': 'IRS IP PIN', 'port_out_pin': 'Phone number port-out PIN',
  };
  static const _routes = {
    'vault': 'identity.vault', 'freezes': 'identity.freezes', 'freeze': 'identity.freezes', 'exposure': 'protect.exposure',
    'aliases': 'identity.aliases', 'step_up': 'identity', 'stepup': 'identity', 'verify_contact': 'identity.verify',
    'ip_pin': 'identity.vault', 'port_out_pin': 'identity.vault',
  };

  factory IdentityView.fromMap(Map<String, dynamic> m) {
    final s = mapOf(m['summary']).isNotEmpty ? {...m, ...mapOf(m['summary'])} : m;
    final raw = s['parts'] ?? s['components'] ?? s['checks'] ?? s['breakdown'] ?? s['factors'];
    final parts = <IdentityPart>[];
    if (raw is List) {
      for (final p in maps(raw)) {
        final id = str(p['id'] ?? p['key'] ?? p['kind']);
        final done = p['done'] == true || p['ok'] == true || p['complete'] == true || str(p['status']) == 'done' || str(p['status']) == 'ok';
        parts.add(IdentityPart(id: id, label: str(p['label'] ?? p['title'] ?? p['text']).isNotEmpty ? str(p['label'] ?? p['title'] ?? p['text']) : (_labels[id] ?? id),
            detail: str(p['detail'] ?? p['hint'] ?? p['next'] ?? p['advice']), route: str(p['route'] ?? p['action']).isNotEmpty ? str(p['route'] ?? p['action']) : (_routes[id] ?? ''),
            done: done, points: numOf(p['points'] ?? p['score'])));
      }
    } else if (raw is Map) {
      raw.forEach((k, v) {
        final id = k.toString();
        final n = v is num ? v : v is Map ? numOf(v['points'] ?? v['score']) : null;
        final done = v == true || (v is Map && (v['done'] == true || v['ok'] == true)) || (n != null && n > 0);
        parts.add(IdentityPart(id: id, label: _labels[id] ?? id.replaceAll('_', ' '), route: _routes[id] ?? '', done: done, points: n,
            detail: v is Map ? str(v['detail'] ?? v['hint']) : ''));
      });
    }
    bool? flag(List<String> keys) { for (final k in keys) { final v = s[k]; if (v is bool) return v; if (v is Map && v['on'] is bool) return v['on'] as bool; } return null; }
    int count(dynamic v) => v is num ? v.toInt() : v is List ? v.length : v is Map ? (numOf(v['count'] ?? v['n'] ?? v['items']) ?? 0).toInt() : 0;
    final fr = s['freezes'];
    return IdentityView(
      score: numOf(s['score'] ?? s['identity_score'])?.round().clamp(0, 100),
      parts: parts,
      next: strs(s['next_steps'] ?? s['next'] ?? s['advice']),
      stepUp: flag(['step_up', 'step_up_enrolled', 'stepup', 'enrolled']),
      verifyOn: flag(['let_family_check', 'verify_contact', 'verify_contact_enabled', 'verify_on']),
      vaultItems: count(s['vault'] ?? s['vault_items']),
      aliases: count(s['aliases'] ?? s['aliases_in_use']),
      frozen: fr is Map ? (numOf(fr['frozen']) ?? 0).toInt() : fr is List ? maps(fr).where((b) => str(b['status']) == 'frozen').length : 0,
      bureaus: fr is Map ? (numOf(fr['of'] ?? fr['total'] ?? fr['bureaus']) ?? 0).toInt() : fr is List ? fr.length : 0,
    );
  }

  /// Plain words for the score.
  String get words {
    final v = score;
    if (v == null) return 'Not measured yet';
    if (v >= 80) return 'Well protected';
    if (v >= 50) return 'Getting there';
    return 'A few important steps left';
  }
  Level get level { final v = score ?? 0; return v >= 80 ? Level.auto : v >= 50 ? Level.confirm : Level.block; }
}

// ------------------------------------------------------------------ hub
class IdentityHub extends StatefulWidget {
  final Api api; final void Function(String route) open;
  /// Tests hand in a summary instead of asking the node.
  final IdentityView? view;
  const IdentityHub({super.key, required this.api, required this.open, this.view});
  @override
  State<IdentityHub> createState() => _IdentityHubState();
}

class _IdentityHubState extends State<IdentityHub> {
  IdentityView? v; bool loading = false; String? error; bool? enrolled; Map<String, dynamic>? recovery;

  @override
  void initState() {
    super.initState();
    v = widget.view;
    if (widget.view == null) _load();
    Presence.instance.enrolled().then((e) { if (mounted) setState(() => enrolled = e); });
  }

  Future<void> _load() async {
    if (!widget.api.linked) return;
    setState(() => loading = true);
    try { final r = await widget.api.identitySummary(); if (mounted) setState(() { v = IdentityView.fromMap(r); error = null; }); }
    catch (e) { if (mounted) setState(() => error = plainError(e)); }
    try {
      final k = await widget.api.identityKeys();
      if (mounted) setState(() => recovery = k['recovery'] is Map ? Map<String, dynamic>.from(k['recovery'] as Map) : null);
    } catch (_) {}
    if (mounted) setState(() => loading = false);
  }

  Future<void> _cancelRecovery() async {
    try { await widget.api.identityCancelKeyRecovery(); if (mounted) { say(context, 'Cancelled. The old key stays.'); _load(); } }
    catch (e) { if (mounted) say(context, plainError(e)); }
  }

  Future<void> _enrol() async {
    final err = await Presence.instance.enrol(widget.api);
    if (!mounted) return;
    if (err == null) { say(context, 'Done. Guardian will ask for your fingerprint before anything important.'); setState(() => enrolled = true); _load(); }
    else if (err == 'lost_key' && Presence.instance is KeystorePresence) { await (Presence.instance as KeystorePresence).offerRecovery(context, widget.api); _load(); }
    else { say(context, err.startsWith('server:') ? err.substring(7) : (presenceProblem(err) ?? 'Cancelled.')); }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final view = v;
    final stepUp = enrolled ?? view?.stepUp;
    final tiles = <Widget>[
      IdentityTile(Icons.record_voice_over_outlined, 'Verify a contact', 'Is it really them calling?', () => widget.open('identity.verify')),
      IdentityTile(Icons.phone_forwarded_outlined, "Who's this number?", 'Type of line, region, reports', () => widget.open('identity.number')),
      IdentityTile(Icons.mark_email_unread_outlined, "Check an email's headers", 'Who really sent it', () => widget.open('identity.headers')),
      IdentityTile(Icons.alternate_email, 'Email aliases', view == null || view.aliases == 0 ? 'A different address per site' : '${view.aliases} in use', () => widget.open('identity.aliases')),
      IdentityTile(Icons.badge_outlined, 'Identity vault', view == null || view.vaultItems == 0 ? 'Masked, with reminders' : '${view.vaultItems} kept, masked', () => widget.open('identity.vault')),
      IdentityTile(Icons.ac_unit, 'Credit freezes', view == null || view.bureaus == 0 ? 'Six bureaus, one list' : '${view.frozen} of ${view.bureaus} frozen', () => widget.open('identity.freezes')),
      IdentityTile(Icons.image_search_outlined, 'Photo someone sent you', 'Has it been used before?', () => widget.open('identity.photo')),
      IdentityTile(Icons.sensors_outlined, 'Canary tripwires', 'Know if someone opens your files', () => widget.open('identity.canary')),
      IdentityTile(Icons.preview_outlined, 'Safe look at a link', 'What it asks for, who it pretends to be', () => widget.open('identity.safelook')),
      IdentityTile(Icons.content_copy_outlined, 'Lookalikes blocked', 'Fake copies of your sites', () => widget.open('identity.lookalikes')),
      IdentityTile(Icons.mark_email_unread_outlined, 'Who has my email', 'See who passed your address on', () => widget.open('trail')),
      IdentityTile(Icons.person_search_outlined, 'Check a family member', 'Only if they said yes', () => widget.open('family.checks')),
      IdentityTile(Icons.how_to_reg_outlined, 'Who may check me', 'Your choice, told every time', () => widget.open('family.consent')),
      IdentityTile(Icons.manage_search_outlined, 'What is this?', 'A code, number or address', () => widget.open('identity.whatis')),
      IdentityTile(Icons.history_edu_outlined, 'What Guardian did for you', 'Every action, on the record', () => widget.open('identity.ledger')),
    ];
    return SafeArea(child: PageBody(onRefresh: _load, children: [
      const PageHeader('Identity Shield', subtitle: 'Proof that it is really you, and really them'),
      const SizedBox(height: Gap.m),
      G2Card(child: Row(children: [
        Ring(value: (view?.score ?? 0) / 100, color: view?.level.accent ?? cs.outline, size: 78, stroke: 8,
            center: Text(view?.score == null ? '-' : '${view!.score}', style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800))),
        const SizedBox(width: Gap.l),
        Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(view?.words ?? (loading ? 'Measuring...' : error != null ? 'Not available right now' : 'Not measured yet'),
              style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
          const SizedBox(height: 2),
          Text(view?.next.isNotEmpty == true ? view!.next.first : 'Your score comes from the vault, credit freezes, what is exposed, aliases, and the two checks below.',
              style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant), maxLines: 3, overflow: TextOverflow.ellipsis),
        ])),
      ])),
      if (error != null && view == null) ErrorNote(error, onRetry: _load),
      if (view != null && view.parts.isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.m), child: G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s),
          child: Column(children: [
        for (final p in view.parts) G2Row(dense: true, onTap: p.route.isEmpty ? null : () => widget.open(p.route),
            leading: Icon(p.done ? Icons.check_circle : Icons.radio_button_unchecked, color: p.done ? Level.auto.ink(context) : cs.outline),
            title: p.label, subtitle: p.done ? null : p.detail, trailing: p.route.isEmpty ? null : const Icon(Icons.chevron_right)),
      ]))),
      const G2Section('Is it really you?'),
      G2Card(child: Row(children: [
        IconTile(Icons.fingerprint, color: stepUp == true ? Level.auto.ink(context) : Level.confirm.ink(context)),
        const SizedBox(width: Gap.m),
        Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(stepUp == true ? 'Fingerprint check is on' : 'Set up the fingerprint check', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
          Text(stepUp == true ? 'Before an alias, the vault or a Guardian action changes anything, this phone asks for your fingerprint, face or screen lock.'
              : 'This phone makes a security key that only works after your fingerprint, face or screen lock. Then nobody holding your phone, and nobody pretending to be you, can change your protection.',
              style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
        ])),
      ])),
      if (recovery != null) Padding(padding: const EdgeInsets.only(top: Gap.s), child: G2Card(child: Row(children: [
        IconTile(Icons.hourglass_top, color: Level.confirm.ink(context)),
        const SizedBox(width: Gap.m),
        Expanded(child: Text('A new fingerprint key was requested. It switches on in about '
            '${((num.tryParse('${recovery!['seconds_left']}') ?? 0) / 3600).ceil()} h. Not you? Cancel it.',
            style: t.bodyMedium)),
        TextButton(onPressed: _cancelRecovery, child: const Text('Cancel')),
      ]))),
      if (stepUp != true && recovery == null) Padding(padding: const EdgeInsets.only(top: Gap.s), child: FilledButton.icon(onPressed: widget.api.linked ? _enrol : null,
          icon: const Icon(Icons.fingerprint), label: const Text('Set up the fingerprint check'))),
      const G2Section('Tools'),
      TileGrid(min: 168, children: tiles),
      const SizedBox(height: Gap.l),
      WontDoNote(api: widget.api),
    ]));
  }
}

class IdentityTile extends StatelessWidget {
  final IconData icon; final String title, sub; final VoidCallback onTap;
  const IdentityTile(this.icon, this.title, this.sub, this.onTap, {super.key});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return Semantics(button: true, label: '$title. $sub', child: G2Card(onTap: onTap, padding: const EdgeInsets.all(Gap.l), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      IconTile(icon, color: cs.primary, size: 42),
      const SizedBox(height: Gap.m),
      Text(title, style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800), maxLines: 2, overflow: TextOverflow.ellipsis),
      const SizedBox(height: 2),
      Text(sub, style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant), maxLines: 2, overflow: TextOverflow.ellipsis),
    ])));
  }
}

/// The Today / Protect card that leads to the hub.
class IdentityTodayCard extends StatefulWidget {
  final Api api; final DateTime? stamp; final VoidCallback onOpen;
  const IdentityTodayCard({super.key, required this.api, required this.onOpen, this.stamp});
  @override
  State<IdentityTodayCard> createState() => _IdentityTodayCardState();
}

class _IdentityTodayCardState extends State<IdentityTodayCard> {
  IdentityView? v;
  @override
  void initState() { super.initState(); _load(); }
  @override
  void didUpdateWidget(IdentityTodayCard old) { super.didUpdateWidget(old); if (old.stamp != widget.stamp) _load(); }
  Future<void> _load() async {
    try { final r = await widget.api.identitySummary(); if (mounted) setState(() => v = IdentityView.fromMap(r)); } catch (_) {}
  }
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final view = v;
    return Padding(padding: const EdgeInsets.only(top: Gap.m), child: G2Card(onTap: widget.onOpen, child: Row(children: [
      IconTile(Icons.verified_user_outlined, color: view?.level.ink(context) ?? cs.primary),
      const SizedBox(width: Gap.m),
      Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(view?.score == null ? 'Identity Shield' : 'Identity Shield ${view!.score}', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
        Text(view?.next.isNotEmpty == true ? view!.next.first : 'Check a caller, an email or a number; keep your identity locked down.',
            style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant), maxLines: 2, overflow: TextOverflow.ellipsis),
      ])),
      const Icon(Icons.chevron_right),
    ])));
  }
}

// ------------------------------------------------------------------ "What Guardian won't do"
/// The categories left out on purpose, from the shield catalog (bundled words when the node has none).
const kWontDo = [
  ('Look people up', 'No people-search, username, social-media or location tools aimed at other people. Your own check is in My exposure.'),
  ('Make fake identities', 'No ID, Social Security, licence, card, VIN or IMEI generators, fake personas, AI faces or fake profiles.'),
  ('Crack passwords', 'No hash crackers or password guessing.'),
  ('Use throwaway numbers', 'Public "receive a text" numbers are a warning sign, never a tool: anyone can read them.'),
  ('Sign you up anywhere', 'No disposable identities, no forms filled in or sent for you, no CAPTCHAs solved.'),
  ('Send your details to a stranger', 'Anything that would send your name, address or phone to another site is a link you open yourself.'),
];

class WontDoNote extends StatefulWidget {
  final Api api;
  const WontDoNote({super.key, required this.api});
  @override
  State<WontDoNote> createState() => _WontDoNoteState();
}

class _WontDoNoteState extends State<WontDoNote> {
  List<(String, String)> rows = kWontDo;
  @override
  void initState() {
    super.initState();
    if (widget.api.linked) {
      widget.api.shieldCatalog().then((r) {
        final ex = listIn(r, ['excluded', 'wont_do', 'out']);
        final got = [for (final e in ex) if (str(e['examples'] ?? e['name'] ?? e['label'] ?? e['category']).isNotEmpty)
          (str(e['examples'] ?? e['name'] ?? e['label'] ?? e['category']), str(e['reason'] ?? e['why']))];
        if (got.isNotEmpty && mounted) setState(() => rows = got);
      }).catchError((_) {});
    }
  }
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return G2Card(color: cs.surfaceContainer, child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [Icon(Icons.do_not_disturb_on_outlined, color: cs.onSurfaceVariant), const SizedBox(width: Gap.s),
        Expanded(child: Text("What Guardian won't do", style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)))]),
      const SizedBox(height: Gap.xs),
      Text('Guardian checks what someone sent you. It does not investigate people.', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
      for (final r in rows) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text.rich(TextSpan(children: [
        TextSpan(text: '${r.$1}. ', style: const TextStyle(fontWeight: FontWeight.w700)), TextSpan(text: r.$2)]), style: t.bodyMedium)),
    ]));
  }
}

// ------------------------------------------------------------------ verify a contact
const kVerifyChannels = [('call', 'Phone call', Icons.call_outlined), ('text', 'Text', Icons.sms_outlined),
  ('email', 'Email', Icons.mail_outline), ('in_person', 'In person', Icons.person_outline)];

/// The asker's view: pick the family member and how they are in touch, then wait for their phone to answer.
class VerifyContactScreen extends StatefulWidget {
  final Api api; final void Function(String route)? open;
  /// Poll interval and the give-up time (3 minutes), shorter in tests.
  final Duration poll, timeout;
  const VerifyContactScreen({super.key, required this.api, this.open, this.poll = const Duration(seconds: 2), this.timeout = const Duration(minutes: 3)});
  @override
  State<VerifyContactScreen> createState() => _VerifyContactScreenState();
}

class _VerifyContactScreenState extends State<VerifyContactScreen> {
  List<Map<String, dynamic>> people = [];
  String? who, whoLabel; String channel = 'call';
  final note = TextEditingController();
  bool loading = true, asking = false; String? error;
  String? requestId; String status = ''; Map<String, dynamic> answer = {};
  Timer? _timer; DateTime? _started; bool? optIn;
  /// Poll ticks since the question went out: the 3-minute limit is counted in ticks so it holds under a paused clock too.
  int _ticks = 0;

  @override
  void initState() { super.initState(); _loadPeople(); }
  @override
  void dispose() { _timer?.cancel(); note.dispose(); super.dispose(); }

  Future<void> _loadPeople() async {
    widget.api.identitySettings().then((s) { if (mounted && s['let_family_check'] is bool) setState(() => optIn = s['let_family_check'] as bool); }).catchError((_) {});
    // identity.py's list: who can be checked, and whether they switched "Let my family check it's really me" on
    try {
      final r = await widget.api.verifyContactPeople();
      final list = <Map<String, dynamic>>[for (final p in listIn(r, ['people', 'members'])) if (str(p['member']).isNotEmpty)
          {'label': str(p['label']).isEmpty ? 'A family member' : str(p['label']), 'claimed': str(p['member']), 'role': str(p['role']), 'can_check': p['can_check'] != false}];
      if (mounted) setState(() { people = list; loading = false; });
      return;
    } catch (_) { /* an older node: fall back to the circle */ }
    try {
      final c = await widget.api.circle();
      final profiles = <Map<String, dynamic>>[];
      try { profiles.addAll(maps((await widget.api.members())['members'])); } catch (_) {}
      final list = <Map<String, dynamic>>[];
      for (final m in maps(c['members'])) {
        if (m['you'] == true) continue;
        final name = str(m['name']);
        final p = profiles.where((p) => p['device'] == name || p['label'] == name).firstOrNull;
        list.add({'label': str(p?['label']).isNotEmpty ? str(p!['label']) : name, 'claimed': str(p?['device']).isNotEmpty ? str(p!['device']) : name, 'role': str(m['role'])});
      }
      if (mounted) setState(() { people = list; loading = false; });
    } catch (e) { if (mounted) setState(() { error = plainError(e); loading = false; }); }
  }

  Future<void> _ask() async {
    if (who == null || asking) return;
    setState(() { asking = true; status = 'sending'; answer = {}; });
    try {
      final r = await widget.api.verifyContact(who!, channel, note: note.text.trim());
      requestId = str(r['id'] ?? r['request_id'] ?? r['verify_id']);
      if (requestId!.isEmpty) throw ApiError('Guardian at home did not start the check.');
      _started = DateTime.now(); _ticks = 0;
      setState(() => status = str(r['status']).isEmpty ? 'pending' : str(r['status']));
      _timer?.cancel();
      _timer = Timer.periodic(widget.poll, (_) => _pollOnce());
    } catch (e) {
      if (mounted) setState(() { asking = false; status = ''; error = plainError(e); });
    }
  }

  static bool _final(String s) => const {'yes', 'no', 'not_me', 'not_them', 'expired', 'timeout', 'confirmed', 'denied', 'unanswered'}.contains(s);

  Future<void> _pollOnce() async {
    final id = requestId; if (id == null) return;
    _ticks++;
    final timedOut = widget.poll * _ticks >= widget.timeout || (_started != null && DateTime.now().difference(_started!) >= widget.timeout);
    try {
      final r = await widget.api.verifyContactStatus(id);
      final s = str(r['status'] ?? r['answer']).toLowerCase();
      if (!mounted) return;
      if (_final(s)) { _timer?.cancel(); setState(() { status = s; answer = r; asking = false; }); return; }
    } catch (_) { /* keep waiting; the node may be busy */ }
    if (timedOut && mounted) { _timer?.cancel(); setState(() { status = 'expired'; asking = false; }); }
    else if (mounted) { setState(() {}); }
  }

  Future<void> _setOptIn(bool on) async {
    final tok = await Presence.instance.token(context, widget.api, 'identity_settings', why: 'Change "Let my family check it\'s really me"');
    if (tok == null) return;
    try {
      final r = await widget.api.setIdentitySettings({'let_family_check': on}, presence: tok);
      if (mounted) setState(() => optIn = r['let_family_check'] is bool ? r['let_family_check'] as bool : on);
    } catch (e) { if (mounted) say(context, plainError(e)); }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final waiting = asking && !_final(status);
    final left = _started == null ? 0 : (widget.timeout - widget.poll * _ticks).inSeconds.clamp(0, widget.timeout.inSeconds);
    return Scaffold(appBar: AppBar(title: const Text('Verify a contact')), body: SafeArea(child: PageBody(children: [
      Text('Someone says they are family and needs help? Guardian asks their own phone whether it is really them. They answer with one tap.',
          style: t.bodyLarge),
      const SizedBox(height: Gap.l),
      if (status.isEmpty || status == 'sending') ...[
        Text('Who do they say they are?', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
        const SizedBox(height: Gap.s),
        if (loading) Skeleton.card(lines: 2)
        else if (people.isEmpty) G2Card(child: EmptyState(icon: Icons.diversity_3_outlined, title: 'Nobody to ask yet',
            body: error ?? 'Add family to your trusted circle first. Each person answers from their own phone.', action: widget.open == null ? null : 'Open my circle',
            onAction: () => widget.open?.call('family.circle')))
        else G2Card(padding: const EdgeInsets.symmetric(vertical: Gap.xs), child: RadioGroup<String>(groupValue: who,
            onChanged: (v) => setState(() { who = v; whoLabel = people.firstWhere((p) => p['claimed'] == v, orElse: () => {})['label']?.toString(); }),
            child: Column(children: [
              for (final p in people) RadioListTile<String>(value: str(p['claimed']), title: Text(str(p['label']), style: const TextStyle(fontWeight: FontWeight.w700)),
                  enabled: p['can_check'] != false,
                  subtitle: Text(p['can_check'] == false ? "Hasn't switched on \"Let my family check it's really me\"" : str(p['role']) == 'verifier' ? 'In your trusted circle' : 'Family')),
            ]))),
        const SizedBox(height: Gap.l),
        Text('How are they in touch?', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
        const SizedBox(height: Gap.s),
        Wrap(spacing: Gap.s, runSpacing: Gap.s, children: [
          for (final c in kVerifyChannels) ChoiceChip(avatar: Icon(c.$3, size: 18), label: Text(c.$2), selected: channel == c.$1, onSelected: (_) => setState(() => channel = c.$1)),
        ]),
        const SizedBox(height: Gap.m),
        TextField(controller: note, maxLength: 120, decoration: const InputDecoration(labelText: 'Anything to add (optional)', hintText: 'e.g. Says he is in trouble and needs money')),
        const SizedBox(height: Gap.s),
        FilledButton.icon(onPressed: who == null || asking ? null : _ask, icon: const Icon(Icons.send_to_mobile_outlined),
            label: Text(who == null ? 'Pick who they say they are' : 'Ask ${whoLabel ?? 'them'} now')),
        const SizedBox(height: Gap.m),
        Text('While you wait: do not send money, gift cards or codes, and do not stay on a call that is rushing you.', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
      ],
      if (waiting) G2Card(child: Column(children: [
        const SizedBox(height: Gap.s),
        const CircularProgressIndicator(),
        const SizedBox(height: Gap.l),
        Text('Asking ${whoLabel ?? 'them'} on their own phone...', textAlign: TextAlign.center, style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
        const SizedBox(height: Gap.xs),
        Text('Most people answer within a minute. Guardian gives up in ${(left / 60).ceil()} min.', textAlign: TextAlign.center, style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
      ])),
      if (_final(status)) VerifyResult(status: status, who: whoLabel ?? 'them', reply: answer,
          onSafeWord: widget.open == null ? null : () => widget.open!('protect.safeword'),
          onAgain: () => setState(() { status = ''; requestId = null; asking = false; })),
      const G2Section('When family checks on you'),
      G2Card(child: SwitchListTile(contentPadding: EdgeInsets.zero, value: optIn ?? true, onChanged: widget.api.linked ? _setOptIn : null,
          title: const Text("Let my family check it's really me"),
          subtitle: const Text('When someone in your family asks, your phone shows "Are you contacting them right now?" with Yes, No and Not me.'))),
    ])));
  }
}

/// The answer, in plain words with one next step.
class VerifyResult extends StatelessWidget {
  final String status, who; final Map<String, dynamic> reply; final VoidCallback? onSafeWord; final VoidCallback onAgain;
  const VerifyResult({super.key, required this.status, required this.who, required this.reply, required this.onAgain, this.onSafeWord});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final yes = status == 'yes' || status == 'confirmed';
    final no = status == 'no' || status == 'not_me' || status == 'not_them' || status == 'denied';
    final l = yes ? Level.auto : no ? Level.block : Level.confirm;
    final title = yes ? 'It really is $who' : no ? 'It is NOT $who' : "Couldn't confirm";
    final body = str(reply['message']).isNotEmpty ? str(reply['message']) : yes
        ? '$who said yes on their own phone. Even so: if they ask for money, gift cards or codes, hang up and call them back on the number you already have.'
        : no ? '$who says it is not them. Someone may be pretending to be them. Hang up or stop replying now. Your family has been told.'
        : 'No answer from $who\'s phone. Call them back on the number you already have, not the one that called you, and ask the family safe word.';
    return G2Card(color: l.wash(context), border: l.accent, child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [Icon(yes ? Icons.verified : no ? Icons.gpp_bad : Icons.help_outline, color: l.ink(context), size: 32), const SizedBox(width: Gap.m),
        Expanded(child: Text(title, style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800, color: l.ink(context))))]),
      const SizedBox(height: Gap.s),
      Text(body, style: t.bodyLarge),
      for (final a in strs(reply['advice'])) Padding(padding: const EdgeInsets.only(top: Gap.xs), child: Text('- $a', style: t.bodyMedium)),
      const SizedBox(height: Gap.m),
      Wrap(spacing: Gap.s, runSpacing: Gap.s, children: [
        if (!yes && onSafeWord != null) FilledButton.icon(onPressed: onSafeWord, icon: const Icon(Icons.key_outlined), label: const Text('Check the safe word')),
        OutlinedButton(onPressed: onAgain, child: const Text('Check someone else')),
      ]),
    ]));
  }
}

/// The CLAIMED person's phone: "Are you contacting <name> right now by phone?" Yes / No / Not me.
class VerifyAnswerScreen extends StatefulWidget {
  final Api api; final Map<String, dynamic> request;
  const VerifyAnswerScreen({super.key, required this.api, required this.request});
  @override
  State<VerifyAnswerScreen> createState() => _VerifyAnswerScreenState();
}

class _VerifyAnswerScreenState extends State<VerifyAnswerScreen> {
  String? sent; bool busy = false;
  String get id => str(widget.request['id'] ?? widget.request['request_id']);
  String get from { final f = str(widget.request['from'] ?? widget.request['asker_label'] ?? widget.request['asker'] ?? widget.request['member_label']); return f.isEmpty ? 'your family member' : f; }
  String get channel => str(widget.request['channel']);

  static String question(String from, String channel) {
    final how = switch (channel) { 'call' || 'phone' => 'a phone call', 'text' || 'sms' => 'text message', 'email' => 'email', 'video' => 'a video call', _ => 'a message' };
    return channel == 'in_person' ? 'Are you with $from in person right now?' : 'Are you contacting $from right now by $how?';
  }

  Future<void> _answer(String a) async {
    if (busy) return;
    if (a == 'yes' && !await Unlock.instance.confirm(context, 'Confirm it is really you saying yes')) return;
    setState(() => busy = true);
    try {
      await widget.api.verifyContactAnswer(id, a);
      IdentityBridge.cancelVerify(id);
      if (mounted) setState(() => sent = a);
    } catch (e) { if (mounted) say(context, plainError(e)); }
    if (mounted) setState(() => busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return Scaffold(appBar: AppBar(title: const Text('Is it really you?')), body: SafeArea(child: PageBody(children: [
      const SizedBox(height: Gap.l),
      Center(child: IconTile(Icons.record_voice_over_outlined, color: cs.primary, size: 72)),
      const SizedBox(height: Gap.l),
      Text(str(widget.request['question']).isNotEmpty ? str(widget.request['question']) : question(from, channel), textAlign: TextAlign.center, style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800)),
      if (str(widget.request['note']).isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text('They said: "${str(widget.request['note'])}"', textAlign: TextAlign.center, style: t.bodyLarge)),
      const SizedBox(height: Gap.s),
      Text('Only say yes if it is you. If it is not, someone may be pretending to be you, and $from will be warned.', textAlign: TextAlign.center,
          style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
      const SizedBox(height: Gap.xl),
      if (sent == null) ...[
        FilledButton.icon(onPressed: busy ? null : () => _answer('yes'), icon: const Icon(Icons.check), label: const Text("Yes, it's me"),
            style: FilledButton.styleFrom(minimumSize: const Size.fromHeight(56), backgroundColor: Level.auto.accent)),
        const SizedBox(height: Gap.m),
        FilledButton.icon(onPressed: busy ? null : () => _answer('no'), icon: const Icon(Icons.close), label: const Text('No'),
            style: FilledButton.styleFrom(minimumSize: const Size.fromHeight(56), backgroundColor: Level.block.accent)),
        const SizedBox(height: Gap.m),
        OutlinedButton.icon(onPressed: busy ? null : () => _answer('not_me'), icon: const Icon(Icons.person_off_outlined), label: const Text("Not me, I don't know about this"),
            style: OutlinedButton.styleFrom(minimumSize: const Size.fromHeight(56))),
      ] else G2Card(color: (sent == 'yes' ? Level.auto : Level.block).wash(context), child: Text(
          sent == 'yes' ? 'Thanks. $from has been told it really is you.' : 'Thanks. $from has been told it is not you, and your family has been warned.',
          style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700))),
    ])));
  }
}

// ------------------------------------------------------------------ the action ledger
const kLedgerWords = {
  'alias.create': 'Made an email alias', 'alias.delete': 'Deleted an email alias', 'alias.disable': 'Turned off an email alias', 'alias.enable': 'Turned an email alias back on',
  'vault.add': 'Added to your vault', 'vault.delete': 'Removed from your vault', 'vault.edit': 'Changed your vault',
  'verify_contact': 'Checked a contact', 'verify-contact': 'Checked a contact', 'run_exposure_scan': 'Checked what is exposed', 'start_optout': 'Started opt-out letters',
  'create_alias': 'Made an email alias', 'check_number': 'Checked a phone number', 'check_headers': "Checked an email's headers", 'check_link': 'Checked a link',
  'check_photo': 'Checked a photo', 'freeze_reminder': 'Set a credit freeze reminder', 'add_vault_item': 'Opened the vault form', 'explain_finding': 'Explained a finding',
  'freeze.update': 'Updated a credit freeze', 'key.enrol': 'Set up the fingerprint check', 'keys': 'Set up the fingerprint check',
  'freeze_status': 'Updated a credit freeze', 'identity_key': 'Changed the fingerprint check', 'vault_edit': 'Changed your vault',
  'identity_settings': 'Changed your Identity Shield settings', 'delete_alias': 'Deleted an email alias', 'disable_alias': 'Turned off an email alias',
  'enable_alias': 'Turned an email alias back on', 'alias_create': 'Made an email alias', 'alias_delete': 'Deleted an email alias',
};

class LedgerScreen extends StatefulWidget {
  final Api api;
  /// Tests hand in rows instead of asking the node.
  final List<Map<String, dynamic>>? rows;
  const LedgerScreen({super.key, required this.api, this.rows});
  @override
  State<LedgerScreen> createState() => _LedgerScreenState();
}

class _LedgerScreenState extends State<LedgerScreen> {
  List<Map<String, dynamic>>? rows; String? error;
  @override
  void initState() { super.initState(); rows = widget.rows; if (rows == null) _load(); }
  Future<void> _load() async {
    try { final r = await widget.api.identityLedger(); if (mounted) setState(() { rows = listIn(r, ['entries', 'actions', 'ledger', 'items']); error = null; }); }
    catch (e) { if (mounted) setState(() { error = plainError(e); rows ??= []; }); }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final list = rows;
    return Scaffold(appBar: AppBar(title: const Text('What Guardian did for you')), body: SafeArea(child: PageBody(onRefresh: _load, children: [
      Text('Every action Guardian took for you, whether you did it or Guardian\'s helper did it after you tapped "Do it". The fingerprint mark means it was confirmed on your phone.',
          style: t.bodyLarge),
      const SizedBox(height: Gap.l),
      if (list == null) Skeleton.card(lines: 4)
      else if (list.isEmpty) G2Card(child: EmptyState(icon: Icons.history_edu_outlined, title: 'Nothing yet', body: error ?? 'Actions taken for you will be listed here.'))
      else G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
        for (final a in list) _LedgerRow(a: a, t: t, cs: cs),
      ])),
    ])));
  }
}

String _cap(String s) => s.isEmpty ? s : s[0].toUpperCase() + s.substring(1);

class _LedgerRow extends StatelessWidget {
  final Map<String, dynamic> a; final TextTheme t; final ColorScheme cs;
  const _LedgerRow({required this.a, required this.t, required this.cs});
  @override
  Widget build(BuildContext context) {
    final ai = str(a['actor']).toLowerCase() == 'ai';
    final action = str(a['action']);
    final st = str(a['status']).toLowerCase();
    final bad = st == 'failed' || st == 'refused' || st == 'error' || st == 'denied';
    final words = kLedgerWords[action] ?? (str(a['label']).isNotEmpty ? _cap(str(a['label'])) : action.isEmpty ? 'An action' : action.replaceAll(RegExp(r'[._]'), ' '));
    final target = str(a['target']);
    return G2Row(dense: true,
      leading: IconTile(ai ? Icons.auto_awesome : Icons.person_outline, color: ai ? cs.tertiary : cs.primary, size: 40),
      title: words,
      subtitle: [if (target.isNotEmpty) target, ai ? 'Guardian\'s helper, after your tap' : 'You', agoOf(whenOf(a['ts'] ?? a['at']))].where((s) => s.isNotEmpty).join(' · '),
      trailing: Row(mainAxisSize: MainAxisSize.min, children: [
        if (a['presence'] == true) Padding(padding: const EdgeInsets.only(right: 4), child: Icon(Icons.fingerprint, size: 20, color: Level.auto.ink(context), semanticLabel: 'Confirmed with fingerprint')),
        if (st.isNotEmpty) Text(bad ? 'Not done' : st == 'done' || st == 'ok' || st == 'success' ? 'Done' : st, style: t.labelMedium?.copyWith(
            color: bad ? Level.block.ink(context) : cs.onSurfaceVariant, fontWeight: FontWeight.w700)),
      ]));
  }
}

// ------------------------------------------------------------------ Ask Guardian action cards
class AdvisorAction {
  final String id, intent, title, why, presenceAction; final bool sensitive; final Map<String, dynamic> params;
  const AdvisorAction({required this.id, required this.intent, required this.title, this.why = '', this.sensitive = false, this.params = const {},
      this.presenceAction = ''});
  static List<AdvisorAction> fromReply(Map<String, dynamic> r) => [
    for (final a in maps(r['actions'])) if (str(a['id'] ?? a['action_id']).isNotEmpty)
      AdvisorAction(id: str(a['id'] ?? a['action_id']), intent: str(a['intent']), title: str(a['title']).isEmpty ? (kLedgerWords[str(a['intent'])] ?? 'Do this for me') : str(a['title']),
          why: str(a['why']), sensitive: a['sensitive'] == true, params: mapOf(a['params']),
          presenceAction: str(a['presence_action']).isNotEmpty ? str(a['presence_action']) : 'ai_action:${str(a['intent'])}'),
  ];

  /// The screen an intent belongs to on the phone (the AI never takes a value in chat: forms open here).
  String get route => switch (intent) {
    'run_exposure_scan' || 'explain_finding' => 'protect.exposure', 'start_optout' => 'protect.optout', 'create_alias' => 'identity.aliases',
    'check_number' => str(params['number']).isEmpty ? 'identity.number' : 'identity.number:${str(params['number'])}',
    'check_headers' => 'identity.headers', 'check_link' => 'protect.check', 'check_photo' => 'identity.photo',
    'verify_contact' => 'identity.verify', 'freeze_reminder' => 'identity.freezes',
    'add_vault_item' => str(params['kind']).isEmpty ? 'identity.vault.add' : 'identity.vault.add:${str(params['kind'])}', _ => '' };

  /// One line for what came back from POST /api/f/advisor/act ({ok, intent, title, result: {...}, presence}).
  static String resultWords(String intent, Map<String, dynamic> reply) {
    final res = mapOf(reply['result']);
    final msg = str(reply['message']);
    if (reply['ok'] == false || (numOf(reply['_status']) ?? 200) >= 400) return msg.isEmpty ? 'Not done.' : msg;
    switch (intent) {
      case 'check_number':
        final n = mapOf(res['number']);
        final lt = kLineTypeWords[str(n['line_type'])] ?? '';
        final adv = str(n['advice']);
        return [if (lt.isNotEmpty) lt, if (str(n['place'] ?? n['region']).isNotEmpty) 'from ${str(n['place'] ?? n['region'])}', if (adv.isNotEmpty) adv].join('. ');
      case 'check_headers':
        final h = mapOf(res['headers']);
        return str(h['advice']).isNotEmpty ? str(h['advice']) : 'Checked. Verdict: ${str(h['verdict'])}.';
      case 'check_link':
        final v = mapOf(res['verdict']);
        return str(v['advice']).isNotEmpty ? str(v['advice']) : 'Checked: ${str(v['level'] ?? v['category'])}.';
      case 'create_alias':
        var a = mapOf(res['alias']);
        if (mapOf(a['alias']).isNotEmpty) a = mapOf(a['alias']);          // shield_tools answers {alias: {...}}
        final addr = str(a['alias'] ?? a['email']);
        return addr.isEmpty ? 'Alias made.' : 'Made $addr. Use it to sign up there.';
      case 'run_exposure_scan': return 'Started the check. Results appear in My exposure in a few minutes.';
      case 'start_optout': return 'Your removal letters are ready in Opt me out.';
      case 'verify_contact': return 'Asked them on their own phone. Open it to see the answer.';
      case 'freeze_reminder': return 'Here are the freeze pages. Guardian will remind you.';
      case 'add_vault_item': return str(res['note']).isNotEmpty ? str(res['note']) : 'Open the form to type it in.';
    }
    return msg.isEmpty ? 'Done.' : msg;
  }
}

const kLineTypeWords = {'mobile': 'A mobile phone', 'landline': 'A landline', 'voip': 'An internet (VoIP) number', 'toll_free': 'A toll-free number',
  'premium': 'A premium-rate number', 'unknown': 'Line type not known'};

/// One proposed action: title, why, "Do it" (the fingerprint first when it is sensitive), then the result.
class ActionCard extends StatefulWidget {
  final Api api; final AdvisorAction action; final void Function(String route) open;
  const ActionCard({super.key, required this.api, required this.action, required this.open});
  @override
  State<ActionCard> createState() => _ActionCardState();
}

class _ActionCardState extends State<ActionCard> {
  bool busy = false; String? result; bool failed = false; String route = '';

  Future<void> _go({bool forcePresence = false}) async {
    final a = widget.action;
    String? tok;
    if (a.sensitive || forcePresence) {
      tok = await Presence.instance.token(context, widget.api, a.presenceAction, why: a.title);
      if (tok == null) return;
    }
    setState(() => busy = true);
    try {
      final r = await widget.api.advisorAct(a.id, presence: tok);
      final code = (numOf(r['_status']) ?? 200).toInt();
      if (code == 428 && tok == null && mounted) { setState(() => busy = false); await _go(forcePresence: true); return; }   // the node wants the fingerprint
      final res = mapOf(r['result']);
      var open = str(res['open'] ?? r['open'] ?? r['route']);
      if (open == 'identity.vault.add' && str(res['kind']).isNotEmpty) open = 'identity.vault.add:${str(res['kind'])}';
      if (open.isEmpty && code < 400 && a.intent == 'verify_contact') open = 'identity.verify';
      route = open.isEmpty && code >= 400 ? a.route : open;
      if (mounted) setState(() { result = AdvisorAction.resultWords(a.intent, r); failed = r['ok'] == false || code >= 400; });
    } catch (e) {
      if (mounted) setState(() { result = plainError(e); failed = true; route = a.route; });
    }
    if (mounted) setState(() => busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final a = widget.action;
    return Padding(padding: const EdgeInsets.only(top: Gap.s), child: G2Card(padding: const EdgeInsets.all(Gap.m), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        Icon(a.sensitive ? Icons.fingerprint : Icons.bolt_outlined, color: a.sensitive ? Level.confirm.ink(context) : cs.primary),
        const SizedBox(width: Gap.s),
        Expanded(child: Text(a.title, style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800))),
      ]),
      if (a.why.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 2), child: Text(a.why, style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant))),
      if (a.sensitive && result == null) Padding(padding: const EdgeInsets.only(top: 2), child: Text('Needs your fingerprint first.', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
      const SizedBox(height: Gap.s),
      if (result == null) Wrap(spacing: Gap.s, runSpacing: Gap.xs, crossAxisAlignment: WrapCrossAlignment.center, children: [
        FilledButton.icon(onPressed: busy ? null : _go, icon: busy ? const SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2)) : Icon(a.sensitive ? Icons.fingerprint : Icons.check),
            label: const Text('Do it'), style: FilledButton.styleFrom(minimumSize: const Size(0, 44))),
        TextButton(onPressed: () => widget.open('identity.ledger'), child: const Text('What Guardian did')),
      ]) else ...[
        Text(result!, style: t.bodyMedium?.copyWith(color: failed ? Level.block.ink(context) : Level.auto.ink(context), fontWeight: FontWeight.w600)),
        Wrap(spacing: Gap.s, children: [
          if (route.isNotEmpty) TextButton(onPressed: () => widget.open(route), child: const Text('Open it')),
          TextButton(onPressed: () => widget.open('identity.ledger'), child: const Text('See it on the record')),
        ]),
      ],
    ])));
  }
}
