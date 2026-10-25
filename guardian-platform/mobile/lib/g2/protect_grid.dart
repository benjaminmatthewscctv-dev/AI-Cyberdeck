// Guardian 2 — Protect: every existing protection as a tile with a status dot (green on, amber needs a look, red
// act now, grey unknown). Each tile opens the screen that already exists for it.
import 'package:flutter/material.dart';
import '../api.dart';
import '../caller_id.dart';
import '../docs_screens.dart';
import '../messages.dart';
import '../phone_guard.dart';
import '../photo_check.dart';
import 'exposure.dart';
import 'home_tunnel.dart';
import 'identity.dart';
import 'levels.dart';
import 'models.dart';
import 'ui.dart';

class ProtectStatus {
  String? accounts; bool? armed, safeword, callsOn, installGuard; int computersAlert = 0, devicesRed = 0, devicesAmber = 0;
  /// Part 6: home protection when away, as the phone sees it (null = not known).
  TunnelState? tunnel;
  /// Part 7: My exposure (null = not known).
  ExposureView? exposure;
  /// Part 8: Identity Shield (null = not known).
  IdentityView? identity;
  /// Part 8B: lookalike sites blocked at home, and Email Trail (null = not known).
  int? lookalikesBlocked; bool? trailConfigured; int? trailAliases;
}

class ProtectGrid extends StatefulWidget {
  final Api api; final MessageStore messages; final CallerId? callerId; final void Function(String route) open;
  /// Tests hand in a status instead of asking the node and the phone.
  final ProtectStatus? status;
  const ProtectGrid({super.key, required this.api, required this.messages, required this.open, this.callerId, this.status});
  @override
  State<ProtectGrid> createState() => _ProtectGridState();
}

class _ProtectGridState extends State<ProtectGrid> {
  late ProtectStatus s = widget.status ?? ProtectStatus();
  @override
  void initState() { super.initState(); if (widget.status == null) _load(); }

  Future<void> _load() async {
    final n = ProtectStatus();
    final api = widget.api;
    Future<void> tryIt(Future<void> Function() f) async { try { await f(); } catch (_) {} }
    await Future.wait([
      tryIt(() async { if (widget.callerId != null) n.callsOn = await widget.callerId!.enabled; }),
      tryIt(() async => n.installGuard = await PhoneGuard.installGuardOn()),
      tryIt(() async => n.tunnel = await HomeTunnel.status()),
      if (api.linked) ...[
        tryIt(() async => n.accounts = str((await api.accountHealth())['status'])),
        tryIt(() async => n.exposure = ExposureView.fromMap(await api.exposure())),
        tryIt(() async => n.identity = IdentityView.fromMap(await api.identitySummary())),
        tryIt(() async => n.lookalikesBlocked = maps((await api.scamwatchLookalikes())['lookalikes']).where((l) => str(l['status']) == 'blocked').length),
        tryIt(() async { final t = await api.trailStatus(); n.trailConfigured = t['configured'] == true; n.trailAliases = numOf(t['aliases'])?.toInt(); }),
        tryIt(() async { final r = await api.payStatus(); n.armed = r['armed_until'] != null; }),
        tryIt(() async => n.safeword = (await api.safewordStatus())['set'] == true),
        tryIt(() async => n.computersAlert = maps((await api.computers())['computers']).where((c) => (numOf(c['score']) ?? 0) >= 70 && c['cleared'] != true).length),
        tryIt(() async {
          final d = maps((await api.devices())['devices']);
          n.devicesRed = d.where((x) => str(x['light']) == 'red').length; n.devicesAmber = d.where((x) => str(x['light']) == 'amber').length;
        }),
      ],
    ]);
    if (mounted) setState(() => s = n);
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final ok = Level.auto.accent, look = Level.confirm.accent, act = Level.block.accent;
    final m = widget.messages;
    final tiles = <Widget>[
      _Tile(Icons.phone_in_talk_outlined, 'Calls', s.callsOn == null ? 'Scam call warnings' : s.callsOn! ? 'Screening is on' : 'Screening is off',
          s.callsOn == null ? null : s.callsOn! ? ok : look, () => widget.open('protect.calls')),
      _Tile(Icons.mark_chat_read_outlined, 'Messages', m.recent > 0 ? '${m.recent} flagged this week' : m.enabled ? 'Checking ${m.watching} apps' : 'Not checking yet',
          m.recent > 0 ? look : m.enabled ? ok : look, () => widget.open('protect.messages')),
      _Tile(Icons.link, 'Check a link', 'Paste or share anything', ok, () => widget.open('protect.check')),
      _Tile(Icons.photo_camera_outlined, 'Photo check', 'A text, email or letter', ok, () => widget.open('protect.photo')),
      _Tile(Icons.mail_outline, 'Letters & bills', 'Scan, payees, checks', ok, () => widget.open('protect.letters')),
      _Tile(Icons.computer_outlined, 'Computers', s.computersAlert > 0 ? 'Remote control seen' : 'Watching family PCs',
          s.computersAlert > 0 ? act : widget.api.linked ? ok : null, () => widget.open('protect.computers')),
      _Tile(Icons.devices_other_outlined, 'Home devices', s.devicesRed > 0 ? '${s.devicesRed} need attention' : s.devicesAmber > 0 ? '${s.devicesAmber} to tidy up' : 'TVs, cameras, speakers',
          s.devicesRed > 0 ? act : s.devicesAmber > 0 ? look : widget.api.linked ? ok : null, () => widget.open('protect.devices')),
      _Tile(Icons.vpn_lock_outlined, 'Away from home', switch (s.tunnel) {
            final v? when v.enabled => v.line, final v? when v.enrolled => 'Off', _ => 'Home protection when away' },
          switch (s.tunnel) { final v? when v.enabled => v.paused != null ? look : ok, final v? when v.enrolled => look, _ => null },
          () => widget.open('protect.tunnel')),
      _Tile(Icons.manage_accounts_outlined, 'Accounts', switch (s.accounts) { 'red' => 'Act now', 'amber' => 'A few steps left', 'green' => 'All set', _ => 'SIM swap and breaches' },
          switch (s.accounts) { 'red' => act, 'amber' => look, 'green' => ok, _ => null }, () => widget.open('protect.accounts')),
      _Tile(Icons.person_search_outlined, 'My exposure', switch (s.exposure) {
            final v? when v.openCount > 0 => '${v.openCount} to fix', final v? when v.identifiers.isNotEmpty => 'Nothing open', _ => "What's out there about you" },
          switch (s.exposure) { final v? when v.openCount > 0 => v.anyHigh ? act : look, final v? when v.identifiers.isNotEmpty => ok, _ => null },
          () => widget.open('protect.exposure')),
      _Tile(Icons.verified_user_outlined, 'Identity Shield', switch (s.identity) { final v? when v.score != null => 'Score ${v.score} · ${v.words}', _ => 'Really you, really them' },
          switch (s.identity) { final v? when v.score != null => v.level.accent, _ => null }, () => widget.open('identity')),
      _Tile(Icons.content_copy_outlined, 'Lookalikes blocked', switch (s.lookalikesBlocked) { null => 'Fake copies of your sites', 0 => 'None found', final n => '$n blocked at home' },
          s.lookalikesBlocked == null ? null : ok, () => widget.open('identity.lookalikes')),
      _Tile(Icons.mark_email_unread_outlined, 'Who has my email', switch (s.trailConfigured) {
            false => 'Not set up yet', true when (s.trailAliases ?? 0) > 0 => '${s.trailAliases} address${s.trailAliases == 1 ? '' : 'es'} watched', _ => 'One address per site' },
          s.trailConfigured == null ? null : s.trailConfigured! ? ok : look, () => widget.open('trail')),
      _Tile(Icons.install_mobile_outlined, 'New apps', s.installGuard == false ? 'Not checked' : 'Checked when installed',
          s.installGuard == null ? null : s.installGuard! ? ok : look, () => widget.open('settings')),
      _Tile(Icons.front_hand_outlined, 'Before you pay', s.armed == true ? 'Payments paused' : 'Three quick questions', s.armed == true ? look : ok, () => widget.open('protect.tools')),
      _Tile(Icons.key_outlined, 'Family safe word', s.safeword == null ? 'Is it really family?' : s.safeword! ? 'Set' : 'Not set yet',
          s.safeword == null ? null : s.safeword! ? ok : look, () => widget.open('protect.tools')),
      _Tile(Icons.account_balance_outlined, 'Bank alerts', 'Money leaving, crypto ATMs', m.enabled ? ok : look, () => widget.open('protect.money')),
      _Tile(Icons.voicemail_outlined, 'Voicemail', 'Share one to check it', null, () => widget.open('protect.voicemail')),
      _Tile(Icons.hearing, 'Listen to a call', 'On-phone, nothing recorded', null, () => widget.open('protect.listen')),
      _Tile(Icons.healing_outlined, 'I got scammed', 'Steps, most urgent first', null, () => widget.open('protect.tools')),
    ];
    return SafeArea(child: PageBody(onRefresh: _load, children: [
      const PageHeader('Protect', subtitle: 'Everything Guardian watches, at a glance'),
      const SizedBox(height: Gap.s),
      Wrap(spacing: Gap.l, runSpacing: Gap.xs, children: [
        _Legend(ok, 'On'), _Legend(look, 'Needs a look'), _Legend(act, 'Act now'), _Legend(cs.outline, 'Not known'),
      ]),
      const SizedBox(height: Gap.l),
      TileGrid(min: 168, children: tiles),
    ]));
  }
}

class _Legend extends StatelessWidget {
  final Color c; final String label;
  const _Legend(this.c, this.label);
  @override
  Widget build(BuildContext context) => Row(mainAxisSize: MainAxisSize.min, children: [StatusDot(c, size: 9), const SizedBox(width: 6),
      Text(label, style: Theme.of(context).textTheme.labelMedium?.copyWith(color: Theme.of(context).colorScheme.onSurfaceVariant))]);
}

class _Tile extends StatelessWidget {
  final IconData icon; final String title, sub; final Color? dot; final VoidCallback onTap;
  const _Tile(this.icon, this.title, this.sub, this.dot, this.onTap);
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return Semantics(button: true, label: '$title. $sub', child: G2Card(onTap: onTap, padding: const EdgeInsets.all(Gap.l), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(crossAxisAlignment: CrossAxisAlignment.start, children: [IconTile(icon, color: cs.primary, size: 42), const Spacer(), StatusDot(dot, size: 11)]),
      const SizedBox(height: Gap.m),
      Text(title, style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800), maxLines: 1, overflow: TextOverflow.ellipsis),
      const SizedBox(height: 2),
      Text(sub, style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant), maxLines: 2, overflow: TextOverflow.ellipsis),
    ])));
  }
}

/// Letters & bills: scan one, the known payees, the checks you mailed.
Future<void> showLettersSheet(BuildContext context, Api api) => showModalBottomSheet(context: context, showDragHandle: true, builder: (c) => SafeArea(child: Padding(
  padding: const EdgeInsets.fromLTRB(Gap.l, 0, Gap.l, Gap.l), child: Column(mainAxisSize: MainAxisSize.min, children: [
    ListTile(leading: const Icon(Icons.document_scanner_outlined), title: const Text('Scan a letter or bill', style: TextStyle(fontWeight: FontWeight.w700)),
        subtitle: const Text('The reader checks the phone numbers, the agency and how it asks to be paid'),
        onTap: () async {
          Navigator.pop(c);
          final bytes = await pickPhoto(context, title: 'Scan a letter or bill');
          if (bytes != null && context.mounted) push(context, ImageCheckScreen(api: api, bytes: bytes, kind: 'letter'));
        }),
    ListTile(leading: const Icon(Icons.people_outline), title: const Text('Known payees', style: TextStyle(fontWeight: FontWeight.w700)),
        subtitle: const Text('Who you really pay, so a changed account number stands out'), onTap: () { Navigator.pop(c); push(context, PayeesScreen(api: api)); }),
    ListTile(leading: const Icon(Icons.receipt_long_outlined), title: const Text('Checks I mailed', style: TextStyle(fontWeight: FontWeight.w700)),
        subtitle: const Text('Catch a washed or altered check when it clears'), onTap: () { Navigator.pop(c); push(context, ChecksScreen(api: api)); }),
  ]))));
