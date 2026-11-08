// Guardian 2 — Protect: every existing protection as a tile with a status dot and status badge (ON, CHECK, ALERT, TOOL).
// Interactive category filter chips let the user focus on Calls & Texts, Home & VPN, Identity, Scam Tools, or Money Safety.
import 'package:flutter/material.dart';
import '../api.dart';
import '../caller_id.dart';
import '../docs_screens.dart';
import '../messages.dart';
import '../phone_guard.dart';
import '../photo_check.dart';
import 'ambient_pulse_shield.dart';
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
  /// Every question to Guardian at home went unanswered (the PC is off or out of reach).
  bool offline = false;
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
  static ProtectStatus? _cached;
  late ProtectStatus s = widget.status ?? _cached ?? ProtectStatus();
  String _filter = 'All';

  @override
  void initState() {
    super.initState();
    if (widget.status == null) _load();
  }

  Future<void> _load() async {
    final n = ProtectStatus();
    final api = widget.api;
    var asked = 0, unanswered = 0;
    Future<void> tryIt(Future<void> Function() f) async { try { await f(); } catch (_) {} }
    Future<void> askNode(Future<void> Function() f) async {
      asked++;
      try { await f(); } catch (e) { if (isOffline(e)) unanswered++; }
    }
    await Future.wait([
      tryIt(() async { if (widget.callerId != null) n.callsOn = await widget.callerId!.enabled; }),
      tryIt(() async => n.installGuard = await PhoneGuard.installGuardOn()),
      tryIt(() async => n.tunnel = await HomeTunnel.status()),
      if (api.linked) ...[
        askNode(() async => n.accounts = str((await api.accountHealth())['status'])),
        askNode(() async => n.exposure = ExposureView.fromMap(await api.exposure())),
        askNode(() async => n.identity = IdentityView.fromMap(await api.identitySummary())),
        askNode(() async => n.lookalikesBlocked = maps((await api.scamwatchLookalikes())['lookalikes']).where((l) => str(l['status']) == 'blocked').length),
        askNode(() async { final t = await api.trailStatus(); n.trailConfigured = t['configured'] == true; n.trailAliases = numOf(t['aliases'])?.toInt(); }),
        askNode(() async { final r = await api.payStatus(); n.armed = r['armed_until'] != null; }),
        askNode(() async => n.safeword = (await api.safewordStatus())['set'] == true),
        askNode(() async => n.computersAlert = maps((await api.computers())['computers']).where((c) => (numOf(c['score']) ?? 0) >= 70 && c['cleared'] != true).length),
        askNode(() async {
          final d = maps((await api.devices())['devices']);
          n.devicesRed = d.where((x) => str(x['light']) == 'red').length; n.devicesAmber = d.where((x) => str(x['light']) == 'amber').length;
        }),
      ],
    ]);
    n.offline = asked > 0 && unanswered == asked;
    _cached = n;
    if (mounted) setState(() => s = n);
  }

  static const _categories = ['All', 'Calls & Texts', 'Home & VPN', 'Identity', 'Scam Tools', 'Money Safety'];

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final t = Theme.of(context).textTheme;
    final ok = Level.auto.accent, look = Level.confirm.accent, act = Level.block.accent;
    final m = widget.messages;
    final allTiles = <({String cat, _Tile tile})>[
      (cat: 'Calls & Texts', tile: _Tile(Icons.phone_in_talk_outlined, 'Calls', s.callsOn == null ? 'Scam call warnings' : s.callsOn! ? 'Screening is on' : 'Screening is off',
          s.callsOn == null ? null : s.callsOn! ? ok : look, () => widget.open('protect.calls'))),
      (cat: 'Calls & Texts', tile: _Tile(Icons.mark_chat_read_outlined, 'Messages', m.recent > 0 ? '${m.recent} flagged this week' : m.enabled ? 'Checking ${m.watching} apps' : 'Not checking yet',
          m.recent > 0 ? look : m.enabled ? ok : look, () => widget.open('protect.messages'))),
      (cat: 'Home & VPN', tile: _Tile(Icons.vpn_lock_outlined, 'Away from home', switch (s.tunnel) {
            final v? when v.enabled => v.line, final v? when v.enrolled => 'Off', _ => 'Home protection when away' },
          switch (s.tunnel) { final v? when v.enabled => v.paused != null ? look : ok, final v? when v.enrolled => look, _ => null },
          () => widget.open('protect.tunnel'))),
      (cat: 'Scam Tools', tile: _Tile(Icons.link, 'Check a link', 'Paste or share anything', ok, () => widget.open('protect.check'))),
      (cat: 'Scam Tools', tile: _Tile(Icons.photo_camera_outlined, 'Photo check', 'A text, email or letter', ok, () => widget.open('protect.photo'))),
      (cat: 'Scam Tools', tile: _Tile(Icons.mail_outline, 'Letters & bills', 'Scan, payees, checks', ok, () => widget.open('protect.letters'))),
      (cat: 'Home & VPN', tile: _Tile(Icons.computer_outlined, 'Computers', s.computersAlert > 0 ? 'Remote control seen' : 'Watching family PCs',
          s.computersAlert > 0 ? act : widget.api.linked ? ok : null, () => widget.open('protect.computers'))),
      (cat: 'Home & VPN', tile: _Tile(Icons.devices_other_outlined, 'Home devices', s.devicesRed > 0 ? '${s.devicesRed} need attention' : s.devicesAmber > 0 ? '${s.devicesAmber} to tidy up' : 'TVs, cameras, speakers',
          s.devicesRed > 0 ? act : s.devicesAmber > 0 ? look : widget.api.linked ? ok : null, () => widget.open('protect.devices'))),
      (cat: 'Identity', tile: _Tile(Icons.manage_accounts_outlined, 'Accounts', switch (s.accounts) { 'red' => 'Act now', 'amber' => 'A few steps left', 'green' => 'All set', _ => 'SIM swap and breaches' },
          switch (s.accounts) { 'red' => act, 'amber' => look, 'green' => ok, _ => null }, () => widget.open('protect.accounts'))),
      (cat: 'Identity', tile: _Tile(Icons.person_search_outlined, 'My exposure', switch (s.exposure) {
            final v? when v.openCount > 0 => '${v.openCount} to fix', final v? when v.identifiers.isNotEmpty => 'Nothing open', _ => "What's out there about you" },
          switch (s.exposure) { final v? when v.openCount > 0 => v.anyHigh ? act : look, final v? when v.identifiers.isNotEmpty => ok, _ => null },
          () => widget.open('protect.exposure'))),
      (cat: 'Identity', tile: _Tile(Icons.verified_user_outlined, 'Identity Shield', switch (s.identity) { final v? when v.score != null => 'Score ${v.score} · ${v.words}', _ => 'Really you, really them' },
          switch (s.identity) { final v? when v.score != null => v.level.accent, _ => null }, () => widget.open('identity'))),
      (cat: 'Identity', tile: _Tile(Icons.content_copy_outlined, 'Lookalikes blocked', switch (s.lookalikesBlocked) { null => 'Fake copies of your sites', 0 => 'None found', final n => '$n blocked at home' },
          s.lookalikesBlocked == null ? null : ok, () => widget.open('identity.lookalikes'))),
      (cat: 'Identity', tile: _Tile(Icons.mark_email_unread_outlined, 'Who has my email', switch (s.trailConfigured) {
            false => 'Not set up yet', true when (s.trailAliases ?? 0) > 0 => '${s.trailAliases} address${s.trailAliases == 1 ? '' : 'es'} watched', _ => 'One address per site' },
          s.trailConfigured == null ? null : s.trailConfigured! ? ok : look, () => widget.open('trail'))),
      (cat: 'Home & VPN', tile: _Tile(Icons.install_mobile_outlined, 'New apps', s.installGuard == false ? 'Not checked' : 'Checked when installed',
          s.installGuard == null ? null : s.installGuard! ? ok : look, () => widget.open('settings'))),
      (cat: 'Money Safety', tile: _Tile(Icons.front_hand_outlined, 'Before you pay', s.armed == true ? 'Payments paused' : 'Three quick questions', s.armed == true ? look : ok, () => widget.open('protect.tools'))),
      (cat: 'Money Safety', tile: _Tile(Icons.key_outlined, 'Family safe word', s.safeword == null ? 'Is it really family?' : s.safeword! ? 'Set' : 'Not set yet',
          s.safeword == null ? null : s.safeword! ? ok : look, () => widget.open('protect.tools'))),
      (cat: 'Money Safety', tile: _Tile(Icons.account_balance_outlined, 'Bank alerts', 'Money leaving, crypto ATMs', m.enabled ? ok : look, () => widget.open('protect.money'))),
      (cat: 'Calls & Texts', tile: _Tile(Icons.voicemail_outlined, 'Voicemail', 'Share one to check it', null, () => widget.open('protect.voicemail'))),
      (cat: 'Calls & Texts', tile: _Tile(Icons.hearing, 'Listen to a call', 'On-phone, nothing recorded', null, () => widget.open('protect.listen'))),
      (cat: 'Money Safety', tile: _Tile(Icons.healing_outlined, 'I got scammed', 'Steps, most urgent first', null, () => widget.open('protect.tools'))),
    ];
    final tiles = [
      for (final item in allTiles)
        if (_filter == 'All' || item.cat == _filter) item.tile,
    ];
    final actNow = allTiles.where((x) => x.tile.dot == act).toList(), toLook = allTiles.where((x) => x.tile.dot == look).toList();
    final (ShieldState state, String title, String detail) = !widget.api.linked
        ? (ShieldState.attention, "This phone isn't linked to Guardian at home", 'Protections on this phone work. Link it to see everything here.')
        : s.offline ? (ShieldState.offline, kOfflineLine, 'Protection on this phone keeps working. Pull down to try again.')
        : actNow.isNotEmpty ? (ShieldState.danger, actNow.length == 1 ? '${actNow.first.tile.title} needs you now' : '${actNow.length} things need you now',
            'Tap the red tiles below, most urgent first.')
        : toLook.isNotEmpty ? (ShieldState.attention, 'Guardian is watching', '${toLook.length} thing${toLook.length == 1 ? '' : 's'} to look at when you have a minute.')
        : (ShieldState.calm, 'Guardian is watching', 'Nothing needs you right now.');
    return SafeArea(child: PageBody(onRefresh: _load, children: [
      const PageHeader('Protect', subtitle: 'Everything Guardian watches, at a glance'),
      const SizedBox(height: Gap.m),
      AmbientPulseShield(state: state, title: title, detail: detail, onTap: !widget.api.linked ? () => widget.open('settings') : s.offline ? _load : null),
      const SizedBox(height: Gap.m),
      Wrap(spacing: Gap.l, runSpacing: Gap.xs, children: [
        _Legend(ok, 'On'), _Legend(look, 'Needs a look'), _Legend(act, 'Act now'), _Legend(cs.outline, 'Not known'),
      ]),
      const SizedBox(height: Gap.m),
      SingleChildScrollView(
        scrollDirection: Axis.horizontal,
        child: Row(children: [
          for (final cat in _categories)
            Padding(
              padding: const EdgeInsets.only(right: 8),
              child: ChoiceChip(
                label: Text(cat),
                selected: _filter == cat,
                showCheckmark: false,
                labelStyle: t.labelMedium?.copyWith(
                  fontWeight: FontWeight.w700,
                  color: _filter == cat ? cs.onPrimary : cs.onSurfaceVariant,
                ),
                selectedColor: cs.primary,
                backgroundColor: cs.surfaceContainerLow,
                side: BorderSide(color: _filter == cat ? cs.primary : cs.outlineVariant),
                shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(999)),
                onSelected: (_) => setState(() => _filter = cat),
              ),
            ),
        ]),
      ),
      const SizedBox(height: Gap.m),
      TileGrid(min: 168, children: tiles),
    ]));
  }
}

class _Legend extends StatelessWidget {
  final Color c; final String label;
  const _Legend(this.c, this.label);
  @override
  Widget build(BuildContext context) => Row(mainAxisSize: MainAxisSize.min, children: [StatusDot(c, size: 9), const SizedBox(width: 6),
      Text(label, style: Theme.of(context).textTheme.labelMedium?.copyWith(color: Theme.of(context).colorScheme.onSurfaceVariant, fontWeight: FontWeight.w600))]);
}

class _Tile extends StatelessWidget {
  final IconData icon; final String title, sub; final Color? dot; final VoidCallback onTap;
  const _Tile(this.icon, this.title, this.sub, this.dot, this.onTap);
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final ok = Level.auto.accent, look = Level.confirm.accent, act = Level.block.accent;
    final badgeText = dot == ok ? 'ON' : dot == look ? 'CHECK' : dot == act ? 'ALERT' : 'TOOL';
    final badgeColor = dot ?? cs.onSurfaceVariant;
    final iconColor = dot == act ? act : dot == look ? look : cs.primary;
    return Semantics(
      button: true,
      label: '$title. $sub',
      child: G2Card(
        onTap: onTap,
        padding: const EdgeInsets.all(Gap.l),
        border: dot == act ? act.withValues(alpha: .55) : dot == look ? look.withValues(alpha: .40) : null,
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(crossAxisAlignment: CrossAxisAlignment.center, children: [
            IconTile(icon, color: iconColor, size: 42),
            const Spacer(),
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
              decoration: BoxDecoration(
                color: badgeColor.withValues(alpha: .12),
                borderRadius: BorderRadius.circular(999),
                border: Border.all(color: badgeColor.withValues(alpha: .28)),
              ),
              child: Row(mainAxisSize: MainAxisSize.min, children: [
                StatusDot(dot, size: 8),
                const SizedBox(width: 5),
                Text(
                  badgeText,
                  style: t.labelSmall?.copyWith(
                    color: dot ?? cs.onSurfaceVariant,
                    fontWeight: FontWeight.w800,
                    fontSize: 10,
                    letterSpacing: .5,
                  ),
                ),
              ]),
            ),
          ]),
          const SizedBox(height: Gap.m),
          Text(title, style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800, letterSpacing: -.1), maxLines: 1, overflow: TextOverflow.ellipsis),
          const SizedBox(height: 3),
          Text(sub, style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant, height: 1.25), maxLines: 2, overflow: TextOverflow.ellipsis),
        ]),
      ),
    );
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
