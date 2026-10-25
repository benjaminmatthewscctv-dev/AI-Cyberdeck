// Part 8B (CONTRACT-PART8B.md, Module F) - household-only lookups on the phone ("family checks").
//   FamilyChecksScreen    - "Check a family member": the person is PICKED from the circle (there is no box to type a name
//                           in), only people who said yes can be picked, and every look needs this phone's fingerprint key.
//   FamilyExposureScreen  - one person's My exposure results, a new check, the people-search link-outs and the photo check,
//                           each behind a fresh presence token ("covered_lookup"); the person is told every time.
//   WhoMayCheckMeScreen   - "Who may check me": say yes per person (fingerprint) or switch off (no fingerprint), the child
//                           mark (an owner, for a child's phone) and power of attorney (only from the member's own phone).
//   CheckHistoryScreen    - "Checks on me" and "checks I ran".
//   PhotoLinksScreen      - reverse image search link-outs to find accounts copying someone's photos.
// Guardian never searches for anyone outside the household, and never scrapes a people-search site: those are links.
import 'dart:async';
import 'package:flutter/material.dart';
import '../api.dart';
import 'exposure.dart';
import 'levels.dart';
import 'models.dart';
import 'presence.dart';
import 'ui.dart';

const kCircleRoleWords = {'owner': 'Protected member', 'verifier': 'Verifies for the family', 'caregiver': 'Caregiver'};
String circleRoleWords(String role) => kCircleRoleWords[role] ?? (role.isEmpty ? 'In the circle' : role);

/// "Set up the fingerprint check" when the node said this phone needs a key first (403 detail.enrol).
class EnrolNeededCard extends StatefulWidget {
  final Api api; final String message; final VoidCallback? onDone;
  const EnrolNeededCard({super.key, required this.api, this.message = '', this.onDone});
  @override
  State<EnrolNeededCard> createState() => _EnrolNeededCardState();
}

class _EnrolNeededCardState extends State<EnrolNeededCard> {
  bool busy = false;
  Future<void> _enrol() async {
    setState(() => busy = true);
    final err = await Presence.instance.enrol(widget.api);
    if (!mounted) return;
    setState(() => busy = false);
    if (err == null) { say(context, 'Done. This phone now asks for your fingerprint before checking anyone.'); widget.onDone?.call(); return; }
    if (err == 'lost_key' && Presence.instance is KeystorePresence) { await (Presence.instance as KeystorePresence).offerRecovery(context, widget.api); return; }
    say(context, err.startsWith('server:') ? err.substring(7) : (presenceProblem(err) ?? 'Cancelled.'));
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    return G2Card(key: const ValueKey('enrol-needed'), color: Level.confirm.wash(context), border: Level.confirm.accent, child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [IconTile(Icons.fingerprint, color: Level.confirm.ink(context)), const SizedBox(width: Gap.m),
        Expanded(child: Text('Set up the fingerprint check first', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)))]),
      const SizedBox(height: Gap.s),
      Text(widget.message.isNotEmpty ? widget.message
          : "Checking a family member's exposure always needs this phone's fingerprint check, so nobody holding your phone can look them up.",
          style: t.bodyMedium),
      const SizedBox(height: Gap.m),
      FilledButton.icon(onPressed: busy ? null : _enrol, icon: const Icon(Icons.fingerprint), label: const Text('Set up the fingerprint check')),
    ]));
  }
}

// ------------------------------------------------------------------ Check a family member
class FamilyChecksScreen extends StatefulWidget {
  final Api api; final LinkOpener? opener;
  /// Open this member's screen straight away (route "family.checks:<member>"), if they may be checked.
  final String initialMember;
  const FamilyChecksScreen({super.key, required this.api, this.opener, this.initialMember = ''});
  @override
  State<FamilyChecksScreen> createState() => _FamilyChecksScreenState();
}

class _FamilyChecksScreenState extends State<FamilyChecksScreen> {
  Map<String, dynamic>? r; String? err; bool? enrolled; bool opened = false;
  @override
  void initState() {
    super.initState();
    _load();
    Presence.instance.enrolled().then((e) { if (mounted) setState(() => enrolled = e); });
  }

  Future<void> _load() async {
    if (!widget.api.linked) { setState(() => err = 'Link this phone to Security Center first.'); return; }
    try {
      final v = await widget.api.coveredPeople();
      if (!mounted) return;
      setState(() { r = v; err = null; });
      if (!opened && widget.initialMember.isNotEmpty) {
        opened = true;
        final p = maps(v['people']).where((p) => str(p['member']) == widget.initialMember && p['i_may_check'] == true).firstOrNull;
        if (p != null) _openPerson(p);
      }
    } catch (e) { if (mounted) setState(() => err = e.toString()); }
  }

  Future<void> _openPerson(Map<String, dynamic> p) async {
    final lim = mapOf(r?['limits']);
    await push(context, FamilyExposureScreen(api: widget.api, member: str(p['member']), label: str(p['label']).isEmpty ? 'them' : str(p['label']),
        perDay: (numOf(lim['lookups_per_day']) ?? 3).toInt(), opener: widget.opener));
    if (mounted) _load();
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final v = r;
    final me = mapOf(v?['me']);
    final people = maps(v?['people']);
    final may = people.where((p) => p['i_may_check'] == true).toList();
    final not = people.where((p) => p['i_may_check'] != true).toList();
    final perDay = (numOf(mapOf(v?['limits'])['lookups_per_day']) ?? 3).toInt();
    return Scaffold(appBar: AppBar(title: const Text('Check a family member')), body: SafeArea(child: PageBody(onRefresh: _load, maxWidth: 760, children: [
      Text('Run an exposure check for someone in your family circle, only if they said yes from their own phone. They are told each '
          'time, and Guardian allows $perDay checks a day for each person.', style: t.bodyLarge),
      const SizedBox(height: Gap.l),
      if (enrolled == false) Padding(padding: const EdgeInsets.only(bottom: Gap.m),
          child: EnrolNeededCard(api: widget.api, onDone: () => setState(() => enrolled = true))),
      if (v == null && err == null) Skeleton.card()
      else if (v == null) G2Card(child: EmptyState(icon: Icons.cloud_off_outlined, title: 'Not available right now', body: err, action: 'Try again', onAction: _load))
      else if (me['minor'] == true) const G2Card(child: EmptyState(icon: Icons.child_care_outlined, title: "A child's phone can't check someone else",
          body: 'Ask a parent if you are worried about someone in the family.'))
      else ...[
        const G2Section('People you may check'),
        if (may.isEmpty) const G2Card(child: EmptyState(icon: Icons.diversity_3, title: 'Nobody yet',
            body: 'A family member chooses this themselves, in Guardian on their own phone: My exposure, then "Who may check me".'))
        else G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
          for (final p in may) G2Row(key: ValueKey('check-${str(p['member'])}'), onTap: () => _openPerson(p),
              leading: CircleAvatar(backgroundColor: cs.primaryContainer, child: Icon(Icons.person_search_outlined, color: cs.onPrimaryContainer)),
              title: str(p['label']), subtitle: [circleRoleWords(str(p['role'])), if (p['minor'] == true) 'Child', 'They said yes'].join(' · '),
              trailing: const Icon(Icons.chevron_right)),
        ])),
        if (not.isNotEmpty) ...[
          const G2Section('Not yet'),
          G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
            for (final p in not) G2Row(dense: true, leading: CircleAvatar(backgroundColor: cs.surfaceContainerHighest, child: Icon(Icons.lock_outline, color: cs.outline)),
                title: str(p['label']), subtitle: "Hasn't said yes. Only they can, from their own phone."),
          ])),
        ],
      ],
      const G2Section('Also'),
      G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
        G2Row(dense: true, leading: Icon(Icons.how_to_reg_outlined, color: cs.primary), title: 'Who may check me', trailing: const Icon(Icons.chevron_right),
            onTap: () => push(context, WhoMayCheckMeScreen(api: widget.api))),
        G2Row(dense: true, leading: Icon(Icons.history, color: cs.primary), title: 'Checks on me and checks I ran', trailing: const Icon(Icons.chevron_right),
            onTap: () => push(context, CheckHistoryScreen(api: widget.api))),
        G2Row(dense: true, leading: Icon(Icons.image_search, color: cs.primary), title: 'Is someone using my photos?', trailing: const Icon(Icons.chevron_right),
            onTap: () => push(context, PhotoLinksScreen(api: widget.api, opener: widget.opener))),
      ])),
    ])));
  }
}

// ------------------------------------------------------------------ one person's results
class FamilyExposureScreen extends StatefulWidget {
  final Api api; final String member, label; final int perDay; final LinkOpener? opener; final Duration pollEvery;
  const FamilyExposureScreen({super.key, required this.api, required this.member, required this.label, this.perDay = 3, this.opener,
      this.pollEvery = const Duration(milliseconds: 1500)});
  @override
  State<FamilyExposureScreen> createState() => _FamilyExposureScreenState();
}

class _FamilyExposureScreenState extends State<FamilyExposureScreen> {
  ExposureView? v; List<BrokerItem>? brokers; String? err; bool needEnrol = false, busy = false, scanning = false, scanned = false;
  String scanLine = ''; double? scanP;
  LinkOpener get _opener => widget.opener ?? openOutside;

  /// Every look at another member: a fresh fingerprint (presence "covered_lookup"), then the request. Null when cancelled
  /// or refused (the reason is shown).
  Future<Map<String, dynamic>?> _lookup(String why, Future<Map<String, dynamic>> Function(String token) f) async {
    final tok = await Presence.instance.token(context, widget.api, 'covered_lookup', why: why);
    if (tok == null || !mounted) return null;
    setState(() { busy = true; err = null; });
    try {
      final r = await f(tok);
      if (mounted) setState(() => needEnrol = false);
      return r;
    } on ApiError catch (e) {
      if (mounted) setState(() { needEnrol = e.needsEnrol; err = e.message; });
    } catch (e) {
      if (mounted) setState(() => err = e.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
    return null;
  }

  Future<void> _results() async {
    final r = await _lookup("Look at ${widget.label}'s exposure results", (t) => widget.api.exposure(member: widget.member, presence: t));
    if (r != null && mounted) setState(() { v = ExposureView.fromMap(r); scanned = false; });
  }

  Future<void> _scan() async {
    if (scanning) return;
    final r = await _lookup('Run an exposure check on ${widget.label}', (t) => widget.api.exposureScan(member: widget.member, presence: t));
    if (r == null || !mounted) return;
    final id = str(r['scan_id'] ?? r['id']);
    setState(() { scanning = true; scanP = null; scanLine = 'Checking...'; });
    if (id.isNotEmpty && !scanFinished(r)) {
      final deadline = DateTime.now().add(const Duration(minutes: 6));
      var misses = 0;
      while (mounted && DateTime.now().isBefore(deadline)) {
        await Future<void>.delayed(widget.pollEvery);
        Map<String, dynamic> s;
        try { s = await widget.api.exposureScanStatus(id); misses = 0; } catch (_) { if (++misses >= 3) break; continue; }
        if (!mounted) return;
        setState(() { scanP = scanProgressOf(s); final line = str(s['message'] ?? s['step']); if (line.isNotEmpty) scanLine = line; });
        if (scanFinished(s)) break;
      }
    }
    if (mounted) setState(() { scanning = false; scanned = true; });
  }

  Future<void> _brokers() async {
    final r = await _lookup('Open the people-search list for ${widget.label}', (t) => widget.api.exposureBrokers(member: widget.member, presence: t));
    if (r != null && mounted) setState(() => brokers = listIn(r, const ['brokers', 'sites', 'items']).map(BrokerItem.fromMap).toList());
  }

  Future<void> _photos() async {
    final r = await _lookup('Open the photo check for ${widget.label}', (t) => widget.api.coveredPhotos(member: widget.member, presence: t));
    if (r != null && mounted) await push(context, PhotoLinksScreen(api: widget.api, reply: r, label: widget.label, opener: widget.opener));
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final x = v; final b = brokers;
    final s = x?.score;
    return Scaffold(appBar: AppBar(title: Text("${widget.label}'s exposure")), body: SafeArea(child: PageBody(maxWidth: 760, children: [
      Text('${widget.label} is told each time you look. Only details ${widget.label} proved are theirs are checked, and Guardian allows '
          '${widget.perDay} checks a day.', style: t.bodyLarge),
      const SizedBox(height: Gap.l),
      if (needEnrol) Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: EnrolNeededCard(api: widget.api, message: err ?? '',
          onDone: () => setState(() { needEnrol = false; err = null; })))
      else if (err != null) Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: G2Card(color: Level.confirm.wash(context), border: Level.confirm.accent,
          child: Text(err!, key: const ValueKey('covered-error'), style: t.bodyLarge))),
      if (x == null) G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('Their results stay closed until you confirm it is you.', style: t.bodyMedium),
        const SizedBox(height: Gap.m),
        SizedBox(width: double.infinity, child: FilledButton.icon(key: const ValueKey('covered-open'), onPressed: busy ? null : _results,
            icon: const Icon(Icons.fingerprint), label: Text("Open ${widget.label}'s results"))),
      ]))
      else G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Ring(value: (s ?? 0) / 100, color: scoreColor(s), size: 84, stroke: 9,
              center: Text(s == null ? '-' : '$s', key: const ValueKey('covered-score'), style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800))),
          const SizedBox(width: Gap.l),
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(x.openCount == 0 ? 'Nothing open right now' : '${x.openCount} thing${x.openCount == 1 ? '' : 's'} to fix',
                style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
            Text('${x.identifiers.length} proven detail${x.identifiers.length == 1 ? '' : 's'} checked', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
            if (x.lastScan != null) Text('Last checked ${agoOf(x.lastScan)}', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
          ])),
        ]),
        for (final f in x.open) G2Row(dense: true, leading: StatusDot(f.severity.level.accent, size: 12), title: f.title,
            subtitle: [f.severity.words, findingKind(f.kind).$1].join(' · ')),
        if (x.open.isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text(
            '${widget.label} fixes these from their own phone. You can help them do it in person.', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
      ])),
      if (scanning) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Bar(value: scanP ?? 0.05, color: cs.primary), Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text(scanLine, style: t.bodyMedium)),
      ])),
      if (scanned) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text("Check finished. Open the results again to see what changed.",
          key: const ValueKey('covered-scanned'), style: t.bodyMedium?.copyWith(fontWeight: FontWeight.w700))),
      const G2Section('More for this person'),
      G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
        if (x != null && scanned) G2Row(dense: true, leading: Icon(Icons.refresh, color: cs.primary), title: 'Open the new results', onTap: busy ? null : _results),
        G2Row(key: const ValueKey('covered-scan'), dense: true, leading: Icon(Icons.radar, color: cs.primary), title: 'Run a new check',
            subtitle: 'Asks for your fingerprint', onTap: busy || scanning ? null : _scan),
        G2Row(key: const ValueKey('covered-brokers'), dense: true, leading: Icon(Icons.person_search_outlined, color: cs.primary), title: 'People-search sites',
            subtitle: 'Links you open yourself', onTap: busy ? null : _brokers),
        G2Row(key: const ValueKey('covered-photos'), dense: true, leading: Icon(Icons.image_search, color: cs.primary), title: 'Is someone using their photos?',
            subtitle: 'Reverse image search links', onTap: busy ? null : _photos),
      ])),
      if (b != null) ...[
        const G2Section('People-search sites'),
        if (b.isEmpty) const G2Card(child: Text('No people-search sites to show.'))
        else G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
          for (final i in b) G2Row(dense: true, leading: const Icon(Icons.travel_explore_outlined), title: i.name,
              subtitle: kBrokerStatus[i.status] ?? 'Not checked yet',
              trailing: Row(mainAxisSize: MainAxisSize.min, children: [
                if (i.search != null) TextButton(onPressed: () => _opener(i.search!), child: const Text('Search')),
                if (i.optout != null) TextButton(onPressed: () => _opener(i.optout!), child: const Text('Opt out')),
              ])),
        ])),
        Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text('Guardian builds these links; it never searches these sites itself.',
            style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
      ],
    ])));
  }
}

// ------------------------------------------------------------------ Who may check me
class WhoMayCheckMeScreen extends StatefulWidget {
  final Api api;
  const WhoMayCheckMeScreen({super.key, required this.api});
  @override
  State<WhoMayCheckMeScreen> createState() => _WhoMayCheckMeScreenState();
}

class _WhoMayCheckMeScreenState extends State<WhoMayCheckMeScreen> {
  Map<String, dynamic>? people, consent; String? err; bool busy = false;
  @override
  void initState() { super.initState(); _load(); }

  Future<void> _load() async {
    if (!widget.api.linked) { setState(() => err = 'Link this phone to Security Center first.'); return; }
    try {
      final p = await widget.api.coveredPeople();
      final c = await widget.api.coveredConsent();
      if (mounted) setState(() { people = p; consent = c; err = null; });
    } catch (e) { if (mounted) setState(() => err = e.toString()); }
  }

  Future<void> _run(Future<Map<String, dynamic>> Function() f) async {
    setState(() => busy = true);
    try {
      final r = await f();
      if (mounted && str(r['message']).isNotEmpty) say(context, str(r['message']));
    } catch (e) { if (mounted) say(context, e.toString()); }
    if (mounted) setState(() => busy = false);
    await _load();
  }

  /// Saying yes needs the fingerprint; switching off never does.
  Future<void> _consent(String requester, bool allow, String who, {String? subject, String? subjectLabel}) async {
    String? tok;
    if (allow) {
      tok = await Presence.instance.token(context, widget.api, 'covered_consent',
          why: subject == null ? 'Let $who check your exposure' : 'Let $who check ${subjectLabel ?? 'them'}');
      if (tok == null) return;
    }
    await _run(() => widget.api.coveredSetConsent(requester, allow, subject: subject, presence: tok));
  }

  Future<void> _minor(String member, bool minor, String who) async {
    final tok = await Presence.instance.token(context, widget.api, 'covered_consent', why: minor ? "Mark $who's phone as a child's" : 'Clear the child mark for $who');
    if (tok == null) return;
    await _run(() => widget.api.coveredSetMinor(member, minor, tok));
  }

  Future<void> _poa(Map<String, dynamic> body, String why) async {
    final tok = await Presence.instance.token(context, widget.api, 'covered_consent', why: why);
    if (tok == null) return;
    await _run(() => widget.api.coveredSetPoa(body, tok));
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final p = people, c = consent;
    final children = <Widget>[
      Text('Choose who in your family circle may run an exposure check for you. You are told every time they do, and you can switch '
          'anyone off here at any time.', style: t.bodyLarge),
      const SizedBox(height: Gap.m),
    ];
    if (p == null || c == null) {
      children.add(err == null ? Skeleton.card() : G2Card(child: EmptyState(icon: Icons.cloud_off_outlined, title: 'Not available right now', body: err, action: 'Try again', onAction: _load)));
    } else {
      final me = mapOf(p['me']);
      final meId = str(me['member']);
      final list = maps(p['people']);
      final mine = maps(c['consents']);
      final byReq = {for (final x in mine) str(x['requester']): x};
      final minorMe = me['minor'] == true || c['minor'] == true;
      if (str(c['notice']).isNotEmpty) {
        children.add(Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: G2Card(color: Level.notify.wash(context), border: Level.notify.accent,
            child: Text(str(c['notice']), style: t.bodyMedium))));
      }
      if (minorMe) {
        children.add(G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text("This phone is marked as a child's", style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
          Text('A parent can agree to checks for you. You are still told about every check, and you can switch anyone off below.', style: t.bodyMedium),
          const SizedBox(height: Gap.s),
          OutlinedButton(onPressed: busy ? null : () => _minor(meId, false, 'this phone'), child: const Text("This isn't a child's phone")),
        ])));
      }
      children.add(const G2Section('Who may check me'));
      children.add(G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.s, vertical: Gap.xs), child: Column(children: [
        SwitchListTile(key: const ValueKey('consent-verifiers'), value: byReq.containsKey('verifiers'),
            title: Text('Every verifier in the circle', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
            subtitle: Text(byReq['verifiers'] == null ? 'Off' : str(byReq['verifiers']!['how_words'])),
            onChanged: busy || (minorMe && !byReq.containsKey('verifiers')) ? null : (on) => _consent('verifiers', on, 'every verifier')),
        for (final q in list) SwitchListTile(key: ValueKey('consent-${str(q['member'])}'), value: q['they_may_check_me'] == true || byReq.containsKey(str(q['member'])),
            title: Text(str(q['label']), style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
            subtitle: Text(q['minor'] == true ? "A child's phone can't check anyone"
                : byReq[str(q['member'])] != null ? '${circleRoleWords(str(q['role']))} · ${str(byReq[str(q['member'])]!['how_words'])}'
                : circleRoleWords(str(q['role']))),
            onChanged: busy || q['minor'] == true || (minorMe && q['they_may_check_me'] != true) ? null
                : (on) => _consent(str(q['member']), on, str(q['label']))),
      ])));
      if (mine.isNotEmpty) {
        children.add(Align(alignment: Alignment.centerLeft, child: TextButton.icon(key: const ValueKey('consent-all-off'),
            onPressed: busy ? null : () => _consent('all', false, 'everyone'), icon: const Icon(Icons.block), label: const Text('Switch everyone off'))));
      }
      children.add(Padding(padding: const EdgeInsets.only(top: Gap.xs), child: Text('Saying yes asks for your fingerprint. Switching off never does.',
          style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))));

      // power of attorney: given only from the member's own phone
      final helpers = list.where((q) => const {'caregiver', 'verifier'}.contains(str(q['role'])) && q['minor'] != true).toList();
      if (!minorMe && helpers.isNotEmpty) {
        children.add(const G2Section('Power of attorney'));
        children.add(G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.s, vertical: Gap.xs), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Padding(padding: const EdgeInsets.fromLTRB(Gap.s, Gap.s, Gap.s, 0), child: Text(
              'If someone holds power of attorney for you, they can say yes to checks for you. Only you can give it, from this phone.', style: t.bodyMedium)),
          for (final q in helpers) SwitchListTile(key: ValueKey('poa-${str(q['member'])}'), value: q['poa_to_them'] == true,
              title: Text(str(q['label'])), subtitle: Text(circleRoleWords(str(q['role']))),
              onChanged: busy ? null : (on) => _poa({'caregiver': str(q['member']), 'on': on},
                  on ? 'Give ${str(q['label'])} power of attorney in Guardian' : 'End power of attorney for ${str(q['label'])}')),
        ])));
      }
      final poaFor = maps(c['poa_for']);
      if (poaFor.isNotEmpty) {
        children.add(const G2Section('You hold power of attorney for'));
        children.add(G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
          for (final e in poaFor) G2Row(dense: true, leading: const Icon(Icons.gavel_outlined), title: str(e['label']),
              trailing: TextButton(onPressed: busy ? null : () => _poa({'elder': str(e['elder']), 'on': false}, 'Give up power of attorney for ${str(e['label'])}'),
                  child: const Text('Give it up'))),
        ])));
      }

      // the child mark: an owner, for a child's phone
      final markable = list.where((q) => !const {'caregiver', 'verifier'}.contains(str(q['role']))).toList();
      if (str(me['role']) == 'owner' && !minorMe && markable.isNotEmpty) {
        children.add(const G2Section("Children's phones"));
        children.add(G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.s, vertical: Gap.xs), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Padding(padding: const EdgeInsets.fromLTRB(Gap.s, Gap.s, Gap.s, 0), child: Text(
              'A parent can agree to checks for a child. Mark only a real child\'s phone: an adult always decides for themselves.', style: t.bodyMedium)),
          for (final q in markable) SwitchListTile(key: ValueKey('minor-${str(q['member'])}'), value: q['minor'] == true,
              title: Text(str(q['label'])), subtitle: Text(q['minor'] == true ? "Marked as a child's phone" : 'An adult'),
              onChanged: busy ? null : (on) => _minor(str(q['member']), on, str(q['label']))),
        ])));
      }

      // agreeing for someone this phone speaks for (a parent for a child, a caregiver with power of attorney)
      for (final o in maps(c['for_others'])) {
        final oid = str(o['member']), olabel = str(o['label']);
        final theirs = {for (final x in maps(o['consents'])) str(x['requester'])};
        final who = [
          (member: meId, label: 'You', minor: false),
          for (final q in list) if (str(q['member']) != oid) (member: str(q['member']), label: str(q['label']), minor: q['minor'] == true),
        ];
        children.add(G2Section('For $olabel (${str(o['how']) == 'parent' ? 'your child' : 'power of attorney'})'));
        children.add(G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.s, vertical: Gap.xs), child: Column(children: [
          for (final q in who) SwitchListTile(key: ValueKey('for-$oid-${q.member}'), value: theirs.contains(q.member),
              title: Text('${q.label} may check $olabel'),
              onChanged: busy || q.minor ? null : (on) => _consent(q.member, on, q.label, subject: oid, subjectLabel: olabel)),
        ])));
      }
      children.add(const SizedBox(height: Gap.l));
      children.add(G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
        G2Row(dense: true, leading: Icon(Icons.history, color: cs.primary), title: 'Checks on me and checks I ran', trailing: const Icon(Icons.chevron_right),
            onTap: () => push(context, CheckHistoryScreen(api: widget.api))),
      ])));
    }
    return Scaffold(appBar: AppBar(title: const Text('Who may check me')), body: SafeArea(child: PageBody(onRefresh: _load, maxWidth: 760, children: children)));
  }
}

// ------------------------------------------------------------------ history
class CheckHistoryScreen extends StatefulWidget {
  final Api api;
  const CheckHistoryScreen({super.key, required this.api});
  @override
  State<CheckHistoryScreen> createState() => _CheckHistoryScreenState();
}

class _CheckHistoryScreenState extends State<CheckHistoryScreen> {
  Map<String, dynamic>? r; String? err;
  @override
  void initState() { super.initState(); _load(); }
  Future<void> _load() async {
    try { final v = await widget.api.coveredLookups(); if (mounted) setState(() { r = v; err = null; }); }
    catch (e) { if (mounted) setState(() { err = e.toString(); r ??= {}; }); }
  }

  Widget _rows(BuildContext context, List<Map<String, dynamic>> rows, String empty) {
    final cs = Theme.of(context).colorScheme;
    if (rows.isEmpty) return G2Card(child: Text(empty, style: Theme.of(context).textTheme.bodyMedium));
    return G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
      for (final e in rows.take(100)) G2Row(dense: true, leading: Icon(Icons.person_search_outlined, color: cs.primary),
          title: str(e['text']), subtitle: agoOf(whenOf(e['ts'])),
          trailing: e['presence'] == true ? Tooltip(message: 'Confirmed with a fingerprint', child: Icon(Icons.fingerprint, color: Level.auto.ink(context))) : null),
    ]));
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final v = r;
    return Scaffold(appBar: AppBar(title: const Text('Family checks')), body: SafeArea(child: PageBody(onRefresh: _load, maxWidth: 760, children: [
      Text('Every exposure check between family members, from the last ${numOf(v?['days'])?.toInt() ?? 90} days.', style: t.bodyLarge),
      if (v == null) ...[const SizedBox(height: Gap.l), Skeleton.card()]
      else ...[
        if (err != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text(err!)),
        const G2Section('Checks on me'),
        _rows(context, maps(v['of_me']), 'Nobody has checked your exposure.'),
        const G2Section('Checks I ran'),
        _rows(context, maps(v['mine']), 'You have not checked anyone.'),
        Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text('Not expected? Change who may check you, and tell your family.', style: t.bodySmall)),
      ],
    ])));
  }
}

// ------------------------------------------------------------------ photo check link-outs
const kPhotoLinksFallback = [
  {'id': 'google_lens', 'name': 'Google Lens', 'url': 'https://lens.google.com/'},
  {'id': 'bing_visual', 'name': 'Bing Visual Search', 'url': 'https://www.bing.com/visualsearch'},
  {'id': 'tineye', 'name': 'TinEye', 'url': 'https://tineye.com/'},
];

class PhotoLinksScreen extends StatefulWidget {
  final Api api; final LinkOpener? opener;
  /// A reply already fetched (someone else's, behind their consent and a presence token); null = this member's own.
  final Map<String, dynamic>? reply; final String label;
  const PhotoLinksScreen({super.key, required this.api, this.reply, this.label = '', this.opener});
  @override
  State<PhotoLinksScreen> createState() => _PhotoLinksScreenState();
}

class _PhotoLinksScreenState extends State<PhotoLinksScreen> {
  Map<String, dynamic>? r;
  LinkOpener get _opener => widget.opener ?? openOutside;
  @override
  void initState() {
    super.initState();
    r = widget.reply;
    if (r == null && widget.api.linked) {
      widget.api.coveredPhotos().then((v) { if (mounted) setState(() => r = v); }).catchError((_) { if (mounted) setState(() => r = {}); });
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final v = r ?? const <String, dynamic>{};
    final links = maps(v['links']).where((l) => str(l['url']).startsWith('https://')).toList();
    final shown = links.isEmpty ? kPhotoLinksFallback : links;
    final steps = strs(v['steps']);
    final who = widget.label.isEmpty || v['own'] == true ? 'you' : widget.label;
    return Scaffold(appBar: AppBar(title: Text(who == 'you' ? 'Is someone using my photos?' : "Is someone using $who's photos?")),
        body: SafeArea(child: PageBody(maxWidth: 760, children: [
      Text('Fake accounts copy real people\'s profile pictures. A reverse image search shows where else a photo of $who appears online.', style: t.bodyLarge),
      const SizedBox(height: Gap.l),
      for (final l in shown) Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: G2Card(onTap: () => _opener(Uri.parse(str(l['url']))),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [IconTile(Icons.image_search, color: cs.primary), const SizedBox(width: Gap.m),
          Expanded(child: Text(str(l['name']), style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800))), const Icon(Icons.open_in_new)]),
        for (final s in strs(l['steps'])) Padding(padding: const EdgeInsets.only(top: Gap.xs), child: Text('- $s', style: t.bodyMedium)),
      ]))),
      if (steps.isNotEmpty) G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        for (final s in steps) Padding(padding: const EdgeInsets.only(bottom: Gap.xs), child: Text(s, style: t.bodyMedium)),
      ])),
      const SizedBox(height: Gap.m),
      Text(str(v['note']).isNotEmpty ? str(v['note']) : 'Guardian never uploads or keeps the photo. You pick it on your own phone and the search site sees it, not Guardian.',
          style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
    ])));
  }
}
