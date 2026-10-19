// Admin tab: the full detection log, customization (overrides, custom lists, categories, caller overrides)
// and user management (phone/device tokens, trusted-circle roles and invites). Backed by AdminApi, which
// signs in with the admin password once and keeps only the node's 7-day session cookie.
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'admin_api.dart';
import 'api.dart';
import 'assurance.dart';
import 'g2/manage_money.dart';
import 'g2/quick_actions.dart';
import 'router_screen.dart';
import 'theme.dart';

String _ago(dynamic ts) {
  if (ts == null) return 'never';
  final s = DateTime.now().millisecondsSinceEpoch / 1000 - (ts as num).toDouble();
  if (s < 90) return 'just now';
  if (s < 3600) return '${(s / 60).round()} min ago';
  if (s < 86400) return '${(s / 3600).round()} h ago';
  return '${(s / 86400).round()} d ago';
}

Color _statusColor(String? s) => switch (s) {
      'pending' => Risk.warning,
      'blocked' => Risk.danger,
      'denied' => Risk.danger,
      'approved' => Risk.ok,
      _ => Risk.caution,
    };

Future<String?> _prompt(BuildContext context, String title, String label, {String initial = '', bool obscure = false}) {
  final c = TextEditingController(text: initial);
  return showDialog<String>(
      context: context,
      builder: (d) => AlertDialog(
            title: Text(title),
            content: TextField(controller: c, autofocus: true, obscureText: obscure, decoration: InputDecoration(labelText: label)),
            actions: [
              TextButton(onPressed: () => Navigator.pop(d), child: const Text('Cancel')),
              FilledButton(onPressed: () => Navigator.pop(d, c.text.trim()), child: const Text('OK')),
            ],
          ));
}

Future<void> _showCode(BuildContext context, String title, String code, String note) => showDialog<void>(
    context: context,
    builder: (d) => AlertDialog(
          title: Text(title),
          content: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
            SelectableText(code, style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w700, fontFamily: 'monospace')),
            const SizedBox(height: 10),
            Text(note),
          ]),
          actions: [
            TextButton(
                onPressed: () {
                  Clipboard.setData(ClipboardData(text: code));
                  Navigator.pop(d);
                },
                child: const Text('Copy')),
            FilledButton(onPressed: () => Navigator.pop(d), child: const Text('Done')),
          ],
        ));

class AdminTab extends StatefulWidget {
  final Api api;
  const AdminTab({super.key, required this.api});
  @override
  State<AdminTab> createState() => _AdminTabState();
}

class _AdminTabState extends State<AdminTab> {
  late final AdminApi admin = AdminApi(widget.api);
  bool ready = false;
  int section = 0;

  @override
  void initState() {
    super.initState();
    admin.load().then((_) {
      if (mounted) setState(() => ready = true);
    });
  }

  void _say(String m) => ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(m)));

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    if (!ready) return const Center(child: CircularProgressIndicator());
    if (!admin.signedIn) return _SignIn(admin: admin, onDone: () => setState(() {}));
    return ListView(padding: const EdgeInsets.fromLTRB(16, 16, 16, 32), children: [
      Row(children: [
        Expanded(child: Text('Admin', style: t.headlineMedium?.copyWith(fontWeight: FontWeight.w800))),
        TextButton.icon(
            onPressed: () async {
              await admin.signOut();
              if (mounted) setState(() {});
            },
            icon: const Icon(Icons.logout),
            label: const Text('Sign out')),
      ]),
      Text('Node: ${admin.server}', style: t.bodySmall),
      const SizedBox(height: 12),
      // Part 5: setup from anywhere (status checklist, test alert, restart, settings and keys)
      Panel(padding: const EdgeInsets.symmetric(vertical: 2), onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => QuickActionsScreen(admin: admin))),
          child: const ListTile(leading: Icon(Icons.bolt_outlined), title: Text('Quick actions', style: TextStyle(fontWeight: FontWeight.w600)),
              subtitle: Text('Setup checklist, test alert, restart, settings and keys'), trailing: Icon(Icons.chevron_right))),
      const SizedBox(height: 12),
      // Part 3 #16/#17: the weekly router audit (admin only)
      Panel(padding: const EdgeInsets.symmetric(vertical: 2), onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => RouterChecklistScreen(admin: admin))),
          child: const ListTile(leading: Icon(Icons.router_outlined), title: Text('Router checks', style: TextStyle(fontWeight: FontWeight.w600)),
              subtitle: Text('Guest isolation, UPnP, remote admin, firmware, open ports'), trailing: Icon(Icons.chevron_right))),
      const SizedBox(height: 12),
      // Guardian 2: every waiting purchase in the household and each member's approval limits
      Panel(padding: const EdgeInsets.symmetric(vertical: 2), onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => HouseholdMoneyScreen(admin: admin))),
          child: const ListTile(leading: Icon(Icons.fact_check_outlined), title: Text('Approvals and limits', style: TextStyle(fontWeight: FontWeight.w600)),
              subtitle: Text("Purchases waiting across the household, and each member's thresholds"), trailing: Icon(Icons.chevron_right))),
      const SizedBox(height: 12),
      SegmentedButton<int>(
        segments: const [
          ButtonSegment(value: 0, label: Text('Log'), icon: Icon(Icons.list_alt)),
          ButtonSegment(value: 1, label: Text('Customize'), icon: Icon(Icons.tune)),
          ButtonSegment(value: 2, label: Text('Users'), icon: Icon(Icons.group)),
        ],
        selected: {section},
        onSelectionChanged: (s) => setState(() => section = s.first),
      ),
      const SizedBox(height: 12),
      if (section == 0) _LogSection(admin: admin, say: _say),
      if (section == 1) _CustomizeSection(admin: admin, say: _say),
      if (section == 2) _UsersSection(admin: admin, say: _say),
    ]);
  }
}

// ------------------------------------------------------------------ sign in
class _SignIn extends StatefulWidget {
  final AdminApi admin;
  final VoidCallback onDone;
  const _SignIn({required this.admin, required this.onDone});
  @override
  State<_SignIn> createState() => _SignInState();
}

class _SignInState extends State<_SignIn> {
  final _pw = TextEditingController();
  String? err;
  bool busy = false;

  Future<void> _go() async {
    setState(() {
      busy = true;
      err = null;
    });
    try {
      await widget.admin.signIn(_pw.text);
      _pw.clear();
      widget.onDone();
    } catch (e) {
      setState(() => err = e.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  void dispose() {
    _pw.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final node = widget.admin.api.primary.isNotEmpty ? widget.admin.api.primary : widget.admin.api.server;
    return ListView(padding: const EdgeInsets.fromLTRB(16, 16, 16, 32), children: [
      Text('Admin', style: t.headlineMedium?.copyWith(fontWeight: FontWeight.w800)),
      const SizedBox(height: 12),
      Panel(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('Sign in with the Security Center admin password to see the full detection log, customize blocking, '
            'and manage phones and the trusted circle.', style: t.bodyMedium),
        const SizedBox(height: 6),
        Text(node.isEmpty ? 'Link this phone first (Settings) so the app knows your node.' : 'Node: $node', style: t.bodySmall),
        const SizedBox(height: 12),
        TextField(controller: _pw, obscureText: true, autocorrect: false, enableSuggestions: false,
            decoration: const InputDecoration(labelText: 'Admin password'), onSubmitted: (_) => _go()),
        const SizedBox(height: 12),
        FilledButton(onPressed: busy || node.isEmpty ? null : _go, child: Text(busy ? 'Signing in…' : 'Sign in')),
        if (err != null) Padding(padding: const EdgeInsets.only(top: 10), child: Text(err!, style: const TextStyle(color: Risk.danger))),
        const SizedBox(height: 8),
        Text('Only the node\'s 7-day session is kept on this phone, never the password.', style: t.bodySmall),
      ])),
    ]);
  }
}

// ------------------------------------------------------------------ detection log
class _LogSection extends StatefulWidget {
  final AdminApi admin;
  final void Function(String) say;
  const _LogSection({required this.admin, required this.say});
  @override
  State<_LogSection> createState() => _LogSectionState();
}

class _LogSectionState extends State<_LogSection> {
  String? status;
  final _q = TextEditingController();
  List<dynamic> events = [];
  List<dynamic> shadow = [];
  Map<String, dynamic>? shadowSummary;
  bool busy = false;
  String? err;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    setState(() {
      busy = true;
      err = null;
    });
    try {
      final e = await widget.admin.events(status: status, q: _q.text.trim());
      events = (e['events'] as List?) ?? [];
      try {
        final s = await widget.admin.shadow();
        shadow = (s['rows'] as List?) ?? [];
        shadowSummary = s['summary'] as Map<String, dynamic>?;
      } catch (_) {
        shadow = [];
      }
    } catch (e) {
      err = e.toString();
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> _decide(Map<String, dynamic> ev, String what) async {
    try {
      if (what == 'deny') {
        await widget.admin.deny(ev['id'] as int);
      } else {
        await widget.admin.approve(ev['id'] as int, {'duration': what});
      }
      widget.say(what == 'deny' ? 'Kept blocked.' : (what == 'day' ? 'Allowed for a day.' : 'Allowed always.'));
      _load();
    } catch (e) {
      widget.say(e.toString());
    }
  }

  void _details(Map<String, dynamic> ev) {
    final reasons = (ev['reasons'] as List?)?.cast<dynamic>() ?? [];
    showDialog<void>(
        context: context,
        builder: (d) => AlertDialog(
              title: Text(ev['label']?.toString() ?? 'Event'),
              content: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(ev['domain']?.toString() ?? '(address kept private)', style: const TextStyle(fontWeight: FontWeight.w600)),
                const SizedBox(height: 6),
                Text('${ev['device'] ?? ''} · ${_ago(ev['ts'])} · score ${ev['score'] ?? ''} · ${ev['status'] ?? ''}'),
                if (reasons.isNotEmpty) const SizedBox(height: 8),
                for (final r in reasons) Text('• $r'),
              ]),
              actions: [
                if (ev['status'] == 'pending') ...[
                  TextButton(
                      onPressed: () {
                        Navigator.pop(d);
                        _decide(ev, 'deny');
                      },
                      child: const Text('Keep blocked')),
                  TextButton(
                      onPressed: () {
                        Navigator.pop(d);
                        _decide(ev, 'day');
                      },
                      child: const Text('Allow a day')),
                  FilledButton(
                      onPressed: () {
                        Navigator.pop(d);
                        _decide(ev, 'always');
                      },
                      child: const Text('Allow always')),
                ] else
                  TextButton(onPressed: () => Navigator.pop(d), child: const Text('Close')),
              ],
            ));
  }

  Future<void> _shadowVerdict(Map<String, dynamic> row, String v) async {
    try {
      await widget.admin.shadowVerdict(row['id'] as int, v);
      widget.say(v == 'correct' ? 'Marked as a correct block.' : 'Marked as fine (would be a false alarm).');
      _load();
    } catch (e) {
      widget.say(e.toString());
    }
  }

  @override
  void dispose() {
    _q.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    const filters = [null, 'pending', 'blocked', 'approved', 'denied'];
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Wrap(spacing: 6, children: [
        for (final f in filters)
          ChoiceChip(
              label: Text(f == null ? 'All' : f[0].toUpperCase() + f.substring(1)),
              selected: status == f,
              onSelected: (_) {
                setState(() => status = f);
                _load();
              }),
      ]),
      const SizedBox(height: 8),
      TextField(
          controller: _q,
          decoration: InputDecoration(
              labelText: 'Search address, device or category',
              suffixIcon: IconButton(icon: const Icon(Icons.search), onPressed: _load)),
          onSubmitted: (_) => _load()),
      const SizedBox(height: 8),
      if (busy) const LinearProgressIndicator(),
      if (err != null) Text(err!, style: const TextStyle(color: Risk.danger)),
      CourtsSection(admin: widget.admin, say: widget.say),
      SectionHeader('Detections (${events.length})'),
      if (events.isEmpty && !busy) Panel(child: Text('Nothing here yet.', style: t.bodyMedium)),
      for (final e in events.cast<Map<String, dynamic>>())
        Panel(
            padding: const EdgeInsets.symmetric(vertical: 2),
            onTap: () => _details(e),
            child: ListTile(
              title: Text(e['domain']?.toString() ?? (e['label']?.toString() ?? ''), style: const TextStyle(fontWeight: FontWeight.w600)),
              subtitle: Text('${e['label'] ?? ''} · ${e['device'] ?? ''} · ${_ago(e['ts'])}'),
              trailing: Pill('${e['status'] ?? ''} ${e['score'] ?? ''}', color: _statusColor(e['status']?.toString())),
            )),
      if (shadow.isNotEmpty) ...[
        SectionHeader('Shadow mode: would have blocked (${shadow.length})'),
        Panel(
            child: Text(
                'Shadow mode scores everything but blocks nothing. Confirm each one so Guardian learns before blocking is switched on.'
                '${shadowSummary != null ? '  Open: ${shadowSummary!['open'] ?? ''}' : ''}',
                style: t.bodySmall)),
        for (final r in shadow.cast<Map<String, dynamic>>())
          Panel(
              padding: const EdgeInsets.symmetric(vertical: 2),
              child: ListTile(
                title: Text(r['host']?.toString() ?? '', style: const TextStyle(fontWeight: FontWeight.w600)),
                subtitle: Text('would ${r['would'] ?? ''} · ${r['category'] ?? ''} · score ${r['score'] ?? ''} · ${_ago(r['ts'])}'
                    '${(r['verdict'] ?? 'open') != 'open' ? ' · ${r['verdict']}' : ''}'),
                trailing: (r['verdict'] ?? 'open') == 'open'
                    ? Row(mainAxisSize: MainAxisSize.min, children: [
                        IconButton(tooltip: 'Fine (false alarm)', icon: const Icon(Icons.check_circle_outline), onPressed: () => _shadowVerdict(r, 'fine')),
                        IconButton(tooltip: 'Correct (really bad)', icon: const Icon(Icons.gpp_bad_outlined), onPressed: () => _shadowVerdict(r, 'correct')),
                      ])
                    : null,
              )),
      ],
    ]);
  }
}

// ------------------------------------------------------------------ customize
class _CustomizeSection extends StatefulWidget {
  final AdminApi admin;
  final void Function(String) say;
  const _CustomizeSection({required this.admin, required this.say});
  @override
  State<_CustomizeSection> createState() => _CustomizeSectionState();
}

class _CustomizeSectionState extends State<_CustomizeSection> {
  List<dynamic> overrides = [];
  List<String> allowList = [], blockList = [];
  List<dynamic> categories = [];
  Map<String, dynamic> callers = {};
  final _domain = TextEditingController();
  String _action = 'allow';
  final _listAdd = TextEditingController();
  String _listName = 'block';
  final _num = TextEditingController();
  final _note = TextEditingController();
  String _callerCat = 'scam';
  bool busy = false;
  String? err;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    setState(() {
      busy = true;
      err = null;
    });
    try {
      overrides = await widget.admin.overrides();
      allowList = ((await widget.admin.list('allow'))['entries'] as List?)?.cast<String>() ?? [];
      blockList = ((await widget.admin.list('block'))['entries'] as List?)?.cast<String>() ?? [];
      categories = ((await widget.admin.categories())['categories'] as List?) ?? [];
      callers = await widget.admin.callers();
    } catch (e) {
      err = e.toString();
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> _run(Future<void> Function() f, String ok) async {
    try {
      await f();
      widget.say(ok);
      _load();
    } catch (e) {
      widget.say(e.toString());
    }
  }

  @override
  void dispose() {
    _domain.dispose();
    _listAdd.dispose();
    _num.dispose();
    _note.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final callerCats = ((callers['categories'] as List?)?.cast<String>() ?? const ['scam', 'spam', 'robocall', 'safe', 'unknown']);
    final list = _listName == 'allow' ? allowList : blockList;
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      if (busy) const LinearProgressIndicator(),
      if (err != null) Text(err!, style: const TextStyle(color: Risk.danger)),

      const SectionHeader('Overrides (household-wide, win over everything)'),
      Panel(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        TextField(controller: _domain, autocorrect: false, decoration: const InputDecoration(labelText: 'Web address, like example.com')),
        const SizedBox(height: 8),
        Row(children: [
          Expanded(
              child: SegmentedButton<String>(
                  segments: const [ButtonSegment(value: 'allow', label: Text('Allow')), ButtonSegment(value: 'block', label: Text('Block'))],
                  selected: {_action},
                  onSelectionChanged: (s) => setState(() => _action = s.first))),
          const SizedBox(width: 8),
          FilledButton(
              onPressed: () {
                final d = _domain.text.trim();
                if (d.isEmpty) return;
                _run(() => widget.admin.addOverride(d, _action), '$d: $_action');
                _domain.clear();
              },
              child: const Text('Add')),
        ]),
        const SizedBox(height: 8),
        for (final o in overrides.cast<Map<String, dynamic>>())
          ListTile(
            dense: true,
            contentPadding: EdgeInsets.zero,
            title: Text(o['domain']?.toString() ?? ''),
            subtitle: Text('${o['action']} · ${o['device_name'] ?? 'whole household'}${o['expires_at'] != null ? ' · expires' : ''}'),
            trailing: IconButton(
                icon: const Icon(Icons.delete_outline),
                onPressed: () => _run(() => widget.admin.deleteOverride(o['id'] as int), 'Override removed')),
          ),
      ])),

      const SectionHeader('Custom lists (feed layer)'),
      Panel(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        SegmentedButton<String>(
            segments: const [ButtonSegment(value: 'block', label: Text('Block list')), ButtonSegment(value: 'allow', label: Text('Allow list'))],
            selected: {_listName},
            onSelectionChanged: (s) => setState(() => _listName = s.first)),
        const SizedBox(height: 8),
        Row(children: [
          Expanded(child: TextField(controller: _listAdd, autocorrect: false, decoration: const InputDecoration(labelText: 'Domain to add'))),
          const SizedBox(width: 8),
          FilledButton(
              onPressed: () {
                final d = _listAdd.text.trim();
                if (d.isEmpty) return;
                _run(() => widget.admin.editList(_listName, add: [d]), 'Added $d');
                _listAdd.clear();
              },
              child: const Text('Add')),
        ]),
        const SizedBox(height: 8),
        if (list.isEmpty) Text('Empty.', style: t.bodySmall),
        Wrap(spacing: 6, runSpacing: 6, children: [
          for (final d in list)
            InputChip(label: Text(d), onDeleted: () => _run(() => widget.admin.editList(_listName, remove: [d]), 'Removed $d')),
        ]),
      ])),

      const SectionHeader('Block categories (whole household)'),
      Panel(
          padding: const EdgeInsets.symmetric(vertical: 4),
          child: Column(children: [
            for (final c in categories.cast<Map<String, dynamic>>())
              SwitchListTile(
                title: Text(c['label']?.toString() ?? c['key'].toString()),
                subtitle: Text('${c['entries'] ?? 0} entries · ${c['blocked_7d'] ?? 0} blocked this week${c['error'] != null && c['error'].toString().isNotEmpty ? ' · ${c['error']}' : ''}'),
                value: c['enabled'] == true,
                onChanged: (v) => _run(() => widget.admin.toggleCategory(c['key'].toString(), v), '${c['label']}: ${v ? 'on' : 'off'}'),
              ),
          ])),

      const SectionHeader('Caller overrides'),
      Panel(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        TextField(controller: _num, keyboardType: TextInputType.phone, decoration: const InputDecoration(labelText: 'Phone number')),
        const SizedBox(height: 8),
        DropdownButtonFormField<String>(
            initialValue: callerCats.contains(_callerCat) ? _callerCat : callerCats.first,
            decoration: const InputDecoration(labelText: 'Mark as'),
            items: [for (final c in callerCats) DropdownMenuItem(value: c, child: Text(c))],
            onChanged: (v) => setState(() => _callerCat = v ?? _callerCat)),
        const SizedBox(height: 8),
        TextField(controller: _note, decoration: const InputDecoration(labelText: 'Note (optional)')),
        const SizedBox(height: 8),
        FilledButton(
            onPressed: () {
              final n = _num.text.trim();
              if (n.isEmpty) return;
              _run(() => widget.admin.callerOverride(n, _callerCat, _note.text.trim()), 'Number marked $_callerCat');
              _num.clear();
              _note.clear();
            },
            child: const Text('Save override')),
        const SizedBox(height: 8),
        for (final o in ((callers['overrides'] as List?) ?? []).cast<Map<String, dynamic>>())
          ListTile(
            dense: true,
            contentPadding: EdgeInsets.zero,
            title: Text('${o['category']}${(o['note'] ?? '').toString().isNotEmpty ? ' · ${o['note']}' : ''}'),
            subtitle: Text('number ${(o['nhash'] ?? '').toString().substring(0, 10)}… · ${_ago(o['created_at'])}'),
            trailing: IconButton(
                icon: const Icon(Icons.delete_outline),
                onPressed: () => _run(() => widget.admin.deleteCallerOverride(o['nhash'].toString()), 'Override removed')),
          ),
        Text('Numbers are stored only as hashes; the list shows the mark, not the number.', style: t.bodySmall),
      ])),
    ]);
  }
}

// ------------------------------------------------------------------ users
class _UsersSection extends StatefulWidget {
  final AdminApi admin;
  final void Function(String) say;
  const _UsersSection({required this.admin, required this.say});
  @override
  State<_UsersSection> createState() => _UsersSectionState();
}

class _UsersSectionState extends State<_UsersSection> {
  List<dynamic> tokens = [];
  Map<String, dynamic> circle = {};
  bool busy = false;
  String? err;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    setState(() {
      busy = true;
      err = null;
    });
    try {
      tokens = await widget.admin.tokens();
      circle = await widget.admin.circle();
    } catch (e) {
      err = e.toString();
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> _run(Future<void> Function() f, String ok) async {
    try {
      await f();
      widget.say(ok);
      _load();
    } catch (e) {
      widget.say(e.toString());
    }
  }

  Future<void> _linkPhone() async {
    final name = await _prompt(context, 'Link a new phone', 'Whose phone? (e.g. Mom)');
    if (name == null || name.isEmpty || !mounted) return;
    try {
      final r = await widget.admin.mintToken(name, 'phone');
      if (!mounted) return;
      await _showCode(context, 'Link code for $name', r['token'].toString(),
          'Enter this in Security Center on their phone (Settings → Link). It is shown once; make a new one if lost.');
      _load();
    } catch (e) {
      widget.say(e.toString());
    }
  }

  Future<void> _invite() async {
    final name = await _prompt(context, 'Invite to the trusted circle', 'Their name');
    if (name == null || name.isEmpty || !mounted) return;
    try {
      final r = await widget.admin.invite(name);
      if (!mounted) return;
      await _showCode(context, 'Invite code for $name', r['code'].toString(),
          'They enter it in Security Center ("Join with invite"). Single use, expires in a day.');
      _load();
    } catch (e) {
      widget.say(e.toString());
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final members = ((circle['members'] as List?) ?? []).cast<Map<String, dynamic>>();
    final pendingInvites = circle['pending_invites'] ?? 0;
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      if (busy) const LinearProgressIndicator(),
      if (err != null) Text(err!, style: const TextStyle(color: Risk.danger)),

      SectionHeader('Linked phones and devices (${tokens.length})'),
      Panel(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        FilledButton.icon(onPressed: _linkPhone, icon: const Icon(Icons.add_link), label: const Text('Link a new phone')),
        const SizedBox(height: 6),
        for (final d in tokens.cast<Map<String, dynamic>>())
          ListTile(
            dense: true,
            contentPadding: EdgeInsets.zero,
            leading: Icon(switch (d['kind']) { 'phone' => Icons.smartphone, 'extension' => Icons.extension, _ => Icons.memory }),
            title: Text(d['name']?.toString() ?? ''),
            subtitle: Text('${d['kind']} · linked ${_ago(d['created_at'])} · last seen ${_ago(d['last_seen'])}'),
            trailing: IconButton(
                tooltip: 'Revoke',
                icon: const Icon(Icons.link_off),
                onPressed: () async {
                  final ok = await showDialog<bool>(
                      context: context,
                      builder: (x) => AlertDialog(
                            title: Text('Unlink ${d['name']}?'),
                            content: const Text('That device loses access immediately. It can be linked again with a new code.'),
                            actions: [
                              TextButton(onPressed: () => Navigator.pop(x, false), child: const Text('Cancel')),
                              FilledButton(onPressed: () => Navigator.pop(x, true), child: const Text('Unlink')),
                            ],
                          ));
                  if (ok == true) _run(() => widget.admin.revokeToken(d['id'] as int), 'Unlinked ${d['name']}');
                }),
          ),
      ])),

      SectionHeader('Trusted circle (${members.length} · $pendingInvites invite${pendingInvites == 1 ? '' : 's'} pending)'),
      Panel(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        FilledButton.icon(onPressed: _invite, icon: const Icon(Icons.person_add_alt), label: const Text('Invite someone')),
        const SizedBox(height: 6),
        for (final m in members)
          ListTile(
            dense: true,
            contentPadding: EdgeInsets.zero,
            title: Text(m['name']?.toString() ?? ''),
            subtitle: Text('last seen ${_ago(m['last_seen'])}'),
            trailing: Row(mainAxisSize: MainAxisSize.min, children: [
              DropdownButton<String>(
                  value: (m['role'] == 'verifier') ? 'verifier' : 'owner',
                  items: const [
                    DropdownMenuItem(value: 'owner', child: Text('protected')),
                    DropdownMenuItem(value: 'verifier', child: Text('verifier')),
                  ],
                  onChanged: (v) {
                    if (v != null && v != m['role']) _run(() => widget.admin.setRole(m['id'] as int, v), '${m['name']} is now $v');
                  }),
              IconButton(
                  tooltip: 'Remove from circle',
                  icon: const Icon(Icons.person_remove_outlined),
                  onPressed: () => _run(() => widget.admin.removeMember(m['id'] as int), 'Removed ${m['name']}')),
            ]),
          ),
        Text('"Protected" phones are the people being looked after; "verifiers" answer their "is this safe?" questions and decide held pages.',
            style: t.bodySmall),
      ])),
    ]);
  }
}
