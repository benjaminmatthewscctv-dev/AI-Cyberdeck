// Part 8B (CONTRACT-PART8B.md, Module E) - Scam watch on the phone.
//   SafeLookScreen  - "Safe look at a link" is the scam-watch report: urlscan.io opens the page on its own computers
//                     (an unlisted scan, never from home), and Guardian reads what it found by rules: what the page asks
//                     for, where it sends what you type, the brand it shows against its real address, and how old the
//                     site is. One plain verdict, a picture of the page, and report links the member opens and sends.
//   LookalikesScreen - fake copies of the family's real sites that Guardian blocks at home (read-only on a phone; the
//                     owner unblocks one in Security Center).
// Guardian never types anything into a page and never submits a form. Replies are read defensively.
import 'dart:async';
import 'package:flutter/material.dart';
import '../api.dart';
import 'exposure.dart' show openOutside, LinkOpener, Pill2;
import 'identity_tools.dart' show VerdictCard, FactRows, clipboardText, shieldLevel;
import 'levels.dart';
import 'models.dart';
import 'optout.dart' show ClipboardGuard;
import 'ui.dart';

// ------------------------------------------------------------------ words
/// What a page can ask for (scamwatch.py ASK kinds), when the node sends no label of its own.
const kAskWords = {
  'ssn': 'Your Social Security number', 'card': 'A card number', 'cvv': 'The security code on the back of a card',
  'otp': 'A one-time code', 'one_time_code': 'A one-time code', 'gift_card': 'Gift card numbers', 'password': 'A password',
  'dob': 'Your date of birth', 'date_of_birth': 'Your date of birth', 'id_photo': 'A photo of your ID',
};
String askWords(String kind) => kAskWords[kind] ?? (kind.isEmpty ? 'Something about you' : kind.replaceAll('_', ' '));

/// Where a form sends what is typed into it.
const kSendWords = {
  'same_site': 'This same website', 'other_domain': 'A different website', 'chat_bot': 'A chat-bot service',
  'paste_site': 'A public paste site',
};

/// The report's level: scamwatch.py says scam_likely | caution | looks_ok.
Level scamLevel(Map<String, dynamic> r) => switch (str(r['level']).toLowerCase()) {
  'scam_likely' => Level.block, 'caution' => Level.confirm, 'looks_ok' => Level.auto, _ => shieldLevel(r) };

/// "6 days old" / "about 3 years old" / "".
String ageWords(dynamic days) {
  final d = numOf(days);
  if (d == null) return '';
  if (d < 1) return 'Less than a day old';
  if (d < 60) return '${d.toInt()} day${d.toInt() == 1 ? '' : 's'} old';
  if (d < 730) return 'About ${(d / 30).round()} months old';
  return 'About ${(d / 365).floor()} years old';
}

bool _https(String u) => u.toLowerCase().startsWith('https://');

// ------------------------------------------------------------------ Safe look at a link (the scam-watch report)
class SafeLookScreen extends StatefulWidget {
  final Api api; final String initial; final Duration pollEvery; final LinkOpener? opener;
  /// How many times a pending report is asked again (about two minutes at the default pace).
  final int maxPolls;
  const SafeLookScreen({super.key, required this.api, this.initial = '', this.pollEvery = const Duration(seconds: 3), this.opener, this.maxPolls = 40});
  @override
  State<SafeLookScreen> createState() => _SafeLookScreenState();
}

class _SafeLookScreenState extends State<SafeLookScreen> {
  late final ctl = TextEditingController(text: widget.initial);
  Map<String, dynamic>? r; bool busy = false, disposed = false; String? error, waiting;
  LinkOpener get _open => widget.opener ?? openOutside;

  @override
  void initState() {
    super.initState();
    if (widget.initial.trim().isNotEmpty) WidgetsBinding.instance.addPostFrameCallback((_) { if (mounted) _look(); });
  }
  @override
  void dispose() { disposed = true; ctl.dispose(); super.dispose(); }

  String get _host {
    final t = ctl.text.trim();
    final u = Uri.tryParse(t.contains('://') ? t : 'https://$t');
    return u?.host ?? '';
  }

  /// Start the report (202 pending, or 200 already finished), then ask again until it is done.
  Future<void> _look() async {
    final u = ctl.text.trim();
    if (u.isEmpty || busy) return;
    if (!widget.api.linked) { setState(() => error = 'Link this phone to Security Center first.'); return; }
    setState(() { busy = true; error = null; r = null; waiting = null; });
    try {
      var v = await widget.api.scamwatchReport(u);
      final id = str(v['id']);
      if (mounted && str(v['status']) == 'pending') setState(() => waiting = str(v['message']).isEmpty ? 'urlscan.io is opening the page on its own computers, not yours.' : str(v['message']));
      for (var i = 0; id.isNotEmpty && str(v['status']) == 'pending' && i < widget.maxPolls && !disposed; i++) {
        await Future<void>.delayed(widget.pollEvery);
        if (disposed) return;
        try { v = await widget.api.scamwatchReportGet(id); } catch (_) { /* still looking */ }
      }
      if (!mounted) return;
      if (str(v['status']) == 'pending') {
        setState(() => error = 'The safe look is taking longer than usual. Try again in a minute: nothing was opened on this phone.');
      } else {
        setState(() => r = v);
      }
    } catch (e) { if (mounted) setState(() => error = e.toString()); }
    if (mounted) setState(() { busy = false; waiting = null; });
  }

  Future<void> _report(Map<String, dynamic> l) async {
    final url = str(l['url']);
    final paste = str(l['paste']);
    if (paste.isNotEmpty && await ClipboardGuard.copy(paste) && mounted) say(context, 'The link is copied. Paste it into their form, then press send yourself.');
    final u = Uri.tryParse(url);
    if (u != null && (u.scheme == 'https' || u.scheme == 'mailto')) await _open(u);
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final v = r;
    return Scaffold(appBar: AppBar(title: const Text('Safe look at a link')), body: SafeArea(child: PageBody(maxWidth: 760, children: [
      Text('See what a page really is before you open it. A scanning service opens it on its own computers, privately, and Guardian '
          'reads what it found: what the page asks for, where it sends it, and who it pretends to be. Nothing is typed into the page.',
          style: t.bodyLarge),
      const SizedBox(height: Gap.m),
      TextField(controller: ctl, keyboardType: TextInputType.url, autocorrect: false, textInputAction: TextInputAction.go, onSubmitted: (_) => _look(),
          decoration: const InputDecoration(labelText: 'The link', prefixIcon: Icon(Icons.link))),
      const SizedBox(height: Gap.s),
      Row(children: [
        OutlinedButton.icon(onPressed: () async { final c = await clipboardText(); if (c.isNotEmpty) setState(() => ctl.text = c.trim()); },
            icon: const Icon(Icons.content_paste), label: const Text('Paste')),
        const SizedBox(width: Gap.s),
        Expanded(child: FilledButton(key: const ValueKey('safelook-go'), onPressed: busy ? null : _look, child: Text(busy ? 'Looking (up to a minute)...' : 'Take a safe look'))),
      ]),
      if (waiting != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Row(children: [
        const SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2.4)), const SizedBox(width: Gap.m),
        Expanded(child: Text(waiting!, style: t.bodyMedium)),
      ])),
      if (error != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text(error!, style: TextStyle(color: cs.error))),
      if (v != null) ...ScamReportView.build(context, v, onReport: _report, onOpen: _open),
      const G2Section('Look it up in the archives'),
      G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('A shop that first appeared online a few days ago is a warning sign. The archives show how long a site has been around.', style: t.bodyMedium),
        G2Row(dense: true, leading: const Icon(Icons.history), title: 'Wayback Machine', trailing: const Icon(Icons.open_in_new),
            onTap: _host.isEmpty ? null : () => _open(Uri.parse('https://web.archive.org/web/*/${Uri.encodeComponent(_host)}'))),
        G2Row(dense: true, leading: const Icon(Icons.inventory_2_outlined), title: 'archive.today', trailing: const Icon(Icons.open_in_new),
            onTap: _host.isEmpty ? null : () => _open(Uri.parse('https://archive.ph/${Uri.encodeComponent(_host)}'))),
      ])),
    ])));
  }
}

/// The finished report as cards (also used by tests on its own).
class ScamReportView {
  static List<Widget> build(BuildContext context, Map<String, dynamic> v,
      {required Future<void> Function(Map<String, dynamic> link) onReport, required LinkOpener onOpen}) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final lvl = scamLevel(v);
    final asks = maps(v['asks']);
    final sends = maps(v['sends_to']);
    final bvd = mapOf(v['brand_vs_domain']);
    final links = maps(v['report_links']).where((l) => str(l['url']).isNotEmpty).toList();
    final shot = str(v['screenshot_url']);
    final failed = str(v['status']) == 'failed';
    final verdict = str(v['verdict']);
    final title = verdict.isNotEmpty ? verdict : lvl == Level.block ? 'This page looks like a scam: do not open it'
        : lvl == Level.confirm ? 'Be careful with this page' : 'Nothing worrying was found on this page';
    final age = ageWords(v['age_days']);
    final ageSource = switch (str(v['age_source'])) { 'registration' => 'from when the address was registered', 'archive' => 'from the first copy in the web archive', _ => '' };
    final out = <Widget>[
      const SizedBox(height: Gap.l),
      VerdictCard(key: const ValueKey('scam-verdict'), level: lvl, title: title, reasons: strs(v['reasons']), advice: str(v['advice']),
          extra: [Padding(padding: const EdgeInsets.only(top: Gap.s), child: Wrap(spacing: Gap.s, runSpacing: Gap.xs, children: [
            Pill2(switch (lvl) { Level.block => 'Scam likely', Level.confirm => 'Be careful', _ => 'Looks OK' }, color: lvl.ink(context)),
            if (v['official'] == true) Pill2('The real website', color: Level.auto.ink(context)),
            if (failed) Pill2('The look did not finish', color: Level.confirm.ink(context)),
          ]))]),
      if (str(v['note']).isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text(str(v['note']), style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
    ];
    if (asks.isNotEmpty) {
      out.addAll([const G2Section('What the page asks for'), G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
        for (final a in asks) G2Row(dense: true,
            leading: Icon(a['strong'] == true ? Icons.report_gmailerrorred : Icons.edit_note, color: a['strong'] == true ? Level.block.ink(context) : cs.onSurfaceVariant),
            title: str(a['label']).isNotEmpty ? str(a['label']) : askWords(str(a['kind'])),
            subtitle: a['strong'] == true ? 'A real company would not ask for this on a page like this' : null),
      ]))]);
    }
    if (sends.isNotEmpty) {
      out.addAll([const G2Section('Where it sends what you type'), G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
        for (final s in sends) G2Row(dense: true,
            leading: Icon(str(s['kind']) == 'same_site' ? Icons.home_outlined : Icons.call_split, color: str(s['kind']) == 'same_site' ? cs.onSurfaceVariant : Level.block.ink(context)),
            title: '${kSendWords[str(s['kind'])] ?? 'Somewhere else'}${str(s['host']).isEmpty ? '' : ': ${str(s['host'])}'}',
            subtitle: strs(s['carries']).isEmpty ? null : 'Sends: ${strs(s['carries']).map((k) => askWords(k).toLowerCase()).join(', ')}'),
      ]))]);
    }
    if (bvd.isNotEmpty) {
      final brand = str(bvd['brand']), page = str(bvd['page_domain']);
      final real = strs(bvd['official_sites']);
      out.addAll([const G2Section('Who it says it is'), G2Card(child: Row(children: [
        IconTile(bvd['matches'] == true ? Icons.verified_outlined : Icons.theater_comedy_outlined, color: bvd['matches'] == true ? Level.auto.ink(context) : Level.block.ink(context)),
        const SizedBox(width: Gap.m),
        Expanded(child: Text(bvd['matches'] == true ? 'It shows $brand, and the address really is $brand\'s ($page).'
            : 'It shows ${brand.isEmpty ? 'a well-known name' : brand}, but its address is $page.${real.isEmpty ? '' : ' The real site is ${real.join(' or ')}.'}',
            style: t.bodyLarge)),
      ]))]);
    }
    out.add(FactRows([
      ('Address', str(v['host'])),
      ('How old', [age, if (age.isNotEmpty && ageSource.isNotEmpty) '($ageSource)'].join(' ')),
      ('First seen', str(v['first_seen'])),
    ]));
    if (_https(shot)) {
      out.add(Padding(padding: const EdgeInsets.only(top: Gap.m), child: OutlinedButton.icon(key: const ValueKey('scam-shot'),
          onPressed: () => onOpen(Uri.parse(shot)), icon: const Icon(Icons.image_outlined), label: const Text('See a picture of the page'))));
    }
    if (links.isNotEmpty) {
      out.addAll([
        const G2Section('Report it'),
        G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          for (final l in links) G2Row(dense: true, leading: Icon(str(l['url']).startsWith('mailto:') ? Icons.mail_outline : Icons.flag_outlined, color: cs.primary),
              title: str(l['label']).isEmpty ? 'Report it' : str(l['label']), subtitle: str(l['paste']).isNotEmpty ? 'Copies the link for you to paste' : null,
              trailing: const Icon(Icons.open_in_new), onTap: () => onReport(l)),
          Padding(padding: const EdgeInsets.only(top: Gap.xs, bottom: Gap.xs), child: Text(
              str(links.first['note']).isNotEmpty ? str(links.first['note']) : 'Guardian does not send these for you: you open each one, check it and press send yourself.',
              style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
        ])),
      ]);
    }
    return out;
  }
}

// ------------------------------------------------------------------ Lookalikes blocked
const kLookalikeStatus = {'blocked': 'Blocked at home', 'unblocked': 'Unblocked by the owner', 'watching': 'Being watched'};

class LookalikesScreen extends StatefulWidget {
  final Api api;
  /// Tests hand in a reply instead of asking the node.
  final Map<String, dynamic>? reply;
  const LookalikesScreen({super.key, required this.api, this.reply});
  @override
  State<LookalikesScreen> createState() => _LookalikesScreenState();
}

class _LookalikesScreenState extends State<LookalikesScreen> {
  Map<String, dynamic>? r; String? error;
  @override
  void initState() { super.initState(); r = widget.reply; if (r == null) _load(); }

  Future<void> _load() async {
    try { final v = await widget.api.scamwatchLookalikes(); if (mounted) setState(() { r = v; error = null; }); }
    catch (e) { if (mounted) setState(() { error = e.toString(); r ??= {}; }); }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final v = r;
    final rows = v == null ? null : listIn(v, ['lookalikes', 'items']);
    final w = mapOf(v?['watching']);
    final sites = numOf(w['sites']) ?? (w['sites'] is List ? (w['sites'] as List).length : null);
    final last = whenOf(v?['last_run']);
    return Scaffold(appBar: AppBar(title: const Text('Lookalikes blocked')), body: SafeArea(child: PageBody(onRefresh: _load, maxWidth: 760, children: [
      Text('Scammers set up fake copies of real websites, with names that look almost the same. Guardian watches for new ones made to '
          'look like your family\'s sites and blocks them on your home network before anyone gets there.', style: t.bodyLarge),
      const SizedBox(height: Gap.l),
      if (rows == null) Skeleton.card()
      else if (rows.isEmpty) G2Card(child: EmptyState(icon: Icons.shield_outlined, title: error != null ? 'Not available right now' : 'No lookalikes found yet',
          body: error ?? 'Guardian looks once a day. If it finds a fake copy of one of your sites, it is listed here.'))
      else G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
        for (final l in rows) G2Row(key: ValueKey('lookalike-${str(l['domain'])}'),
            leading: StatusDot(str(l['status']) == 'blocked' ? Level.block.accent : str(l['status']) == 'unblocked' ? cs.outline : Level.confirm.accent, size: 12),
            title: str(l['domain']),
            subtitle: [
              if (str(l['looks_like']).isNotEmpty) 'Looks like ${str(l['looks_like'])}',
              kLookalikeStatus[str(l['status'])] ?? str(l['status']),
              if (whenOf(l['found']) != null) 'found ${agoOf(whenOf(l['found']))}',
              if (str(l['reason']).isNotEmpty) str(l['reason']),
            ].join(' · ')),
      ])),
      const SizedBox(height: Gap.m),
      Text([
        if (sites != null) 'Watching ${sites.toInt()} of your family\'s sites.',
        if (last != null) 'Last looked ${agoOf(last)}.',
        'Only the owner can unblock one, in Security Center.',
      ].join(' '), style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
    ])));
  }
}
