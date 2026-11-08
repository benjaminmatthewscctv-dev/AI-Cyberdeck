// Part 8B (CONTRACT-PART8B.md, Module G) - Email Trail ("Who has my email") on the phone.
//   TrailHubScreen     - status (or why it is not set up yet), "make an alias for a site" (fingerprint), the aliases list,
//                        where the alias mail goes, and the honest limits.
//   TrailAliasScreen   - one alias's trail: who it was given to (with the privacy-policy snapshot of that day) and every
//                        other company that emailed it since, coloured by what that means; leaks name the leaking site.
//   TrailOptoutScreen  - the opt-out plan: one letter per company (mailto drafts the member sends from their own mail app),
//                        web forms, which unsubscribe links are safe and which are not, the block rule for the owner, and a
//                        complaint draft when a "we don't sell" site's address was passed on.
//   TrailChoiceScreen  - each adult chooses "household mailbox" or "forward to me" (fingerprint). Children don't choose.
// Guardian never sends, opens, deletes or clicks anything in the member's mail. Replies are read defensively.
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import '../api.dart';
import 'exposure.dart' show openOutside, LinkOpener, Pill2;
import 'levels.dart';
import 'models.dart';
import 'optout.dart' show ClipboardGuard, draftsOf;
import 'presence.dart';
import 'ui.dart';

// ------------------------------------------------------------------ words
/// What a sender's category means, in the family's words, and its colour.
const kTrailCategory = {
  'first_party': 'From the site itself', 'shared': 'Shared with a partner', 'sold': 'Passed on or sold',
  'spam': 'Junk mail', 'breach_notice': 'A data-breach notice', 'phishing': 'A phishing attempt',
};
Level trailLevel(String category) => switch (category) {
  'first_party' => Level.auto, 'shared' => Level.confirm, 'sold' => Level.family, 'spam' => Level.notify,
  'breach_notice' || 'phishing' => Level.block, _ => Level.notify };

const kLetterKinds = {
  'delete_and_opt_out': 'Delete my details and stop sharing them',
  'shine_the_light': 'Who did you give my details to? (California)',
};

String dateWords(dynamic v) {
  final d = whenOf(v);
  if (d == null) return '';
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  return '${months[d.month - 1]} ${d.day}, ${d.year}';
}

Uri? _web(dynamic v) {
  final s = str(v);
  if (!s.toLowerCase().startsWith('https://')) return null;
  return Uri.tryParse(s);
}

/// A block of text the owner pastes somewhere (a Gmail filter, a Workspace routing rule), with a copy button.
class CopyBlock extends StatelessWidget {
  final String title, where, text;
  const CopyBlock({super.key, required this.title, this.where = '', required this.text});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return Padding(padding: const EdgeInsets.only(top: Gap.s), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(title, style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
      if (where.isNotEmpty) Text(where, style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
      const SizedBox(height: Gap.xs),
      Container(width: double.infinity, padding: const EdgeInsets.all(Gap.m),
          decoration: BoxDecoration(color: cs.surfaceContainerHighest, borderRadius: BorderRadius.circular(12)),
          child: SelectableText(text, style: t.bodySmall?.copyWith(fontFamily: 'monospace'))),
      Align(alignment: Alignment.centerRight, child: TextButton.icon(onPressed: () async {
        await Clipboard.setData(ClipboardData(text: text));
        if (context.mounted) say(context, 'Copied.');
      }, icon: const Icon(Icons.copy, size: 18), label: const Text('Copy'))),
    ]));
  }
}

// ------------------------------------------------------------------ the hub
class TrailHubScreen extends StatefulWidget {
  final Api api; final LinkOpener? opener;
  const TrailHubScreen({super.key, required this.api, this.opener});
  @override
  State<TrailHubScreen> createState() => _TrailHubScreenState();
}

class _TrailHubScreenState extends State<TrailHubScreen> {
  Map<String, dynamic>? status, aliases, choice; String? err; bool busy = false;
  final site = TextEditingController(), privacy = TextEditingController();
  @override
  void initState() { super.initState(); _load(); }
  @override
  void dispose() { site.dispose(); privacy.dispose(); super.dispose(); }

  Future<void> _load() async {
    if (!widget.api.linked) { setState(() => err = 'Link this phone to Security Center first.'); return; }
    try {
      final s = await widget.api.trailStatus();
      Map<String, dynamic>? a, c;
      if (s['configured'] == true) {
        try { a = await widget.api.trailAliases(); } catch (_) {}
        try { c = await widget.api.trailChoice(); } catch (_) {}
      }
      if (mounted) setState(() { status = s; aliases = a; choice = c; err = null; });
    } catch (e) { if (mounted) setState(() => err = plainError(e)); }
  }

  Future<void> _make() async {
    final s = site.text.trim();
    if (s.isEmpty || busy) { if (s.isEmpty) say(context, 'Type the site first.'); return; }
    final p = privacy.text.trim();
    if (p.isNotEmpty && !p.toLowerCase().startsWith('https://')) { say(context, 'The privacy page should start with https://'); return; }
    final tok = await Presence.instance.token(context, widget.api, 'alias_create', why: 'Make an Email Trail alias for $s');
    if (tok == null || !mounted) return;
    setState(() => busy = true);
    try {
      final r = await widget.api.trailCreate(s, tok, privacyUrl: p);
      final a = mapOf(r['alias']);
      final addr = str(a['alias']);
      site.clear(); privacy.clear();
      if (addr.isNotEmpty) {
        await Clipboard.setData(ClipboardData(text: addr));
        if (mounted) say(context, 'Made and copied: use it to sign up at $s.');
      }
      await _load();
    } catch (e) { if (mounted) say(context, plainError(e)); }
    if (mounted) setState(() => busy = false);
  }

  Future<void> _open(Map<String, dynamic> a) async {
    await push(context, TrailAliasScreen(api: widget.api, id: str(a['id']), opener: widget.opener));
    if (mounted) _load();
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final s = status;
    final children = <Widget>[
      Text('Sign up to a website with its own Guardian address. If any other company ever emails that address, you know the site '
          'shared or sold it, and Guardian helps you tell them to stop.', style: t.bodyLarge),
      const SizedBox(height: Gap.l),
    ];
    if (s == null) {
      children.add(err == null ? Skeleton.card() : G2Card(child: EmptyState(icon: Icons.cloud_off_outlined, title: 'Not available right now', body: err, action: 'Try again', onAction: _load)));
    } else if (s['configured'] != true) {
      children.add(const G2Card(key: ValueKey('trail-not-setup'), child: EmptyState(icon: Icons.mark_email_unread_outlined, title: 'Not set up at home yet',
          body: 'Email Trail needs a little setup first: whoever runs Guardian adds the alias domain and the family\'s watch mailbox in '
              'Security Center (Quick setup, Email Trail). Then you can make aliases here.')));
    } else {
      final list = listIn(aliases, const ['aliases', 'items']);
      final w = mapOf(s['watch']);
      final c = choice;
      children.add(G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('Make an address for a site', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
        const SizedBox(height: Gap.s),
        TextField(key: const ValueKey('trail-site'), controller: site, textInputAction: TextInputAction.next,
            decoration: const InputDecoration(labelText: 'Which site?', hintText: 'e.g. shopco.com')),
        const SizedBox(height: Gap.s),
        TextField(key: const ValueKey('trail-privacy'), controller: privacy, keyboardType: TextInputType.url, autocorrect: false,
            decoration: const InputDecoration(labelText: 'Its privacy page (optional)', hintText: 'https://...')),
        const SizedBox(height: Gap.s),
        SizedBox(width: double.infinity, child: FilledButton.icon(key: const ValueKey('trail-make'), onPressed: busy ? null : _make,
            icon: const Icon(Icons.fingerprint), label: const Text('Make it'))),
        const SizedBox(height: Gap.xs),
        Text('Asks for your fingerprint. Guardian saves a copy of the site\'s privacy policy as it is today, so you can show what it promised.',
            style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
      ])));
      children.add(const G2Section('Your addresses'));
      if (list.isEmpty) {
        children.add(const G2Card(child: EmptyState(icon: Icons.alternate_email, title: 'None yet', body: 'Make one for the next site you sign up to.')));
      } else {
        children.add(G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
          for (final a in list) G2Row(key: ValueKey('trail-alias-${str(a['id'])}'), onTap: () => _open(a),
              leading: IconTile(Icons.alternate_email, color: a['leaked'] == true ? Level.block.ink(context) : cs.primary, size: 40),
              title: str(a['site']).isEmpty ? str(a['alias']) : str(a['site']),
              subtitle: [
                str(a['alias']),
                if (numOf(a['other_companies']) != null && numOf(a['other_companies'])! > 0)
                  '${numOf(a['other_companies'])!.toInt()} other compan${numOf(a['other_companies']) == 1 ? 'y' : 'ies'} emailed it'
                else 'Only the site so far',
                if (dateWords(a['created']).isNotEmpty) 'since ${dateWords(a['created'])}',
              ].join(' · '),
              trailing: a['leaked'] == true ? Pill2('Passed on', color: Level.block.ink(context)) : const Icon(Icons.chevron_right)),
        ])));
      }
      if (c != null && c['can_forward'] == true) {
        children.add(const G2Section('Where your alias mail goes'));
        children.add(G2Card(key: const ValueKey('trail-choice-tile'), onTap: () async { await push(context, TrailChoiceScreen(api: widget.api)); if (mounted) _load(); },
            child: Row(children: [
          IconTile(str(c['choice']) == 'forward' ? Icons.forward_to_inbox : Icons.inbox_outlined, color: cs.primary), const SizedBox(width: Gap.m),
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(str(c['choice']) == 'forward' ? 'Forwarded to you' : 'The household mailbox', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
            Text(str(c['choice']) == 'forward' ? 'Only you see your trail.' : 'Guardian reads it in the family\'s watch mailbox, and the owner can see it.',
                style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
          ])),
          const Icon(Icons.chevron_right),
        ])));
      }
      final last = whenOf(w['last_scan']);
      children.add(Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text(
          w['linked'] == true ? (last == null ? 'The watch mailbox is linked; Guardian has not read it yet.' : 'Guardian last read the watch mailbox ${agoOf(last)}.')
              : 'The watch mailbox is not linked yet, so senders are not shown. The owner links it in Security Center.',
          style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))));
      final limits = strs(s['limits']);
      if (limits.isNotEmpty) {
        children.add(const G2Section('What it can and cannot see'));
        children.add(G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          for (final l in limits) Padding(padding: const EdgeInsets.only(bottom: Gap.xs), child: Text('- $l', style: t.bodyMedium)),
        ])));
      }
    }
    return Scaffold(appBar: AppBar(title: const Text('Who has my email')), body: SafeArea(child: PageBody(onRefresh: _load, maxWidth: 760, children: children)));
  }
}

// ------------------------------------------------------------------ one alias's trail
class TrailAliasScreen extends StatefulWidget {
  final Api api; final String id; final LinkOpener? opener;
  const TrailAliasScreen({super.key, required this.api, required this.id, this.opener});
  @override
  State<TrailAliasScreen> createState() => _TrailAliasScreenState();
}

class _TrailAliasScreenState extends State<TrailAliasScreen> {
  Map<String, dynamic>? r; String? err; bool busy = false;
  LinkOpener get _opener => widget.opener ?? openOutside;
  @override
  void initState() { super.initState(); _load(); }
  Future<void> _load() async {
    try { final v = await widget.api.trailAlias(widget.id); if (mounted) setState(() { r = v; err = null; }); }
    catch (e) { if (mounted) setState(() => err = plainError(e)); }
  }

  Future<void> _delete(String site) async {
    final ok = await showDialog<bool>(context: context, builder: (d) => AlertDialog(title: const Text('Stop tracking this address?'),
        content: const Text('Guardian forgets this address and its trail. Mail sent to it keeps arriving until the owner adds the block rule Guardian shows next.'),
        actions: [TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Delete'))]));
    if (ok != true || !mounted) return;
    final tok = await Presence.instance.token(context, widget.api, 'alias_delete', why: 'Delete the Email Trail address for $site');
    if (tok == null || !mounted) return;
    setState(() => busy = true);
    try {
      final res = await widget.api.trailDelete(widget.id, tok);
      if (!mounted) return;
      await showModalBottomSheet<void>(context: context, isScrollControlled: true, showDragHandle: true, builder: (c) => SafeArea(child: SingleChildScrollView(
          padding: const EdgeInsets.fromLTRB(Gap.l, 0, Gap.l, Gap.l), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('Deleted', style: Theme.of(c).textTheme.titleLarge?.copyWith(fontWeight: FontWeight.w800)),
        const SizedBox(height: Gap.s),
        Text(str(res['message']).isEmpty ? 'Guardian stopped tracking this address.' : str(res['message'])),
        KillSwitchView(kill: mapOf(res['kill_switch'])),
      ]))));
      if (mounted) Navigator.of(context).pop(true);
    } catch (e) { if (mounted) say(context, plainError(e)); }
    if (mounted) setState(() => busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final v = r;
    final children = <Widget>[];
    if (v == null) {
      children.add(err == null ? Skeleton.card() : G2Card(child: EmptyState(icon: Icons.cloud_off_outlined, title: 'Not available right now', body: err, action: 'Try again', onAction: _load)));
    } else {
      final a = mapOf(v['alias']);
      final g = mapOf(v['given_to']);
      final site = str(g['site']).isNotEmpty ? str(g['site']) : str(a['site']);
      final since = maps(v['since']);
      final others = since.where((s) => str(s['category']) != 'first_party').toList();
      final snap = _web(g['snapshot_url']), pol = _web(g['privacy_url']);
      children.add(G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('Given to $site', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
        if (dateWords(g['date']).isNotEmpty) Text('on ${dateWords(g['date'])}', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
        const SizedBox(height: Gap.s),
        Row(children: [
          Expanded(child: SelectableText(str(a['alias']), key: const ValueKey('trail-address'), style: t.bodyLarge?.copyWith(fontWeight: FontWeight.w700))),
          IconButton(tooltip: 'Copy the address', icon: const Icon(Icons.copy), onPressed: () async {
            await Clipboard.setData(ClipboardData(text: str(a['alias'])));
            if (context.mounted) say(context, 'Copied.');
          }),
        ]),
        Wrap(spacing: Gap.s, children: [
          if (snap != null) TextButton.icon(onPressed: () => _opener(snap), icon: const Icon(Icons.history_edu_outlined), label: const Text('Their privacy policy that day')),
          if (pol != null) TextButton.icon(onPressed: () => _opener(pol), icon: const Icon(Icons.policy_outlined), label: const Text('Privacy page now')),
        ]),
      ])));
      if (str(v['note']).isNotEmpty) {
        children.add(Padding(padding: const EdgeInsets.only(top: Gap.m), child: G2Card(color: Level.notify.wash(context), border: Level.notify.accent, child: Text(str(v['note'])))));
      }
      for (final l in strs(v['leaks'])) {
        children.add(Padding(padding: const EdgeInsets.only(top: Gap.m), child: G2Card(color: Level.block.wash(context), border: Level.block.accent, child: Row(children: [
          Icon(Icons.gpp_bad_outlined, color: Level.block.ink(context)), const SizedBox(width: Gap.m),
          Expanded(child: Text(l, style: t.bodyLarge?.copyWith(fontWeight: FontWeight.w600))),
        ]))));
      }
      children.add(G2Section(others.isEmpty ? 'Who emailed it' : '${others.length} other compan${others.length == 1 ? 'y' : 'ies'} emailed it'));
      if (since.isEmpty) {
        children.add(const G2Card(child: Text('No mail to this address yet. Guardian keeps watching.')));
      } else {
        children.add(G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
          for (final s in since) Builder(builder: (context) {
            final cat = str(s['category']); final lvl = trailLevel(cat);
            final n = numOf(s['emails'])?.toInt() ?? 0;
            return G2Row(key: ValueKey('trail-sender-${str(s['domain'])}'), leading: StatusDot(lvl.accent, size: 12),
                title: str(s['company']).isNotEmpty ? str(s['company']) : str(s['domain']),
                subtitle: [
                  str(s['category_text']).isNotEmpty ? str(s['category_text']) : (kTrailCategory[cat] ?? cat),
                  if (dateWords(s['first_seen']).isNotEmpty) 'first ${dateWords(s['first_seen'])}',
                  '$n email${n == 1 ? '' : 's'}',
                  if (str(s['source_found']).isNotEmpty) str(s['source_found']),
                  if (str(s['evidence_label']).isNotEmpty) 'kept in Gmail as ${str(s['evidence_label'])}',
                ].join(' · '),
                trailing: Pill2(kTrailCategory[cat] ?? cat, color: lvl.ink(context)));
          }),
        ])));
      }
      children.add(const SizedBox(height: Gap.l));
      children.add(FilledButton.icon(key: const ValueKey('trail-optout'), onPressed: () => push(context, TrailOptoutScreen(api: widget.api, id: widget.id, opener: widget.opener)),
          icon: const Icon(Icons.outgoing_mail), label: const Text('Ask them to stop and delete it')));
      children.add(const SizedBox(height: Gap.s));
      children.add(OutlinedButton.icon(key: const ValueKey('trail-delete'), onPressed: busy ? null : () => _delete(site),
          icon: const Icon(Icons.delete_outline), label: const Text('Delete this address')));
      final limits = strs(v['limits']);
      if (limits.isNotEmpty) {
        children.add(Padding(padding: const EdgeInsets.only(top: Gap.l), child: Text(limits.first, style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))));
      }
    }
    return Scaffold(appBar: AppBar(title: const Text('Email trail')), body: SafeArea(child: PageBody(onRefresh: _load, maxWidth: 760, children: children)));
  }
}

/// The block rule ("kill switch") for an alias: a Gmail filter and a Workspace routing rule, for the owner to add.
class KillSwitchView extends StatelessWidget {
  final Map<String, dynamic> kill;
  const KillSwitchView({super.key, required this.kill});
  @override
  Widget build(BuildContext context) {
    final f = mapOf(kill['gmail_filter']), r = mapOf(kill['routing_rule']);
    if (str(f['text']).isEmpty && str(r['text']).isEmpty) return const SizedBox.shrink();
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      const SizedBox(height: Gap.s),
      Text('To stop mail to this address, send these to whoever runs Guardian at home:', style: Theme.of(context).textTheme.bodyMedium),
      if (str(f['text']).isNotEmpty) CopyBlock(key: const ValueKey('kill-filter'), title: 'Gmail filter', where: str(f['where']), text: str(f['text'])),
      if (str(r['text']).isNotEmpty) CopyBlock(key: const ValueKey('kill-routing'), title: 'Routing rule', where: str(r['where']), text: str(r['text'])),
    ]);
  }
}

// ------------------------------------------------------------------ opt-out
class TrailOptoutScreen extends StatefulWidget {
  final Api api; final String id; final LinkOpener? opener;
  const TrailOptoutScreen({super.key, required this.api, required this.id, this.opener});
  @override
  State<TrailOptoutScreen> createState() => _TrailOptoutScreenState();
}

class _TrailOptoutScreenState extends State<TrailOptoutScreen> {
  Map<String, dynamic>? r; String? err; bool busy = false;
  LinkOpener get _opener => widget.opener ?? openOutside;
  @override
  void initState() { super.initState(); _load(); }
  Future<void> _load({bool refresh = false}) async {
    setState(() => busy = true);
    try { final v = await widget.api.trailOptout(widget.id, refresh: refresh); if (mounted) setState(() { r = v; err = null; }); }
    catch (e) { if (mounted) setState(() => err = plainError(e)); }
    if (mounted) setState(() => busy = false);
  }

  Future<void> _copy(String text, String what) async {
    if (await ClipboardGuard.copy(text) && mounted) say(context, '$what copied. It is wiped from the clipboard in a minute.');
  }

  Widget _letter(BuildContext context, Map<String, dynamic> l) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final drafts = draftsOf(l);
    final form = _web(l['web_form']);
    final company = str(l['company']).isNotEmpty ? str(l['company']) : str(l['domain']);
    return Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: G2Card(key: ValueKey('trail-letter-${str(l['domain'])}-${str(l['kind'])}'),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(company, style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
      Text(kLetterKinds[str(l['kind'])] ?? str(l['subject']), style: t.bodyMedium?.copyWith(fontWeight: FontWeight.w600)),
      if (str(l['why']).isNotEmpty) Text(str(l['why']), style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
      const SizedBox(height: Gap.xs),
      Text(l['missing_to'] == true || str(l['to']).isEmpty ? "Guardian didn't find their privacy address. Look on their privacy page and type it into your mail app."
          : 'To: ${str(l['to'])}', style: t.bodySmall),
      const SizedBox(height: Gap.s),
      Wrap(spacing: Gap.s, runSpacing: Gap.xs, children: [
        for (var i = 0; i < drafts.length; i++) FilledButton.icon(onPressed: () => _opener(drafts[i].uri), icon: const Icon(Icons.outgoing_mail, size: 18),
            label: Text(drafts.length == 1 ? 'Open in my mail app' : 'Part ${i + 1} of ${drafts.length}')),
        OutlinedButton.icon(onPressed: () => _copy(str(l['body']).isNotEmpty ? str(l['body']) : drafts.map((d) => d.text).join('\n\n'), 'The letter'),
            icon: const Icon(Icons.copy, size: 18), label: const Text('Copy the letter')),
        if (form != null) OutlinedButton.icon(onPressed: () => _opener(form), icon: const Icon(Icons.open_in_new, size: 18), label: const Text('Their privacy form')),
      ]),
    ])));
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final v = r;
    final children = <Widget>[];
    if (v == null) {
      children.add(err == null ? Skeleton.card() : G2Card(child: EmptyState(icon: Icons.cloud_off_outlined, title: 'Not available right now', body: err, action: 'Try again', onAction: _load)));
    } else {
      final send = mapOf(v['send_from']);
      final law = mapOf(v['law']);
      final letters = maps(v['letters']);
      final unsub = maps(v['unsubscribe']).where((u) => _web(u['url']) != null).toList();
      final dont = maps(v['dont_unsubscribe']);
      final comp = mapOf(v['complaint']);
      final missing = strs(v['profile_missing']);
      children.add(Text('Guardian wrote these for you. You send each one yourself, from your own mail, and you can read every word first.', style: t.bodyLarge));
      if (str(send['how']).isNotEmpty) {
        children.add(Padding(padding: const EdgeInsets.only(top: Gap.m), child: G2Card(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('Send them from', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
          Text(str(send['how']), style: t.bodyMedium),
        ]))));
      }
      if (missing.isNotEmpty) {
        children.add(Padding(padding: const EdgeInsets.only(top: Gap.m), child: G2Card(color: Level.confirm.wash(context), border: Level.confirm.accent,
            child: Text('Add your ${missing.map((m) => m == 'full_name' ? 'full name' : m).join(' and ')} under My exposure, Opt me out, so the letters can name you and your state\'s law.',
                style: t.bodyMedium))));
      }
      if (law.isNotEmpty || numOf(v['deadline_days']) != null) {
        children.add(Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text([
          if (str(law['name']).isNotEmpty) 'These letters use ${str(law['name'])}.',
          if (numOf(v['deadline_days']) != null) 'Companies should answer within ${numOf(v['deadline_days'])!.toInt()} days.',
        ].join(' '), style: t.bodyMedium)));
      }
      children.add(G2Section('Letters (${letters.length})', action: busy ? null : 'Look again', onAction: busy ? null : () => _load(refresh: true)));
      children.addAll(letters.isEmpty ? [const G2Card(child: Text('No letters needed yet.'))] : letters.map((l) => _letter(context, l)));
      if (unsub.isNotEmpty) {
        children.add(const G2Section('Safe to unsubscribe'));
        children.add(G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
          for (final u in unsub) G2Row(dense: true, leading: Icon(Icons.unsubscribe_outlined, color: Level.auto.ink(context)), title: str(u['company']),
              subtitle: 'The site itself: its unsubscribe link is fine to use', trailing: const Icon(Icons.open_in_new), onTap: () => _opener(_web(u['url'])!)),
        ])));
      }
      if (dont.isNotEmpty) {
        children.add(const G2Section("Don't unsubscribe from these"));
        children.add(G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
          for (final d in dont) G2Row(dense: true, leading: Icon(Icons.do_not_touch_outlined, color: Level.block.ink(context)), title: str(d['company']), subtitle: str(d['why'])),
        ])));
      }
      final kill = mapOf(v['kill_switch']);
      if (kill.isNotEmpty) {
        children.add(const G2Section('Block this address'));
        children.add(G2Card(child: KillSwitchView(kill: kill)));
      }
      if (comp.isNotEmpty) {
        final ftc = _web(comp['ftc_url']), ag = _web(comp['ag_url']);
        children.add(const G2Section('Make a complaint'));
        children.add(G2Card(key: const ValueKey('trail-complaint'), color: Level.family.wash(context), border: Level.family.accent,
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(str(comp['why']), style: t.bodyLarge?.copyWith(fontWeight: FontWeight.w600)),
          const SizedBox(height: Gap.s),
          Wrap(spacing: Gap.s, runSpacing: Gap.xs, children: [
            OutlinedButton.icon(onPressed: () => _copy('${str(comp['subject'])}\n\n${str(comp['body'])}', 'The complaint'), icon: const Icon(Icons.copy, size: 18), label: const Text('Copy the complaint')),
            if (ftc != null) FilledButton.icon(onPressed: () => _opener(ftc), icon: const Icon(Icons.open_in_new, size: 18), label: const Text('FTC')),
            if (ag != null) FilledButton.tonalIcon(onPressed: () => _opener(ag), icon: const Icon(Icons.open_in_new, size: 18), label: const Text('State attorney general')),
          ]),
        ])));
      }
      if (str(v['gpc_tip']).isNotEmpty) children.add(Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text(str(v['gpc_tip']), style: t.bodyMedium)));
      final limits = strs(v['limits']);
      if (limits.isNotEmpty) {
        children.add(Padding(padding: const EdgeInsets.only(top: Gap.l), child: Text(limits.join(' '), style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))));
      }
    }
    return Scaffold(appBar: AppBar(title: const Text('Ask them to stop')), body: SafeArea(child: PageBody(maxWidth: 760, children: children)));
  }
}

// ------------------------------------------------------------------ the family choice
class TrailChoiceScreen extends StatefulWidget {
  final Api api;
  const TrailChoiceScreen({super.key, required this.api});
  @override
  State<TrailChoiceScreen> createState() => _TrailChoiceScreenState();
}

class _TrailChoiceScreenState extends State<TrailChoiceScreen> {
  Map<String, dynamic>? r; String? err, picked; bool busy = false;
  final addr = TextEditingController();
  @override
  void initState() { super.initState(); _load(); }
  @override
  void dispose() { addr.dispose(); super.dispose(); }
  Future<void> _load() async {
    try { final v = await widget.api.trailChoice(); if (mounted) setState(() { r = v; picked ??= str(v['choice']); err = null; }); }
    catch (e) { if (mounted) setState(() => err = plainError(e)); }
  }

  Future<void> _save() async {
    final c = picked ?? 'household';
    final to = addr.text.trim();
    if (c == 'forward' && to.isEmpty && str(r?['forward_to']).isEmpty) { say(context, 'Type the email address your alias mail should go to.'); return; }
    final tok = await Presence.instance.token(context, widget.api, 'trail_choice');
    if (tok == null || !mounted) return;
    setState(() => busy = true);
    try {
      final v = await widget.api.trailSetChoice(c, tok, forwardTo: c == 'forward' ? (to.isEmpty ? null : to) : null);
      addr.clear();
      if (mounted) { setState(() { r = v; picked = str(v['choice']); }); say(context, 'Saved. Whoever runs Guardian at home is told to update the mail routing.'); }
    } catch (e) { if (mounted) say(context, plainError(e)); }
    if (mounted) setState(() => busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final v = r;
    final children = <Widget>[];
    if (v == null) {
      children.add(err == null ? Skeleton.card() : G2Card(child: EmptyState(icon: Icons.cloud_off_outlined, title: 'Not available right now', body: err, action: 'Try again', onAction: _load)));
    } else if (v['can_forward'] != true) {
      children.add(G2Card(key: const ValueKey('trail-choice-child'), child: EmptyState(icon: Icons.child_care_outlined, title: 'The household mailbox',
          body: str(v['note']).isNotEmpty ? str(v['note']) : "Children's alias mail always stays in the household mailbox.")));
    } else {
      final choices = maps(v['choices']).isNotEmpty ? maps(v['choices']) : const [
        {'id': 'household', 'label': 'Household mailbox', 'text': "Alias mail stays in the family's watch mailbox."},
        {'id': 'forward', 'label': 'Forward to me', 'text': 'Alias mail goes to your own address instead.'},
      ];
      children.add(Text('Choose where mail to your Guardian addresses goes. You can change this any time.', style: t.bodyLarge));
      children.add(const SizedBox(height: Gap.m));
      for (final c in choices) {
        final id = str(c['id']); final on = picked == id;
        children.add(Padding(padding: const EdgeInsets.only(bottom: Gap.m), child: G2Card(key: ValueKey('trail-choice-$id'), onTap: () => setState(() => picked = id),
            border: on ? cs.primary : null, child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Icon(on ? Icons.radio_button_checked : Icons.radio_button_unchecked, color: on ? cs.primary : cs.outline), const SizedBox(width: Gap.m),
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(str(c['label']), style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
            Text(str(c['text']), style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
          ])),
        ]))));
      }
      if (picked == 'forward') {
        if (str(v['forward_to']).isNotEmpty) children.add(Text('Now going to ${str(v['forward_to'])}', style: t.bodyMedium));
        children.add(TextField(key: const ValueKey('trail-forward-to'), controller: addr, keyboardType: TextInputType.emailAddress, autocorrect: false,
            decoration: InputDecoration(labelText: str(v['forward_to']).isEmpty ? 'Your own email address' : 'A different address (optional)')));
        if (v['mailbox_linked'] != true) {
          children.add(Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text(
              'Link your own Gmail in Guardian so it can read only the alias mail there. Until then, your trail shows your sign-ups but not who emailed them.',
              style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))));
        }
      }
      children.add(const SizedBox(height: Gap.m));
      children.add(FilledButton.icon(key: const ValueKey('trail-choice-save'), onPressed: busy ? null : _save, icon: const Icon(Icons.fingerprint), label: const Text('Save')));
      if (str(v['routing']).isNotEmpty) children.add(Padding(padding: const EdgeInsets.only(top: Gap.m), child: Text(str(v['routing']), style: t.bodySmall)));
    }
    return Scaffold(appBar: AppBar(title: const Text('Where alias mail goes')), body: SafeArea(child: PageBody(maxWidth: 760, children: children)));
  }
}
