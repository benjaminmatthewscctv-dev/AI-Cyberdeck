// Part 3 #5 and #7, under Protect → Your accounts:
//   • MailboxCard            — connect a mailbox read-only (the node keeps counts and kinds, never mail), its status,
//                              and disconnect. The sign-in happens in the browser at the provider; the phone only opens
//                              the address the node hands it.
//   • ImpersonationWatchTile — "Watch for someone pretending to be me": own name and town, with consent, so the
//                              community watch can look for copied profiles. Hits come to the circle as a question.
import 'package:flutter/material.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:url_launcher/url_launcher.dart';
import 'api.dart';
import 'theme.dart';

class MailboxCard extends StatefulWidget {
  final Api api;
  /// Overrides url_launcher in tests.
  final Future<bool> Function(Uri)? open;
  const MailboxCard({super.key, required this.api, this.open});
  @override
  State<MailboxCard> createState() => _MailboxCardState();
}

class _MailboxCardState extends State<MailboxCard> {
  Map<String, dynamic>? status; Map<String, dynamic>? recent; String? err; bool busy = false;

  @override
  void initState() { super.initState(); _load(); }

  Future<void> _load() async {
    try { status = await widget.api.mailStatus(); err = null; } catch (e) { err = e.toString(); }
    if (status?['connected'] == true) { try { recent = await widget.api.mailRecent(); } catch (_) {} }
    if (mounted) setState(() {});
  }

  Future<void> _connect(String provider) async {
    setState(() { busy = true; err = null; });
    try {
      final r = await widget.api.mailConnect(provider);
      final url = (r['url'] ?? r['auth_url'] ?? r['authorize_url'] ?? '').toString();
      if (url.isEmpty) throw ApiError('The node did not hand back a sign-in address.');
      final uri = Uri.parse(url);
      final ok = await (widget.open ?? (u) => launchUrl(u, mode: LaunchMode.externalApplication))(uri);
      if (!ok) throw ApiError('No browser could open the sign-in page.');
    } catch (e) { err = e.toString(); }
    if (mounted) setState(() => busy = false);
  }

  Future<void> _disconnect() async {
    final ok = await showDialog<bool>(context: context, builder: (d) => AlertDialog(
      title: const Text('Disconnect the mailbox?'),
      content: const Text('The node forgets its key to your mail at once. Nothing it counted is affected.'),
      actions: [TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')), FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Disconnect'))]));
    if (ok != true || !mounted) return;
    setState(() => busy = true);
    try { await widget.api.mailDisconnect(); } catch (e) { err = e.toString(); }
    await _load();
    if (mounted) setState(() => busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final s = status;
    final configured = s == null || s['configured'] != false;
    final connected = s?['connected'] == true;
    final provider = (s?['provider'] ?? '').toString();
    final events = ((recent?['events_week'] ?? recent?['events'] ?? s?['events_week']) as num?)?.toInt();
    final clusters = ((recent?['clusters_week'] ?? recent?['clusters'] ?? s?['clusters_week']) as num?)?.toInt();
    return Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        Icon(connected ? Icons.mark_email_read_outlined : Icons.mail_lock_outlined, color: connected ? Risk.ok : cs.primary), const SizedBox(width: 12),
        Expanded(child: Text(connected ? 'Mailbox watched${provider.isNotEmpty ? ' ($provider)' : ''}' : 'Watch my mailbox for account takeovers',
            style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700))),
      ]),
      const SizedBox(height: 8),
      Text(connected
          ? 'Your node looks every 10 minutes for password resets, new sign-in alerts and wiring-instruction mails. Several resets from '
            'different places in a few minutes means someone is taking over your accounts, and the circle is told. '
            'Only counts and kinds are kept, never the mail itself.'
          : 'Scammers who get into one account rush to reset the others. With read-only access to your mail, your node can spot a '
            'burst of reset emails and warn the circle in minutes. It reads only the sender and the first line of matching mails, '
            'keeps only counts, and you can disconnect it here any time.', style: t.bodyMedium),
      if (connected && (events != null || clusters != null)) Padding(padding: const EdgeInsets.only(top: 8), child: Text(
          'This week: ${events ?? 0} matching mail${events == 1 ? '' : 's'}, ${clusters ?? 0} takeover warning${clusters == 1 ? '' : 's'}.',
          style: t.bodyMedium?.copyWith(fontWeight: FontWeight.w600))),
      if (s != null && !configured) Padding(padding: const EdgeInsets.only(top: 8), child: Text(
          (s['how'] ?? 'Your node is not set up for mail yet. Whoever looks after Security Center adds the Gmail or Outlook keys on the PC.').toString(),
          style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant))),
      if (err != null) Padding(padding: const EdgeInsets.only(top: 8), child: Text(err!, style: t.bodyMedium?.copyWith(color: Risk.caution))),
      const SizedBox(height: 12),
      if (connected) SizedBox(width: double.infinity, child: OutlinedButton.icon(onPressed: busy ? null : _disconnect, icon: const Icon(Icons.link_off), label: const Text('Disconnect')))
      else if (configured) Row(children: [
        Expanded(child: FilledButton(onPressed: busy ? null : () => _connect('gmail'), child: const Text('Connect Gmail'))),
        const SizedBox(width: 8),
        Expanded(child: FilledButton.tonal(onPressed: busy ? null : () => _connect('outlook'), child: const Text('Connect Outlook'))),
      ]),
      if (!connected && configured) Padding(padding: const EdgeInsets.only(top: 8), child: Text(
          'Your browser opens Google\'s or Microsoft\'s own sign-in page. Security Center never sees your password.', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
    ]));
  }
}

/// #7. The toggle state is mirrored in prefs because the contract has no GET for it; the node keeps the watch term.
class ImpersonationWatchTile extends StatefulWidget {
  final Api api;
  const ImpersonationWatchTile({super.key, required this.api});
  @override
  State<ImpersonationWatchTile> createState() => _ImpersonationWatchTileState();
}

class _ImpersonationWatchTileState extends State<ImpersonationWatchTile> {
  static const _pref = 'people_watch';
  bool on = false, busy = false; String name = '', town = ''; String? err;

  @override
  void initState() {
    super.initState();
    SharedPreferences.getInstance().then((p) { if (mounted) setState(() { on = p.getBool(_pref) ?? false; name = p.getString('${_pref}_name') ?? ''; town = p.getString('${_pref}_town') ?? ''; }); }).catchError((_) {});
    if (widget.api.linked) {
      widget.api.peopleWatchStatus().then((r) {                                 // the node's answer wins over the local mirror
        if (!mounted || r['watching'] == null) return;
        setState(() { on = r['watching'] == true; name = (r['display_name'] ?? name).toString(); town = (r['town'] ?? town).toString(); });
      }).catchError((_) {});
    }
  }

  Future<void> _set(bool v) async {
    if (v) {
      final n = TextEditingController(text: name), tn = TextEditingController(text: town);
      final go = await showDialog<bool>(context: context, builder: (d) => AlertDialog(
        title: const Text('Watch for someone pretending to be me'),
        content: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
          const Text('Your node and the community watch look for posts and profiles using your name and town, the way a scammer does to reach '
              'your friends. Only your own name may be entered. If something turns up, your circle is asked "is this really you?".'),
          const SizedBox(height: 12),
          TextField(controller: n, maxLength: 60, textCapitalization: TextCapitalization.words, decoration: const InputDecoration(labelText: 'Your name as people know it')),
          TextField(controller: tn, maxLength: 60, textCapitalization: TextCapitalization.words, decoration: const InputDecoration(labelText: 'Your town')),
        ]),
        actions: [TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')), FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('I consent, watch for me'))]));
      if (go != true || !mounted) return;
      if (n.text.trim().isEmpty) { setState(() => err = 'Enter your name first.'); return; }
      name = n.text.trim(); town = tn.text.trim();
    }
    setState(() { busy = true; err = null; });
    try {
      await widget.api.peopleWatch(name, town, consent: v);
      on = v;
      final p = await SharedPreferences.getInstance();
      await p.setBool(_pref, v); await p.setString('${_pref}_name', name); await p.setString('${_pref}_town', town);
    } catch (e) { err = e.toString(); }
    if (mounted) setState(() => busy = false);
  }

  @override
  Widget build(BuildContext context) => Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
    SwitchListTile(secondary: const Icon(Icons.face_retouching_natural), value: on, onChanged: (busy || !widget.api.linked) ? null : _set,
      title: const Text('Watch for someone pretending to be me', style: TextStyle(fontWeight: FontWeight.w600)),
      subtitle: Text(on ? 'Watching for "$name${town.isNotEmpty ? ' $town' : ''}" being copied. Hits go to your circle as a question.'
          : 'Scammers copy a real person\'s profile to reach their friends. With your consent, your node watches for your name being used.')),
    if (err != null) Padding(padding: const EdgeInsets.fromLTRB(16, 0, 16, 8), child: Text(err!, style: const TextStyle(color: Risk.caution))),
  ]);
}
