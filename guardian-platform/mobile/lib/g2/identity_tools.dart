// Part 8 (CONTRACT-PART8.md, Module D) - the Identity Shield tools on the phone. They check what someone SENT the member
// (a number, an email's headers, a photo, a link, a string) and keep the member's own identity locked down (aliases, the
// vault, credit freezes, canary tripwires). Nothing here looks anyone up: Guardian checks what you were sent, it does not
// investigate people. Changes to aliases, the vault and freezes ask for the fingerprint first (presence.dart).
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import '../api.dart';
import 'exposure.dart' show openOutside;
import 'exposure_tools.dart' show PhotoMetaScreen;
import 'levels.dart';
import 'models.dart';
import 'presence.dart';
import 'ui.dart';

export 'scamwatch.dart' show SafeLookScreen, LookalikesScreen, ScamReportView;

// ------------------------------------------------------------------ shared bits
/// A verdict card: the level's colour, a title, the reasons and the advice.
class VerdictCard extends StatelessWidget {
  final Level level; final String title; final List<String> reasons; final String advice; final List<Widget> extra;
  const VerdictCard({super.key, required this.level, required this.title, this.reasons = const [], this.advice = '', this.extra = const []});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    return G2Card(color: level.wash(context), border: level.accent, child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [Icon(level == Level.auto ? Icons.verified_outlined : level == Level.block ? Icons.gpp_bad_outlined : Icons.warning_amber_rounded, color: level.ink(context), size: 30),
        const SizedBox(width: Gap.m), Expanded(child: Text(title, style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800, color: level.ink(context))))]),
      for (final r in reasons) Padding(padding: const EdgeInsets.only(top: Gap.xs), child: Text('- $r', style: t.bodyMedium)),
      if (advice.isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text(advice, style: t.bodyLarge?.copyWith(fontWeight: FontWeight.w600))),
      ...extra,
    ]));
  }
}

/// "Label: value" rows (blank values are left out).
class FactRows extends StatelessWidget {
  final List<(String, String)> rows;
  const FactRows(this.rows, {super.key});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final shown = rows.where((r) => r.$2.isNotEmpty).toList();
    if (shown.isEmpty) return const SizedBox.shrink();
    return Padding(padding: const EdgeInsets.only(top: Gap.m), child: G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
      for (final r in shown) Padding(padding: const EdgeInsets.symmetric(vertical: 6), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
        SizedBox(width: 120, child: Text(r.$1, style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant))),
        Expanded(child: Text(r.$2, style: t.bodyMedium?.copyWith(fontWeight: FontWeight.w700))),
      ])),
    ])));
  }
}

/// The level a shield reply asks for: hard words first, then a 0-100 score, then "anything to say".
Level shieldLevel(Map<String, dynamic> r) {
  final v = str(r['verdict'] ?? r['level'] ?? r['risk']).toLowerCase();
  if (const {'scam_likely', 'scam', 'danger', 'bad', 'high', 'block', 'fail', 'spoofed', 'phishing', 'malicious'}.contains(v)) return Level.block;
  if (const {'suspicious', 'caution', 'warn', 'warning', 'medium', 'unknown', 'look'}.contains(v)) return Level.confirm;
  if (const {'looks_ok', 'ok', 'safe', 'clean', 'good', 'low', 'pass', 'fine'}.contains(v)) return Level.auto;
  final s = numOf(r['score']);
  if (s != null) return s >= 70 ? Level.block : s >= 35 ? Level.confirm : Level.auto;
  return strs(r['reasons']).isEmpty ? Level.auto : Level.confirm;
}

String verdictTitle(Level l, {required String ok, required String look, required String bad}) => l == Level.block ? bad : l == Level.auto ? ok : look;

Future<String> clipboardText() async { try { return (await Clipboard.getData('text/plain'))?.text ?? ''; } catch (_) { return ''; } }

// ------------------------------------------------------------------ Who's this number?
const kLineTypes = {
  'mobile': 'A mobile phone', 'landline': 'A landline', 'fixed_line': 'A landline', 'voip': 'An internet number (VoIP)', 'toll_free': 'A toll-free number',
  'premium': 'A premium-rate number (costly to call back)', 'fixed_line_or_mobile': 'A landline or mobile', 'pager': 'A pager', 'unknown': 'Not known',
};

class NumberScreen extends StatefulWidget {
  final Api api; final String initial;
  const NumberScreen({super.key, required this.api, this.initial = ''});
  @override
  State<NumberScreen> createState() => _NumberScreenState();
}

class _NumberScreenState extends State<NumberScreen> {
  late final ctl = TextEditingController(text: widget.initial);
  final org = TextEditingController();
  Map<String, dynamic>? r; List<Map<String, dynamic>> official = []; bool busy = false, looking = false; String? error;
  /// Who the caller said they were: a VoIP line claiming to be a bank or an agency is a strong scam sign.
  String claim = '';
  static const claims = [('', 'Nobody, or not sure'), ('bank', 'My bank or card'), ('agency', 'A government agency'), ('company', 'A company or shop'),
    ('tech_support', 'Tech support'), ('family', 'A family member')];

  @override
  void initState() { super.initState(); if (widget.initial.trim().isNotEmpty) WidgetsBinding.instance.addPostFrameCallback((_) => _check()); }
  @override
  void dispose() { ctl.dispose(); org.dispose(); super.dispose(); }

  Future<void> _check() async {
    final n = ctl.text.trim();
    if (n.isEmpty || busy) return;
    setState(() { busy = true; error = null; });
    try { final v = await widget.api.shieldNumber(n, claim: claim); if (mounted) setState(() => r = v); } catch (e) { if (mounted) setState(() => error = e.toString()); }
    if (mounted) setState(() => busy = false);
  }

  Future<void> _official() async {
    final q = org.text.trim();
    if (q.isEmpty) return;
    setState(() => looking = true);
    try { final v = await widget.api.officialContacts(q); if (mounted) setState(() => official = listIn(v, ['matches', 'contacts', 'results', 'items'])); }
    catch (e) { if (mounted) say(context, e.toString()); }
    if (mounted) setState(() => looking = false);
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final v = r;
    final rep = v == null ? <String, dynamic>{} : mapOf(v['reputation']);
    final reports = numOf(rep['reports'] ?? rep['count']);
    final lvl = v == null ? Level.auto : (str(rep['category']) == 'scam' ? Level.block : shieldLevel(v));
    return Scaffold(appBar: AppBar(title: const Text("Who's this number?")), body: SafeArea(child: PageBody(children: [
      Text('Type a number that called or texted you. Guardian works out what kind of line it is and where it is from, on the home PC. '
          'It does not look up who owns it.', style: t.bodyLarge),
      const SizedBox(height: Gap.m),
      Row(children: [
        Expanded(child: TextField(controller: ctl, keyboardType: TextInputType.phone, textInputAction: TextInputAction.search, onSubmitted: (_) => _check(),
            decoration: const InputDecoration(labelText: 'The number', hintText: 'e.g. (256) 555-0100', prefixIcon: Icon(Icons.dialpad)))),
        const SizedBox(width: Gap.s),
        FilledButton(onPressed: busy ? null : _check, style: FilledButton.styleFrom(minimumSize: const Size(0, 52)), child: Text(busy ? 'Checking' : 'Check')),
      ]),
      const SizedBox(height: Gap.m),
      DropdownButtonFormField<String>(isExpanded: true, initialValue: claim, decoration: const InputDecoration(labelText: 'Who did they say they were?'),
          items: [for (final c in claims) DropdownMenuItem(value: c.$1, child: Text(c.$2))], onChanged: (v) => setState(() => claim = v ?? '')),
      if (error != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text(error!, style: TextStyle(color: cs.error))),
      if (v != null) ...[
        const SizedBox(height: Gap.l),
        VerdictCard(level: v['valid'] == false ? Level.confirm : lvl,
            title: v['valid'] == false ? 'That is not a real phone number' : verdictTitle(lvl, ok: 'Nothing worrying about this number', look: 'Be careful with this number', bad: 'This number looks like a scam'),
            reasons: strs(v['reasons']), advice: str(v['advice'])),
        FactRows([
          ('Number', str(v['e164'] ?? v['international'])), ('Kind of line', kLineTypes[str(v['line_type'])] ?? str(v['line_type'])),
          ('From', str(v['place'] ?? v['region_name'] ?? v['region'] ?? v['country'])), ('Carrier', str(v['carrier'])),
          ('Their time', strs(v['timezone'] is List ? v['timezone'] : [v['timezone']]).join(', ')),
          ('Caller name', str(v['caller_name'])),
          ('Reports', reports == null ? '' : reports == 0 ? 'No reports' : '${reports.toInt()} report${reports == 1 ? '' : 's'}${str(rep['category']).isEmpty || str(rep['category']) == 'unknown' ? '' : ' as ${str(rep['category'])}'}'),
        ]),
        const SizedBox(height: Gap.s),
        Text('Caller ID can be faked: a familiar-looking number proves nothing.', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
      ],
      const G2Section('They said they are from...'),
      G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('A bank, Medicare, the IRS, a big shop? Hang up and call them yourself on their official number.', style: t.bodyMedium),
        const SizedBox(height: Gap.s),
        Row(children: [
          Expanded(child: TextField(controller: org, textInputAction: TextInputAction.search, onSubmitted: (_) => _official(),
              decoration: const InputDecoration(labelText: 'Who they said they are', hintText: 'e.g. Social Security'))),
          const SizedBox(width: Gap.s),
          FilledButton.tonal(onPressed: looking ? null : _official, style: FilledButton.styleFrom(minimumSize: const Size(0, 52)), child: const Text('Find')),
        ]),
        for (final o in official) Padding(padding: const EdgeInsets.only(top: Gap.m), child: OfficialContactTile(o: o)),
        if (!looking && official.isEmpty && org.text.trim().isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.s),
            child: Text('Use the number printed on your card, your statement or the organisation\'s own website, never one from the call or the message.', style: t.bodySmall)),
      ])),
    ])));
  }
}

/// "Hang up and call X at <official number>": the number from the organisation's own site, with a call button.
class OfficialContactTile extends StatelessWidget {
  final Map<String, dynamic> o;
  const OfficialContactTile({super.key, required this.o});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final name = str(o['name'] ?? o['org'] ?? o['label']);
    // the directory lists {phones: [{number, label, source}]}; a flat "phone" is read too
    final phones = <(String, String)>[
      for (final p in (o['phones'] is List ? o['phones'] as List : const []))
        if (p is Map && str(p['number']).isNotEmpty) (str(p['number']), str(p['label'])) else if (p is String && p.isNotEmpty) (p, ''),
      if (str(o['phone'] ?? o['official_phone']).isNotEmpty) (str(o['phone'] ?? o['official_phone']), ''),
    ];
    final fraud = str(o['fraud_url'] ?? o['report_url'] ?? o['fraud_report']);
    final never = strs(o['never']);
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(name, style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
      if (phones.isNotEmpty) Text('Hang up, then call $name at ${phones.first.$1}.', style: t.bodyMedium),
      if (str(o['note']).isNotEmpty) Text(str(o['note']), style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
      for (final n in never.take(3)) Text('- $n', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
      Wrap(spacing: Gap.s, children: [
        for (final p in phones.take(3)) TextButton.icon(onPressed: () => openOutside(Uri(scheme: 'tel', path: p.$1.replaceAll(RegExp(r'[^0-9+]'), ''))),
            icon: const Icon(Icons.call), label: Text(p.$2.isEmpty ? 'Call ${p.$1}' : '${p.$2}: ${p.$1}')),
        if (fraud.startsWith('https://')) TextButton.icon(onPressed: () => openOutside(Uri.parse(fraud)), icon: const Icon(Icons.open_in_new), label: const Text('Report fraud to them')),
      ]),
    ]);
  }
}

// ------------------------------------------------------------------ Check an email's headers
class HeadersScreen extends StatefulWidget {
  final Api api; final String initial;
  const HeadersScreen({super.key, required this.api, this.initial = ''});
  @override
  State<HeadersScreen> createState() => _HeadersScreenState();
}

/// Does pasted text look like raw email headers ("Show original")?
bool looksLikeHeaders(String s) {
  final head = s.length > 6000 ? s.substring(0, 6000) : s;
  var hits = 0;
  for (final h in const ['received:', 'from:', 'to:', 'subject:', 'date:', 'message-id:', 'return-path:', 'authentication-results:', 'dkim-signature:']) {
    if (RegExp('^$h', multiLine: true, caseSensitive: false).hasMatch(head)) hits++;
  }
  return hits >= 3;
}

class _HeadersScreenState extends State<HeadersScreen> {
  late final ctl = TextEditingController(text: widget.initial);
  Map<String, dynamic>? r; bool busy = false; String? error;
  static const _max = 256 * 1024;

  @override
  void initState() { super.initState(); if (widget.initial.trim().isNotEmpty) WidgetsBinding.instance.addPostFrameCallback((_) => _check()); }
  @override
  void dispose() { ctl.dispose(); super.dispose(); }

  Future<void> _check() async {
    var raw = ctl.text;
    if (raw.trim().isEmpty || busy) return;
    if (raw.length > _max) raw = raw.substring(0, _max);
    setState(() { busy = true; error = null; });
    try { final v = await widget.api.shieldHeaders(raw); if (mounted) setState(() => r = v); } catch (e) { if (mounted) setState(() => error = e.toString()); }
    if (mounted) setState(() => busy = false);
  }

  Widget _auth(BuildContext context, String name, dynamic v) {
    final s = str(v is Map ? (v['result'] ?? v['status']) : v).toLowerCase();
    final l = s == 'pass' ? Level.auto : s.isEmpty || s == 'none' || s == 'neutral' ? null : Level.block;
    final ink = l?.ink(context) ?? Theme.of(context).colorScheme.onSurfaceVariant;
    return Chip(avatar: Icon(l == Level.auto ? Icons.check_circle : l == Level.block ? Icons.cancel : Icons.remove_circle_outline, size: 18, color: ink),
        label: Text('$name: ${s.isEmpty ? 'missing' : s}', style: TextStyle(color: ink, fontWeight: FontWeight.w700)));
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final v = r;
    final lvl = v == null ? Level.auto : shieldLevel(v);
    final auth = v == null ? <String, dynamic>{} : mapOf(v['auth']);
    final hops = v == null ? const <Map<String, dynamic>>[] : maps(v['hops']);
    return Scaffold(appBar: AppBar(title: const Text("Check an email's headers")), body: SafeArea(child: PageBody(children: [
      Text('Every email carries hidden lines that show where it really came from. Paste them here, or share the email (.eml) to Guardian. '
          'They are read once on the home PC and not kept.', style: t.bodyLarge),
      const SizedBox(height: Gap.s),
      ExpansionTile(tilePadding: EdgeInsets.zero, title: const Text('How do I get the headers?', style: TextStyle(fontWeight: FontWeight.w700)), children: [
        for (final s in const [
          'Gmail: open the email, tap the three dots, then "Show original", then "Copy to clipboard" (on a computer), or "Download original" and share the file.',
          'Outlook: open the email, then the three dots, "View", "View message source".',
          'Apple Mail: Message, then "Show All Headers" or "Raw Source".',
          'Yahoo Mail: the three dots, then "View raw message".',
        ]) Align(alignment: Alignment.centerLeft, child: Padding(padding: const EdgeInsets.only(bottom: Gap.s), child: Text('- $s', style: t.bodyMedium))),
      ]),
      TextField(controller: ctl, minLines: 6, maxLines: 14, style: const TextStyle(fontFamily: 'monospace', fontSize: 13),
          decoration: const InputDecoration(labelText: 'The email headers', alignLabelWithHint: true, hintText: 'Received: from ...\nFrom: ...\nAuthentication-Results: ...')),
      const SizedBox(height: Gap.s),
      Row(children: [
        OutlinedButton.icon(onPressed: () async { final c = await clipboardText(); if (c.isNotEmpty) setState(() => ctl.text = c); }, icon: const Icon(Icons.content_paste), label: const Text('Paste')),
        const SizedBox(width: Gap.s),
        Expanded(child: FilledButton(onPressed: busy ? null : _check, child: Text(busy ? 'Checking...' : 'Check the headers'))),
      ]),
      if (error != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text(error!, style: TextStyle(color: cs.error))),
      if (v != null) ...[
        const SizedBox(height: Gap.l),
        VerdictCard(level: lvl, title: verdictTitle(lvl, ok: 'It really came from where it says', look: 'Some things do not add up', bad: 'This email is pretending to be someone else'),
            reasons: {...strs(v['mismatches']), ...strs(v['reasons'])}.toList(), advice: str(v['advice']),
            extra: [
              if (v['display_name_spoof'] == true) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text('The name it shows is not the address it came from.', style: t.bodyMedium?.copyWith(fontWeight: FontWeight.w700))),
            ]),
        if (auth.isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Wrap(spacing: Gap.s, runSpacing: Gap.s, children: [
          for (final k in const ['spf', 'dkim', 'dmarc', 'arc']) if (auth.containsKey(k)) _auth(context, k.toUpperCase(), auth[k]),
        ])),
        FactRows([
          ('From', str(v['from'])), ('Replies go to', str(v['reply_to'])), ('Bounces go to', str(v['return_path'])),
          ('Sent from', [str(v['origin_ip']), str(v['origin_country'])].where((s) => s.isNotEmpty).join(', ')),
          ('Hops', hops.isEmpty ? '' : '${hops.length} mail server${hops.length == 1 ? '' : 's'}'),
        ]),
      ],
    ])));
  }
}

// ------------------------------------------------------------------ Email aliases
class AliasesScreen extends StatefulWidget {
  final Api api;
  const AliasesScreen({super.key, required this.api});
  @override
  State<AliasesScreen> createState() => _AliasesScreenState();
}

class _AliasesScreenState extends State<AliasesScreen> {
  Map<String, dynamic>? r; String? error; bool busy = false;
  final site = TextEditingController();
  @override
  void initState() { super.initState(); _load(); }
  @override
  void dispose() { site.dispose(); super.dispose(); }

  Future<void> _load() async {
    try { final v = await widget.api.aliases(); if (mounted) setState(() { r = v; error = null; }); } catch (e) { if (mounted) setState(() { error = e.toString(); r ??= {}; }); }
  }

  bool get configured {
    final v = r; if (v == null) return true;
    if (v['configured'] is bool) return v['configured'] as bool;
    final p = v['providers'];
    if (p is Map) return p.values.any((x) => x == true || (x is Map && (x['configured'] == true || x['on'] == true)));
    if (p is List) return p.isNotEmpty;
    return true;
  }

  Future<void> _create() async {
    final s = site.text.trim();
    if (s.isEmpty || busy) return;
    final tok = await Presence.instance.token(context, widget.api, 'alias_create', why: 'Make an email alias for $s');
    if (tok == null) return;
    setState(() => busy = true);
    try {
      final v = await widget.api.aliasCreate(s, tok);
      final a = mapOf(v['alias']).isNotEmpty ? mapOf(v['alias']) : v;
      final addr = str(a['alias'] ?? a['email'] ?? a['address']);
      site.clear();
      if (mounted && addr.isNotEmpty) {
        await Clipboard.setData(ClipboardData(text: addr));
        if (mounted) say(context, 'Made and copied. Use it to sign up at $s.');
      }
      await _load();
    } catch (e) { if (mounted) say(context, e.toString()); }
    if (mounted) setState(() => busy = false);
  }

  Future<void> _toggle(Map<String, dynamic> a, bool on) async {
    try { await widget.api.aliasSet(a['id'] as Object, on); await _load(); } catch (e) { if (mounted) say(context, e.toString()); }
  }

  Future<void> _delete(Map<String, dynamic> a) async {
    final ok = await showDialog<bool>(context: context, builder: (d) => AlertDialog(title: const Text('Delete this alias?'),
        content: const Text('Mail sent to it will bounce from now on, and this cannot be undone. Turning it off instead keeps the address for later.'),
        actions: [TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')), FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Delete'))]));
    if (ok != true || !mounted) return;
    final tok = await Presence.instance.token(context, widget.api, 'alias_delete');
    if (tok == null) return;
    try { await widget.api.aliasDelete(a['id'] as Object, tok); await _load(); } catch (e) { if (mounted) say(context, e.toString()); }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final list = r == null ? null : listIn(r, ['aliases', 'items']);
    return Scaffold(appBar: AppBar(title: const Text('Email aliases')), body: SafeArea(child: PageBody(onRefresh: _load, children: [
      Text('Give each website its own email address that forwards to you. If one site leaks it or starts sending spam, turn that one address off and nothing else changes.',
          style: t.bodyLarge),
      const SizedBox(height: Gap.l),
      if (!configured) const G2Card(child: EmptyState(icon: Icons.alternate_email, title: 'Not set up at home yet',
          body: 'Whoever runs Guardian at home adds a SimpleLogin or addy.io key in Quick setup on the home PC. Then you can make aliases here.'))
      else ...[
        G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('Make an alias for a site', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
          const SizedBox(height: Gap.s),
          Row(children: [
            Expanded(child: TextField(controller: site, textInputAction: TextInputAction.done, onSubmitted: (_) => _create(),
                decoration: const InputDecoration(labelText: 'Which site?', hintText: 'e.g. a shop or newsletter'))),
            const SizedBox(width: Gap.s),
            FilledButton.icon(onPressed: busy ? null : _create, icon: const Icon(Icons.fingerprint), label: const Text('Make'), style: FilledButton.styleFrom(minimumSize: const Size(0, 52))),
          ]),
          const SizedBox(height: Gap.xs),
          Text('Asks for your fingerprint first.', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
        ])),
        const G2Section('Your aliases'),
        if (list == null) Skeleton.card()
        else if (list.isEmpty) G2Card(child: EmptyState(icon: Icons.alternate_email, title: 'No aliases yet', body: error ?? 'Make one for the next site you sign up to.'))
        else G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.m, vertical: Gap.xs), child: Column(children: [
          for (final a in list) G2Row(dense: true,
            leading: IconTile(Icons.alternate_email, color: a['enabled'] == false ? cs.outline : cs.primary, size: 40),
            title: str(a['alias'] ?? a['email'] ?? a['address']),
            subtitle: [if (str(a['site'] ?? a['note']).isNotEmpty) 'For ${str(a['site'] ?? a['note'])}', if (a['enabled'] == false) 'Turned off', if (a['suggest_off'] == true || a['exposed'] == true || a['flagged'] == true) 'Leaked or spammed: turn it off', if (a['enabled'] == false && str(a['off_reason']).isNotEmpty) str(a['off_reason'])].join(' · '),
            trailing: Row(mainAxisSize: MainAxisSize.min, children: [
              Switch(value: a['enabled'] != false, onChanged: (on) => _toggle(a, on)),
              IconButton(tooltip: 'Delete', icon: const Icon(Icons.delete_outline), onPressed: () => _delete(a)),
            ])),
        ])),
      ],
    ])));
  }
}

// ------------------------------------------------------------------ Identity vault
/// identity.py VAULT_KINDS, with what the node keeps of each.
const kVaultKinds = {
  'ssn': ('Social Security number', Icons.badge_outlined, 'Kept as the last 4 digits and a scrambled fingerprint of the full number, only to spot it in a leak. Type all 9 digits, or just the last 4.'),
  'drivers_license': ("Driver's licence", Icons.directions_car_outlined, 'Kept as the state, the last 4 and the expiry date.'),
  'passport': ('Passport', Icons.flight_takeoff, 'Kept as the country and the expiry date. The number is not needed.'),
  'medicare': ('Medicare card', Icons.local_hospital_outlined, 'Kept as the last 4.'),
  'bank': ('Bank account', Icons.account_balance_outlined, 'Kept as the bank and the last 4.'),
  'card': ('Credit or debit card', Icons.credit_card, 'Kept as the card company and the last 4.'),
  'phone': ('Phone number', Icons.phone_outlined, 'Kept masked, to remind you about the carrier port-out PIN.'),
  'email': ('Email address', Icons.mail_outline, 'Kept masked, to spot it in a leak.'),
};

class VaultScreen extends StatefulWidget {
  final Api api;
  /// Open the add form straight away for this kind (Ask Guardian's "add to my vault" card).
  final String? addKind;
  const VaultScreen({super.key, required this.api, this.addKind});
  @override
  State<VaultScreen> createState() => _VaultScreenState();
}

class _VaultScreenState extends State<VaultScreen> {
  Map<String, dynamic>? r; String? error;
  @override
  void initState() {
    super.initState(); _load();
    if (widget.addKind != null) WidgetsBinding.instance.addPostFrameCallback((_) { if (mounted) _add(kind: widget.addKind!); });
  }
  Future<void> _load() async {
    try { final v = await widget.api.vault(); if (mounted) setState(() { r = v; error = null; }); } catch (e) { if (mounted) setState(() { error = e.toString(); r ??= {}; }); }
  }

  String get _presenceAction => str(r?['presence_action']).isEmpty ? 'vault_edit' : str(r!['presence_action']);

  Future<void> _delete(Map<String, dynamic> it) async {
    final tok = await Presence.instance.token(context, widget.api, _presenceAction, why: 'Remove your ${kVaultKinds[str(it['kind'])]?.$1 ?? 'item'} from the vault');
    if (tok == null) return;
    try { await widget.api.vaultDelete(it['id'] as Object, tok); await _load(); } catch (e) { if (mounted) say(context, e.toString()); }
  }

  Future<void> _add({String kind = 'drivers_license'}) async {
    final saved = await showModalBottomSheet<bool>(context: context, isScrollControlled: true, showDragHandle: true,
        builder: (c) => Padding(padding: EdgeInsets.only(bottom: MediaQuery.viewInsetsOf(c).bottom),
            child: VaultAddSheet(api: widget.api, kind: kVaultKinds.containsKey(kind) ? kind : 'drivers_license', presenceAction: _presenceAction)));
    if (saved == true) _load();
  }

  Future<void> _tick(String item, bool done) async {
    try { await widget.api.identityChecklist(item, done); await _load(); } catch (e) { if (mounted) say(context, e.toString()); }
  }

  static String _expiry(dynamic e) {
    final d = whenOf(e);
    if (d == null) return str(e);
    final days = d.difference(DateTime.now()).inDays;
    if (days < 0) return 'Expired';
    if (days <= 90) return 'Expires in $days days';
    return 'Expires ${d.month}/${d.year}';
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final items = r == null ? null : listIn(r, ['items', 'vault']);
    final reminders = r == null ? const <Map<String, dynamic>>[] : listIn(r, ['reminders', 'nudges']);
    final check = mapOf(r?['checklist']);
    return Scaffold(appBar: AppBar(title: const Text('Identity vault')),
      floatingActionButton: FloatingActionButton.extended(onPressed: widget.api.linked ? () => _add() : null, icon: const Icon(Icons.add), label: const Text('Add')),
      body: SafeArea(child: PageBody(onRefresh: _load, children: [
        Text('The minimum about your identity documents, so Guardian can remind you when something expires and spot your details in a leak. '
            'Full numbers are never kept: only the last few digits.', style: t.bodyLarge),
        if (reminders.isNotEmpty) ...[
          const G2Section('Reminders'),
          G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.m, vertical: Gap.xs), child: Column(children: [
            for (final m in reminders) G2Row(dense: true,
                leading: Icon(m['urgent'] == true ? Icons.priority_high : Icons.notifications_active_outlined, color: (m['urgent'] == true ? Level.block : Level.confirm).ink(context)),
                title: str(m['text'] ?? m['title'] ?? m['label']),
                trailing: str(m['url']).startsWith('https://') ? IconButton(tooltip: 'Open', icon: const Icon(Icons.open_in_new), onPressed: () => openOutside(Uri.parse(str(m['url'])))) : null),
          ])),
        ],
        if (check.isNotEmpty) ...[
          const G2Section('Two locks to tick off'),
          G2Card(padding: const EdgeInsets.symmetric(vertical: Gap.xs), child: Column(children: [
            for (final e in check.entries) CheckboxListTile(value: mapOf(e.value)['done'] == true, onChanged: (v) => _tick(e.key, v == true),
                title: Text(str(mapOf(e.value)['text']).isEmpty ? e.key : str(mapOf(e.value)['text']))),
          ])),
        ],
        const G2Section('What is in the vault'),
        if (items == null) Skeleton.card()
        else if (items.isEmpty) G2Card(child: EmptyState(icon: Icons.badge_outlined, title: 'Nothing yet', body: error ?? 'Add your licence or passport to get an expiry reminder.'))
        else G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.m, vertical: Gap.xs), child: Column(children: [
          for (final it in items) G2Row(dense: true,
            leading: IconTile(kVaultKinds[str(it['kind'])]?.$2 ?? Icons.badge_outlined, color: cs.primary, size: 40),
            title: '${str(it['label']).isNotEmpty ? str(it['label']) : kVaultKinds[str(it['kind'])]?.$1 ?? str(it['kind'])} ${str(it['masked'] ?? it['masked_value'])}'.trim(),
            subtitle: [if (str(it['kind']) != 'drivers_license' && str(it['kind']) != 'passport') str(it['issuer']), if (str(it['expires']).isNotEmpty) _expiry(it['expires'])]
                .where((s) => s.isNotEmpty).join(' · '),
            trailing: IconButton(tooltip: 'Remove', icon: const Icon(Icons.delete_outline), onPressed: () => _delete(it))),
        ])),
        const SizedBox(height: 72),
      ])));
  }
}

/// The add form: one kind, the fields it needs, the fingerprint, then the node keeps only the masked value.
class VaultAddSheet extends StatefulWidget {
  final Api api; final String kind, presenceAction;
  const VaultAddSheet({super.key, required this.api, this.kind = 'drivers_license', this.presenceAction = 'vault_edit'});
  @override
  State<VaultAddSheet> createState() => _VaultAddSheetState();
}

class _VaultAddSheetState extends State<VaultAddSheet> {
  late String kind = widget.kind;
  final value = TextEditingController(), issuer = TextEditingController(), expires = TextEditingController();
  bool busy = false;
  @override
  void dispose() { value.dispose(); issuer.dispose(); expires.dispose(); super.dispose(); }

  String? get valueLabel => switch (kind) {
    'ssn' => 'Social Security number (or the last 4)', 'drivers_license' => 'Licence number (or the last 4)', 'passport' => null,
    'medicare' => 'Medicare number (or the last 4)', 'bank' => 'Last 4 of the account', 'card' => 'Last 4 of the card', 'phone' => 'Phone number',
    'email' => 'Email address', _ => 'Number' };
  /// The node's field name for the issuer of this kind, and its label.
  (String, String)? get issuerField => switch (kind) {
    'drivers_license' => ('state', 'State (2 letters, like AL)'), 'passport' => ('country', 'Country'), 'bank' => ('issuer', 'Bank'),
    'card' => ('issuer', 'Card company'), 'phone' => ('issuer', 'Carrier (optional)'), _ => null };
  bool get hasExpiry => kind == 'drivers_license' || kind == 'passport' || kind == 'card';

  Future<void> _save() async {
    if (busy) return;
    final v = value.text.trim();
    if (valueLabel != null && v.isEmpty) { say(context, 'Type the ${valueLabel!.toLowerCase()} first.'); return; }
    if (kind == 'passport' && expires.text.trim().isEmpty) { say(context, 'When does the passport expire?'); return; }
    final tok = await Presence.instance.token(context, widget.api, widget.presenceAction, why: 'Add your ${kVaultKinds[kind]?.$1 ?? kind} to the vault');
    if (tok == null) return;
    setState(() => busy = true);
    final f = issuerField;
    try {
      await widget.api.vaultSave({'kind': kind, if (v.isNotEmpty) 'value': v,
          if (f != null && issuer.text.trim().isNotEmpty) f.$1: f.$1 == 'state' ? issuer.text.trim().toUpperCase() : issuer.text.trim(),
          if (expires.text.trim().isNotEmpty) 'expires': expires.text.trim()}, tok);
      value.clear();
      if (mounted) Navigator.pop(context, true);
    } catch (e) { if (mounted) { setState(() => busy = false); say(context, e.toString()); } }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final f = issuerField;
    return SafeArea(child: SingleChildScrollView(padding: const EdgeInsets.fromLTRB(Gap.l, 0, Gap.l, Gap.l), child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Text('Add to the vault', style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800)),
      const SizedBox(height: Gap.m),
      DropdownButtonFormField<String>(isExpanded: true, initialValue: kind, decoration: const InputDecoration(labelText: 'What is it?'),
          items: [for (final e in kVaultKinds.entries) DropdownMenuItem(value: e.key, child: Text(e.value.$1))],
          onChanged: (k) => setState(() { kind = k ?? kind; value.clear(); issuer.clear(); })),
      if (valueLabel != null) ...[const SizedBox(height: Gap.m), TextField(controller: value, obscureText: kind == 'ssn', autocorrect: false, enableSuggestions: false,
          keyboardType: kind == 'email' ? TextInputType.emailAddress : kind == 'phone' ? TextInputType.phone : TextInputType.text,
          decoration: InputDecoration(labelText: valueLabel))],
      if (f != null) ...[const SizedBox(height: Gap.m), TextField(controller: issuer, decoration: InputDecoration(labelText: f.$2))],
      if (hasExpiry) ...[const SizedBox(height: Gap.m), TextField(controller: expires, keyboardType: TextInputType.datetime,
          decoration: InputDecoration(labelText: kind == 'passport' ? 'Expires' : 'Expires (optional)', hintText: 'YYYY-MM-DD'))],
      const SizedBox(height: Gap.s),
      Text(kVaultKinds[kind]?.$3 ?? '', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
      const SizedBox(height: Gap.l),
      FilledButton.icon(onPressed: busy ? null : _save, icon: const Icon(Icons.fingerprint), label: Text(busy ? 'Saving...' : 'Save with my fingerprint')),
    ])));
  }
}

// ------------------------------------------------------------------ Credit freezes
/// The six bureaus and their own freeze pages, used only when the node does not send its list (the node's list, with pages
/// and phone numbers from its official directory, always wins).
const kBureaus = [
  {'bureau': 'equifax', 'name': 'Equifax', 'freeze_url': 'https://www.equifax.com/personal/credit-report-services/credit-freeze/'},
  {'bureau': 'experian', 'name': 'Experian', 'freeze_url': 'https://www.experian.com/freeze/center.html'},
  {'bureau': 'transunion', 'name': 'TransUnion', 'freeze_url': 'https://www.transunion.com/credit-freeze'},
  {'bureau': 'innovis', 'name': 'Innovis', 'freeze_url': 'https://www.innovis.com/personal/securityFreeze'},
  {'bureau': 'nctue', 'name': 'NCTUE (phone and utility accounts)', 'freeze_url': 'https://www.nctue.com/consumers'},
  {'bureau': 'chexsystems', 'name': 'ChexSystems (bank accounts)', 'freeze_url': 'https://www.chexsystems.com/security-freeze/place-freeze'},
];

class FreezesScreen extends StatefulWidget {
  final Api api;
  const FreezesScreen({super.key, required this.api});
  @override
  State<FreezesScreen> createState() => _FreezesScreenState();
}

class _FreezesScreenState extends State<FreezesScreen> {
  List<Map<String, dynamic>>? rows;
  @override
  void initState() { super.initState(); _load(); }

  static String _id(Map<String, dynamic> b) => str(b['bureau'] ?? b['id']).toLowerCase();

  Future<void> _load() async {
    List<Map<String, dynamic>> got = [];
    try { got = listIn(await widget.api.vault(), ['freezes', 'bureaus']); } catch (_) {}
    final byId = {for (final g in got) _id(g): g};
    final merged = <Map<String, dynamic>>[for (final b in kBureaus) <String, dynamic>{...b, ...?byId[b['bureau']]}];
    for (final g in got) { if (!kBureaus.any((b) => b['bureau'] == _id(g))) merged.add(g); }
    if (mounted) setState(() => rows = merged);
  }

  Future<void> _set(Map<String, dynamic> b) async {
    final pick = await showModalBottomSheet<String>(context: context, showDragHandle: true, builder: (c) => SafeArea(child: Column(mainAxisSize: MainAxisSize.min, children: [
      ListTile(leading: const Icon(Icons.ac_unit), title: const Text('It is frozen'), onTap: () => Navigator.pop(c, 'frozen')),
      ListTile(leading: const Icon(Icons.wb_sunny_outlined), title: const Text('I thawed it for now'), onTap: () => Navigator.pop(c, 'thawed')),
      ListTile(leading: const Icon(Icons.do_not_disturb_on_outlined), title: const Text('I have no file there'), onTap: () => Navigator.pop(c, 'not_needed')),
      ListTile(leading: const Icon(Icons.help_outline), title: const Text("I'm not sure"), onTap: () => Navigator.pop(c, 'unknown')),
    ])));
    if (pick == null || !mounted) return;
    try { await widget.api.setFreeze(_id(b), pick); await _load(); } catch (e) { if (mounted) say(context, e.toString()); }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final list = rows;
    final frozen = list?.where((b) => str(b['status']) == 'frozen').length ?? 0;
    return Scaffold(appBar: AppBar(title: const Text('Credit freezes')), body: SafeArea(child: PageBody(onRefresh: _load, children: [
      Text('A freeze stops anyone opening a new account in your name. It is free, it does not affect your score, and you can thaw it for a day when you apply for something yourself.',
          style: t.bodyLarge),
      const SizedBox(height: Gap.s),
      if (list != null) Text('$frozen of ${list.length} frozen', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
      const SizedBox(height: Gap.m),
      if (list == null) Skeleton.card(lines: 4)
      else for (final b in list) Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Expanded(child: Text(str(b['name']), style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800))),
          _FreezeChip(str(b['status'])),
        ]),
        if (whenOf(b['since']) != null) Text('Marked ${agoOf(whenOf(b['since']))}', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
        Wrap(spacing: Gap.s, children: [
          if (str(b['freeze_url'] ?? b['url']).startsWith('https://')) TextButton.icon(onPressed: () => openOutside(Uri.parse(str(b['freeze_url'] ?? b['url']))),
              icon: const Icon(Icons.open_in_new), label: Text(str(b['status']) == 'frozen' ? 'Manage' : 'Freeze it')),
          if (str(b['thaw_url']).startsWith('https://') && str(b['thaw_url']) != str(b['freeze_url'])) TextButton.icon(onPressed: () => openOutside(Uri.parse(str(b['thaw_url']))),
              icon: const Icon(Icons.open_in_new), label: const Text('Thaw page')),
          if (str(b['phone']).isNotEmpty) TextButton.icon(onPressed: () => openOutside(Uri(scheme: 'tel', path: str(b['phone']).replaceAll(RegExp(r'[^0-9+]'), ''))),
              icon: const Icon(Icons.call_outlined), label: Text(str(b['phone']))),
          TextButton.icon(onPressed: () => _set(b), icon: const Icon(Icons.edit_note), label: const Text('Mark what I did')),
        ]),
      ]))),
      Text('Guardian opens each bureau\'s own page; you sign in there yourself. Guardian never fills in or sends those forms.', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
    ])));
  }
}

class _FreezeChip extends StatelessWidget {
  final String status;
  const _FreezeChip(this.status);
  @override
  Widget build(BuildContext context) {
    final (l, w) = switch (status) { 'frozen' => (Level.auto, 'Frozen'), 'not_needed' => (Level.auto, 'No file'), 'thawed' => (Level.confirm, 'Thawed'),
        'not_frozen' => (Level.block, 'Not frozen'), _ => (null, 'Not known') };
    final ink = l?.ink(context) ?? Theme.of(context).colorScheme.onSurfaceVariant;
    return Container(padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
        decoration: BoxDecoration(borderRadius: BorderRadius.circular(99), color: ink.withValues(alpha: .12), border: Border.all(color: ink.withValues(alpha: .4))),
        child: Text(w, style: TextStyle(color: ink, fontWeight: FontWeight.w800, fontSize: 13)));
  }
}

// ------------------------------------------------------------------ Photo someone sent you
const kImageSearch = [
  ('Google Lens', 'https://lens.google.com/'), ('Bing Visual Search', 'https://www.bing.com/visualsearch'),
  ('TinEye', 'https://tineye.com/'), ('Yandex Images', 'https://yandex.com/images/'),
];

class PhotoSentScreen extends StatelessWidget {
  final Api api;
  const PhotoSentScreen({super.key, required this.api});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return Scaffold(appBar: AppBar(title: const Text('Photo someone sent you')), body: SafeArea(child: PageBody(children: [
      Text('A new online friend, a soldier overseas, a "grandson" with a new phone? Scammers use photos of other people. A reverse image search shows whether the same photo is all over the internet under other names.',
          style: t.bodyLarge),
      const G2Section('Search for the photo yourself'),
      G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('Open one of these, then upload the photo there. Guardian does not send the photo anywhere.', style: t.bodyMedium),
        for (final s in kImageSearch) G2Row(dense: true, leading: const Icon(Icons.image_search), title: s.$1, trailing: const Icon(Icons.open_in_new), onTap: () => openOutside(Uri.parse(s.$2))),
      ])),
      const G2Section('Look at what the photo carries'),
      G2Card(onTap: () => push(context, const PhotoMetaScreen()), child: Row(children: [
        IconTile(Icons.manage_search, color: cs.primary), const SizedBox(width: Gap.m),
        Expanded(child: Text('Check the hidden details: when, where and on what camera it was taken. Read on this phone only.', style: t.bodyMedium)),
        const Icon(Icons.chevron_right),
      ])),
      const SizedBox(height: Gap.l),
      Text('If the same face turns up with a different name, stop talking to them and do not send money.', style: t.bodyMedium?.copyWith(fontWeight: FontWeight.w700)),
    ])));
  }
}

// ------------------------------------------------------------------ Canary tripwires
class CanaryScreen extends StatelessWidget {
  final Api api;
  const CanaryScreen({super.key, required this.api});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    const steps = [
      'Open canarytokens.org (made by Thinkst, free).',
      'Pick "Microsoft Word document" or "Web bug / URL token".',
      'For the alert email, type YOUR OWN email address. For the note, write where you will put it, like "Bank folder on the den PC".',
      'Download the file and save it where a snoop would look: a folder called "Bank" or "Passwords", or attach it to a draft email.',
      'If anyone ever opens it, you get an email straight away saying so. Tell your family and change your passwords.',
    ];
    return Scaffold(appBar: AppBar(title: const Text('Canary tripwires')), body: SafeArea(child: PageBody(children: [
      Text('A tripwire is a harmless file that emails you the moment someone opens it. Put one where a thief or a snooping "tech support" caller would look.', style: t.bodyLarge),
      const SizedBox(height: Gap.l),
      G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        for (var i = 0; i < steps.length; i++) Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          CircleAvatar(radius: 13, backgroundColor: cs.primaryContainer, child: Text('${i + 1}', style: TextStyle(color: cs.onPrimaryContainer, fontWeight: FontWeight.w800, fontSize: 13))),
          const SizedBox(width: Gap.m), Expanded(child: Text(steps[i], style: t.bodyLarge)),
        ])),
        FilledButton.icon(onPressed: () => openOutside(Uri.parse('https://canarytokens.org/generate')), icon: const Icon(Icons.open_in_new), label: const Text('Open canarytokens.org')),
      ])),
      const SizedBox(height: Gap.m),
      Text('Guardian does not make the tripwire for you, and never puts anyone else\'s address in it.', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
    ])));
  }
}

// ------------------------------------------------------------------ Safe look at a link
// Part 8B: the scam-watch report and the lookalike list live in scamwatch.dart (exported above).

// ------------------------------------------------------------------ What is this?
const kStringKinds = {
  'card': 'A payment card number', 'credit_card': 'A payment card number', 'iban': 'An international bank account number (IBAN)', 'routing': 'A US bank routing number',
  'routing_number': 'A US bank routing number', 'ssn': 'Looks like a Social Security number', 'btc': 'A Bitcoin wallet address', 'eth': 'An Ethereum wallet address',
  'crypto': 'A crypto wallet address', 'crypto_wallet': 'A crypto wallet address', 'ip': 'An internet (IP) address', 'url': 'A web link', 'email': 'An email address', 'phone': 'A phone number',
  'tracking': 'A parcel tracking number', 'tracking_number': 'A parcel tracking number', 'gift_card': 'Looks like a gift card code', 'otp': 'A one-time code',
};

/// Kinds someone should never hand over to a caller or a stranger: shown amber, the rest neutral.
const kSensitiveStrings = {'card', 'credit_card', 'iban', 'routing', 'routing_number', 'aba', 'ssn', 'gift_card', 'otp', 'btc', 'eth', 'crypto', 'crypto_wallet',
  'bitcoin', 'ethereum', 'wallet', 'seed_phrase'};

class WhatIsThisScreen extends StatefulWidget {
  final Api api; final String initial;
  const WhatIsThisScreen({super.key, required this.api, this.initial = ''});
  @override
  State<WhatIsThisScreen> createState() => _WhatIsThisScreenState();
}

class _WhatIsThisScreenState extends State<WhatIsThisScreen> {
  late final ctl = TextEditingController(text: widget.initial);
  Map<String, dynamic>? r; bool busy = false; String? error;
  @override
  void dispose() { ctl.dispose(); super.dispose(); }

  Future<void> _go() async {
    final s = ctl.text.trim();
    if (s.isEmpty || busy) return;
    setState(() { busy = true; error = null; });
    try { final v = await widget.api.shieldIdentify(s); if (mounted) setState(() => r = v); } catch (e) { if (mounted) setState(() => error = e.toString()); }
    if (mounted) setState(() => busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final v = r;
    final matches = v == null ? const <Map<String, dynamic>>[] : listIn(v, ['matches', 'results', 'found', 'items']);
    return Scaffold(appBar: AppBar(title: const Text('What is this?')), body: SafeArea(child: PageBody(children: [
      Text('Someone sent you a code, a long number or an address and you are not sure what it is? Paste it. Guardian works it out on the home PC and does not keep it.',
          style: t.bodyLarge),
      const SizedBox(height: Gap.m),
      TextField(controller: ctl, minLines: 2, maxLines: 5, autocorrect: false, enableSuggestions: false,
          decoration: const InputDecoration(labelText: 'Paste it here', alignLabelWithHint: true)),
      const SizedBox(height: Gap.s),
      FilledButton(onPressed: busy ? null : _go, child: Text(busy ? 'Working it out...' : 'What is it?')),
      const SizedBox(height: Gap.xs),
      Text('Never paste a password. A card number is only ever shown masked.', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
      if (error != null) Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text(error!, style: TextStyle(color: cs.error))),
      if (v != null) ...[
        const SizedBox(height: Gap.l),
        if (matches.isEmpty) G2Card(child: Text(str(v['advice']).isNotEmpty ? str(v['advice']) : 'Guardian does not recognise this. If someone is asking you for it, ask your circle first.', style: t.bodyLarge))
        else for (final m in matches) Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: VerdictCard(
            level: kSensitiveStrings.contains(str(m['type'] ?? m['kind'])) ? Level.confirm : Level.notify,
            title: str(m['label']).isNotEmpty ? str(m['label']) : (kStringKinds[str(m['type'] ?? m['kind'])] ?? str(m['type'] ?? m['kind'])),
            // the node masks card numbers, IBANs, SSNs and gift codes in "value"; anything else is what was pasted
            reasons: [if (str(m['value']).isNotEmpty) str(m['value'])],
            advice: str(m['advice']))),
        if (matches.isNotEmpty && str(v['advice']).isNotEmpty) Text(str(v['advice']), style: t.bodyLarge?.copyWith(fontWeight: FontWeight.w700)),
      ],
    ])));
  }
}
