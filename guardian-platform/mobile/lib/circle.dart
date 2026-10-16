import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:qr_flutter/qr_flutter.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'api.dart';
import 'assurance.dart';
import 'drills.dart';
import 'theme.dart';

/// Where the phone mirrors its own member type (elder, teen, child…) so the Android cue engine can apply the
/// teen pack (Part 3 #24) without a round trip.
const kMemberTypePref = 'member_type';

/// What the node knows about the trusted circle and the week's numbers, kept fresh for every tab.
///
/// Roles: an "owner" is the protected person's own phone; a "verifier" is a second person who joined
/// with an invite and answers "is this safe?" requests and held sites; a "caregiver" (Part 3 #23) may read
/// alerts, documents, payees and computers but decides nothing, and everything it does is logged for the verifiers.
class CircleModel extends ChangeNotifier {
  final Api api;
  CircleModel(this.api);
  Map<String, dynamic>? dash, view;
  String? error;
  bool loading = false;
  DateTime? updated;

  String get role => (view?['me']?['role'] ?? 'owner').toString();
  bool get isVerifier => role == 'verifier';
  bool get isCaregiver => role == 'caregiver';
  /// Owners and verifiers decide (holds, answers, member types, payees, authorised people); a caregiver only reads.
  bool get canDecide => !isCaregiver;
  String get roleLabel => isCaregiver ? 'Caregiver' : isVerifier ? 'Verifier' : 'Protected';
  List<Map<String, dynamic>> _list(String k) => ((view?[k] as List?) ?? []).whereType<Map>().map((e) => e.cast<String, dynamic>()).toList();
  List<Map<String, dynamic>> get members => _list('members');
  List<Map<String, dynamic>> get requests => _list('requests');
  List<Map<String, dynamic>> get holds => _list('holds');
  int get holdsWaiting => ((view?['holds_waiting'] as num?) ?? 0).toInt();
  int get verifiers => members.where((m) => m['role'] == 'verifier').length;
  bool get hasCaregiver => members.any((m) => m['role'] == 'caregiver');
  /// Protected phones a verifier may run a family drill with (#27): not verifiers, not caregivers, not this phone.
  /// Each carries the `device` key the node knows the phone by (from the member profiles) when there is one.
  List<Map<String, dynamic>> get drillable => members.where((m) => m['you'] != true && m['role'] != 'verifier' && m['role'] != 'caregiver')
      .map((m) { final d = profileFor(m)?['device']; return d == null ? m : {...m, 'device': d}; }).toList();

  /// The caregiver's actions, for verifiers and the owner (empty when there is no caregiver or the node has no log).
  List<Map<String, dynamic>> caregiverLog = [];

  /// Open requests somebody else is waiting on this phone to answer.
  List<Map<String, dynamic>> get toAnswer => requests.where((r) => r['status'] == 'open' && r['from_you'] != true).toList();
  List<Map<String, dynamic>> get alerts => toAnswer.where((r) => r['alert'] == true).toList();
  int get attention => toAnswer.length + holds.length;

  /// Member profiles (type per device) and the certificate's coverage per member, from the assurance layer.
  /// Both are optional extras: a node without them leaves the circle exactly as it was.
  List<Map<String, dynamic>> profiles = [];
  List<Map<String, dynamic>> coverage = [];

  Future<void> refresh() async {
    if (!api.linked || loading) return;
    loading = true;
    try {
      final r = await Future.wait([api.circle(), api.dashboard()]);
      view = r[0]; dash = r[1]; error = null; updated = DateTime.now();
    } catch (e) {
      error = e.toString();
    }
    try { profiles = ((await api.members())['members'] as List? ?? []).whereType<Map>().map((e) => e.cast<String, dynamic>()).toList(); } catch (_) {}
    try {
      final c = await api.assuranceCard();
      coverage = (((c['coverage'] as Map?)?['members']) as List? ?? []).whereType<Map>().map((e) => e.cast<String, dynamic>()).toList();
    } catch (_) {}
    if (hasCaregiver && canDecide) {
      try {
        final l = await api.caregiverLog();
        caregiverLog = ((l['log'] ?? l['actions'] ?? l['items']) as List? ?? []).whereType<Map>().map((e) => e.cast<String, dynamic>()).toList();
      } catch (_) {}
    } else { caregiverLog = []; }
    await _mirrorOwnType();
    loading = false;
    notifyListeners();
  }

  /// This phone's own member type, by the circle "me" name or the `you` flag on a profile.
  String? get ownType {
    final me = (view?['me']?['name'] ?? '').toString();
    for (final p in profiles) { if (p['you'] == true || (me.isNotEmpty && (p['device'] == me || p['label'] == me))) return p['type']?.toString(); }
    return null;
  }

  Future<void> _mirrorOwnType() async {
    try { final p = await SharedPreferences.getInstance(); final tp = ownType; if (tp != null) { await p.setString(kMemberTypePref, tp); } } catch (_) {}
  }

  /// The profile for a circle member: the device key or label matches the circle name.
  Map<String, dynamic>? profileFor(Map<String, dynamic> m) {
    final name = (m['name'] ?? '').toString();
    for (final p in profiles) { if (p['device'] == name || p['label'] == name) return p; }
    return null;
  }
  Map<String, dynamic>? coverageFor(String device) {
    for (final c in coverage) { if (c['device'] == device || c['label'] == device) return c; }
    return null;
  }
  /// Profiles that match no circle member (another linked phone, a smart TV): listed after the circle.
  List<Map<String, dynamic>> get extraProfiles =>
      profiles.where((p) => !members.any((m) => m['name'] == p['device'] || m['name'] == p['label'])).toList();

  void clear() { dash = null; view = null; error = null; profiles = []; coverage = []; caregiverLog = []; notifyListeners(); }
}

const _kinds = {'call': ('A phone call', Icons.phone_in_talk_outlined), 'site': ('A website or link', Icons.language),
                'message': ('A text or email', Icons.sms_outlined), 'other': ('Something else', Icons.help_outline)};

// ------------------------------------------------------------------ Circle tab
class CircleTab extends StatelessWidget {
  final Api api; final CircleModel model; final VoidCallback onJoin;
  const CircleTab({super.key, required this.api, required this.model, required this.onJoin});

  void _say(BuildContext c, String m) => ScaffoldMessenger.of(c).showSnackBar(SnackBar(content: Text(m)));

  Future<void> _run(BuildContext c, Future<void> Function() f, [String? done]) async {
    try { await f(); if (done != null && c.mounted) _say(c, done); } catch (e) { if (c.mounted) _say(c, e.toString()); }
    await model.refresh();
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    if (!api.linked) {
      return SafeArea(child: ListView(padding: const EdgeInsets.all(20), children: [
        Text('Trusted circle', style: t.headlineMedium?.copyWith(fontWeight: FontWeight.w800)),
        const SizedBox(height: 16),
        Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Icon(Icons.diversity_3, size: 36, color: cs.primary),
          const SizedBox(height: 12),
          Text('A second pair of eyes', style: t.titleLarge?.copyWith(fontWeight: FontWeight.w700)),
          const SizedBox(height: 6),
          Text('Someone you trust can check a call, a link or a message before you act on it. '
              'If a family member sent you an invite code, join their circle here. '
              'To protect this phone itself, link it in Settings first.', style: t.bodyLarge),
          const SizedBox(height: 16),
          FilledButton.icon(onPressed: onJoin, icon: const Icon(Icons.group_add_outlined), label: const Text('Join with an invite code')),
        ])),
      ]));
    }
    final mine = model.requests.where((r) => r['from_you'] == true).toList();
    final answeredByMe = model.requests.where((r) => r['from_you'] != true && r['status'] != 'open').take(10).toList();
    return SafeArea(child: RefreshIndicator(onRefresh: model.refresh, child: ListView(padding: const EdgeInsets.fromLTRB(20, 20, 20, 32), children: [
      Row(children: [
        Expanded(child: Text('Trusted circle', style: t.headlineMedium?.copyWith(fontWeight: FontWeight.w800))),
        Pill(model.roleLabel, color: model.isCaregiver ? cs.secondary : model.isVerifier ? cs.tertiary : cs.primary,
            icon: model.isCaregiver ? Icons.volunteer_activism_outlined : model.isVerifier ? Icons.verified_user_outlined : Icons.shield_outlined),
      ]),
      const SizedBox(height: 6),
      Text(model.isCaregiver
          ? 'You help look after the person this circle protects. You can see alerts, letters, payees and computers here; decisions stay with the family, and what you do is noted for them.'
          : model.isVerifier
          ? 'You check things for the person this circle protects. Their requests and held sites appear here.'
          : 'Not sure about a call, a link or a message? Ask. The people below can answer from their own phones.', style: t.bodyLarge),
      if (model.error != null) Padding(padding: const EdgeInsets.only(top: 12), child: Text(model.error!, style: TextStyle(color: cs.error))),

      if (model.toAnswer.isNotEmpty || model.holds.isNotEmpty) SectionHeader(model.canDecide ? 'Waiting for you' : 'Waiting for the family'),
      for (final r in model.toAnswer) Padding(padding: const EdgeInsets.only(bottom: 10), child: _RequestCard(r: r, onAnswer: !model.canDecide ? null : (v) async {
        final note = await _askNote(context, v);
        if (note == null || !context.mounted) return;
        await _run(context, () => api.circleAnswer(r['id'] as String, v, note), 'Answer sent');
      })),
      for (final h in model.holds) Padding(padding: const EdgeInsets.only(bottom: 10), child: _HoldCard(h: h,
          onDecide: !model.canDecide ? null : (d) => _run(context, () => api.circleHold((h['id'] as num).toInt(), d), d == 'approve' ? 'Allowed for a day' : 'Kept blocked'))),

      // Part 3 #27: a verifier practises a pretend scam with a protected person, in person, and records how it went
      if (model.isVerifier && model.drillable.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 16), child: Panel(
          onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => RunDrillScreen(api: api, members: model.drillable))),
          child: Row(children: [
            Icon(Icons.theater_comedy_outlined, color: cs.primary, size: 28), const SizedBox(width: 14),
            Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text('Run a drill', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700)),
              Text('Practise a pretend scam together, in person, so the real one is easy to spot', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
            ])),
            const Icon(Icons.chevron_right),
          ]))),

      if (!model.isVerifier && model.holdsWaiting > 0) Padding(padding: const EdgeInsets.only(top: 16), child: Panel(
          color: Risk.caution.withValues(alpha: .14), child: Row(children: [
        const Icon(Icons.pause_circle_outline, color: Risk.caution), const SizedBox(width: 12),
        Expanded(child: Text('${model.holdsWaiting} site${model.holdsWaiting == 1 ? ' is' : 's are'} held until a verifier looks at ${model.holdsWaiting == 1 ? 'it' : 'them'}.', style: t.bodyLarge)),
      ]))),

      const SizedBox(height: 20),
      FilledButton.icon(icon: const Icon(Icons.front_hand_outlined), label: const Text('Ask: is this safe?'),
          onPressed: () async {
            final q = await showAskSheet(context);
            if (q == null || !context.mounted) return;
            await _run(context, () => api.circleAsk(q.$1, q.$2, 0), model.verifiers == 0 && !model.isVerifier
                ? 'Sent. Nobody is in your circle yet, so add a trusted person.' : 'Sent to your circle');
          }),

      if (mine.isNotEmpty) const SectionHeader('Your questions'),
      for (final r in mine.take(10)) Padding(padding: const EdgeInsets.only(bottom: 10), child: _RequestCard(r: r)),

      SectionHeader('People', action: (model.isVerifier || model.isCaregiver) ? null : 'Add', onAction: () => _invite(context)),
      if (model.verifiers == 0 && !model.isVerifier) Padding(padding: const EdgeInsets.only(bottom: 10), child: Panel(
          color: cs.primaryContainer, onTap: () => _invite(context), child: Row(children: [
        Icon(Icons.person_add_alt_1, color: cs.onPrimaryContainer), const SizedBox(width: 14),
        Expanded(child: Text('Nobody is verifying for you yet. Add a son, daughter or friend you trust: they install this app and enter a code.',
            style: t.bodyLarge?.copyWith(color: cs.onPrimaryContainer))),
      ]))),
      Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: Column(children: [
        for (final m in model.members) Column(mainAxisSize: MainAxisSize.min, children: [
          ListTile(
            leading: CircleAvatar(backgroundColor: m['role'] == 'caregiver' ? cs.secondaryContainer : (m['role'] == 'verifier' ? cs.tertiaryContainer : cs.primaryContainer),
                child: Text(_initials((m['name'] ?? '').toString()), style: TextStyle(fontWeight: FontWeight.w700,
                    color: m['role'] == 'caregiver' ? cs.onSecondaryContainer : m['role'] == 'verifier' ? cs.onTertiaryContainer : cs.onPrimaryContainer))),
            title: Text('${m['name']}${m['you'] == true ? ' (this phone)' : ''}', style: const TextStyle(fontWeight: FontWeight.w600)),
            subtitle: Text('${m['role'] == 'caregiver' ? 'Caregiver (reads, does not decide)' : m['role'] == 'verifier' ? 'Verifier' : 'Protected phone'} · seen ${timeAgo(m['last_seen'] as num?)}'),
            trailing: !model.isVerifier && model.canDecide && m['you'] != true ? IconButton(icon: const Icon(Icons.person_remove_outlined), tooltip: 'Remove',
                onPressed: () async {
                  final ok = await showDialog<bool>(context: context, builder: (c) => AlertDialog(
                    title: Text('Remove ${m['name']}?'),
                    content: const Text('Their phone is unlinked at once and can no longer see or answer anything.'),
                    actions: [TextButton(onPressed: () => Navigator.pop(c, false), child: const Text('Cancel')),
                              FilledButton(onPressed: () => Navigator.pop(c, true), child: const Text('Remove'))]));
                  if (ok == true && context.mounted) await _run(context, () => api.circleRemove((m['id'] as num).toInt()), 'Removed');
                }) : null),
          _MemberExtras(model: model, device: (model.profileFor(m)?['device'] ?? m['name']).toString(), profile: model.profileFor(m),
              onPick: (type) => _run(context, () => api.setMemberProfile((model.profileFor(m)?['device'] ?? m['name']).toString(), type), 'Saved')),
        ]),
        // linked phones and devices the circle list does not show (another family phone, a smart TV)
        for (final p in model.extraProfiles) Column(mainAxisSize: MainAxisSize.min, children: [
          ListTile(
            leading: CircleAvatar(backgroundColor: cs.surfaceContainerHighest, child: Icon(p['type'] == 'guest' ? Icons.tv_outlined : Icons.smartphone_outlined, color: cs.onSurfaceVariant)),
            title: Text((p['label'] ?? p['device'] ?? '').toString(), style: const TextStyle(fontWeight: FontWeight.w600)),
            subtitle: Text('${p['role'] == 'verifier' ? 'Verifier' : 'Linked device'} · seen ${timeAgo(p['last_seen'] as num?)}')),
          _MemberExtras(model: model, device: (p['device'] ?? '').toString(), profile: p,
              onPick: (type) => _run(context, () => api.setMemberProfile((p['device'] ?? '').toString(), type), 'Saved')),
        ]),
      ])),

      // Part 3 #23: what the caregiver's phone did, for the people who decide
      if (model.caregiverLog.isNotEmpty) const SectionHeader('What the caregiver did'),
      if (model.caregiverLog.isNotEmpty) Panel(padding: const EdgeInsets.symmetric(vertical: 6), child: Column(children: [
        for (final e in model.caregiverLog.take(20)) ListTile(dense: true,
          leading: const Icon(Icons.history, size: 20),
          title: Text(caregiverActionWords(e), style: const TextStyle(fontWeight: FontWeight.w600)),
          subtitle: Text([if ((e['device'] ?? e['who'] ?? '').toString().isNotEmpty) (e['device'] ?? e['who']).toString(), timeAgo(e['ts'] as num?)].join(' · '))),
      ])),

      if (answeredByMe.isNotEmpty) const SectionHeader('Answered'),
      for (final r in answeredByMe) Padding(padding: const EdgeInsets.only(bottom: 10), child: _RequestCard(r: r)),
    ])));
  }

  /// "read alerts", "viewed payees · Alabama Power"… from a caregiver_log row {action, target}.
  static String caregiverActionWords(Map<String, dynamic> e) {
    final a = (e['action'] ?? '').toString().replaceAll('_', ' ').trim();
    final tgt = (e['target'] ?? '').toString().trim();
    if (a.isEmpty) return tgt.isNotEmpty ? tgt : 'Something';
    final words = a[0].toUpperCase() + a.substring(1);
    return tgt.isEmpty ? words : '$words · $tgt';
  }

  static String _initials(String name) {
    final parts = name.trim().split(RegExp(r'\s+')).where((p) => p.isNotEmpty).toList();
    if (parts.isEmpty) return '?';
    return (parts.first[0] + (parts.length > 1 ? parts.last[0] : '')).toUpperCase();
  }

  Future<String?> _askNote(BuildContext context, String verdict) {
    final c = TextEditingController();
    return showDialog<String>(context: context, builder: (d) => AlertDialog(
      title: Text(verdict == 'scam' ? 'Tell them it is a scam' : 'Tell them it is safe'),
      content: TextField(controller: c, maxLength: 200, maxLines: 3, minLines: 1,
          decoration: InputDecoration(hintText: verdict == 'scam' ? 'Optional: "Hang up, I will call the bank"' : 'Optional note')),
      actions: [TextButton(onPressed: () => Navigator.pop(d), child: const Text('Cancel')),
                FilledButton(onPressed: () => Navigator.pop(d, c.text), child: const Text('Send'))]));
  }

  Future<void> _invite(BuildContext context) async {
    final name = TextEditingController();
    var role = 'verifier';
    final go = await showDialog<bool>(context: context, builder: (d) => StatefulBuilder(builder: (d, set) => AlertDialog(
      title: const Text('Add a trusted person'),
      content: SingleChildScrollView(child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(role == 'caregiver'
            ? 'A caregiver can see alerts, letters, payees and computers, but cannot decide held sites, add payees or change who is who. Everything they do is noted for the family.'
            : 'They will be able to answer your questions and decide held sites. They never see your calls, numbers or browsing.'),
        const SizedBox(height: 12),
        TextField(controller: name, maxLength: 60, decoration: const InputDecoration(labelText: 'Their name')),
        RadioGroup<String>(groupValue: role, onChanged: (v) => set(() => role = v ?? role), child: const Column(children: [
          RadioListTile<String>(value: 'verifier', contentPadding: EdgeInsets.zero, title: Text('Family member who decides', style: TextStyle(fontWeight: FontWeight.w600)), subtitle: Text('A son, daughter or close friend')),
          RadioListTile<String>(value: 'caregiver', contentPadding: EdgeInsets.zero, title: Text('Caregiver', style: TextStyle(fontWeight: FontWeight.w600)), subtitle: Text('A helper who reads but does not decide')),
        ])),
      ])),
      actions: [TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')),
                FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Make a code'))])));
    if (go != true || !context.mounted) return;
    try {
      final r = await api.circleInvite(name.text, role: role);
      if (!context.mounted) return;
      final code = r['code'] as String;
      // the node that made the invite goes first: that is where the code is known
      final servers = [api.server, ...api.servers.where((s) => s != api.server)];
      await showModalBottomSheet(context: context, showDragHandle: true, isScrollControlled: true,
          builder: (_) => _InviteSheet(code: code, payload: jsonEncode({'join': code, 'servers': servers}), address: api.server));
    } catch (e) {
      if (context.mounted) _say(context, e.toString());
    }
    await model.refresh();
  }
}

/// Under each person: the type chip (elder, adult, teen, child, caregiver, guest) and how much of their
/// protection umbrella is in place, from the node's certificate.
class _MemberExtras extends StatelessWidget {
  final CircleModel model; final String device; final Map<String, dynamic>? profile; final void Function(String type) onPick;
  const _MemberExtras({required this.model, required this.device, required this.profile, required this.onPick});
  @override
  Widget build(BuildContext context) {
    final cov = model.coverageFor(device);
    if (profile == null && cov == null) return const SizedBox.shrink();
    return Padding(padding: const EdgeInsets.fromLTRB(16, 0, 16, 10), child: Row(children: [
      MemberTypeChip(type: profile?['type']?.toString(), onPick: (model.isVerifier || !model.canDecide) ? null : onPick),
      const SizedBox(width: 12),
      Expanded(child: cov != null ? CoverageBar(member: cov) : const SizedBox.shrink()),
    ]));
  }
}

class _InviteSheet extends StatelessWidget {
  final String code, payload, address;
  const _InviteSheet({required this.code, required this.payload, required this.address});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    return SafeArea(child: SingleChildScrollView(padding: const EdgeInsets.fromLTRB(24, 0, 24, 24), child: Column(children: [
      Text('Invite code', style: t.titleLarge?.copyWith(fontWeight: FontWeight.w700)),
      const SizedBox(height: 6),
      Text('On their phone: install Security Center, open Circle, choose "Join with an invite code" and scan this, '
          'or type the code and the address. It works once and expires in a day.', style: t.bodyMedium, textAlign: TextAlign.center),
      const SizedBox(height: 16),
      Container(padding: const EdgeInsets.all(12), decoration: BoxDecoration(color: Colors.white, borderRadius: BorderRadius.circular(20)),
          child: QrImageView(data: payload, size: 210, backgroundColor: Colors.white)),
      const SizedBox(height: 16),
      InkWell(onTap: () { Clipboard.setData(ClipboardData(text: code)); ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Code copied'))); },
          child: Text(code, style: t.displaySmall?.copyWith(fontWeight: FontWeight.w800, letterSpacing: 3, fontFeatures: const [FontFeature.tabularFigures()]))),
      const SizedBox(height: 4),
      SelectableText(address, style: t.bodyMedium?.copyWith(color: Theme.of(context).colorScheme.onSurfaceVariant)),
      const SizedBox(height: 16),
      FilledButton.tonal(onPressed: () => Navigator.pop(context), child: const Text('Done')),
    ])));
  }
}

class _RequestCard extends StatelessWidget {
  final Map<String, dynamic> r; final void Function(String verdict)? onAnswer;
  const _RequestCard({required this.r, this.onAnswer});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final status = r['status'] as String; final alert = r['alert'] == true; final score = ((r['score'] as num?) ?? 0).toInt();
    final kind = _kinds[r['kind']] ?? _kinds['other']!;
    final (label, color) = switch (status) {
      'scam' => ('Scam', Risk.danger), 'safe' => ('Safe', Risk.ok), 'expired' => ('No answer', cs.outline), _ => ('Waiting', Risk.caution) };
    return Panel(color: alert && status == 'open' ? Risk.danger.withValues(alpha: .13) : null, child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        Icon(alert ? Icons.warning_amber_rounded : kind.$2, size: 20, color: alert ? Risk.danger : cs.onSurfaceVariant), const SizedBox(width: 8),
        Expanded(child: Text(r['from_you'] == true ? 'You asked · ${timeAgo(r['ts'] as num?)}' : '${r['from']} · ${timeAgo(r['ts'] as num?)}',
            style: t.labelLarge?.copyWith(color: cs.onSurfaceVariant))),
        Pill(label, color: color),
      ]),
      const SizedBox(height: 10),
      Text(alert ? (r['kind'] != 'call' ? 'Needs you now' : r['from_you'] == true ? 'Your circle was told about a risky call' : 'On a call that looks like a scam. Call them now.') : kind.$1, style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700)),
      const SizedBox(height: 4),
      Text(r['summary'] as String, style: t.bodyLarge),
      if (score > 0) Padding(padding: const EdgeInsets.only(top: 8), child: Pill('Risk score $score', color: Risk.of(Risk.levelFor(score)))),
      if (status == 'safe' || status == 'scam') Padding(padding: const EdgeInsets.only(top: 10), child: Text(
          '${r['answered_by'] ?? 'Someone'} answered ${timeAgo(r['answered_at'] as num?)}${(r['note'] as String? ?? '').isNotEmpty ? ': "${r['note']}"' : ''}',
          style: t.bodyMedium?.copyWith(fontStyle: FontStyle.italic))),
      if (onAnswer != null && status == 'open') Padding(padding: const EdgeInsets.only(top: 14), child: Row(children: [
        Expanded(child: FilledButton(style: FilledButton.styleFrom(backgroundColor: Risk.danger, foregroundColor: Colors.white),
            onPressed: () => onAnswer!('scam'), child: const Text('It is a scam'))),
        const SizedBox(width: 10),
        Expanded(child: OutlinedButton(onPressed: () => onAnswer!('safe'), child: const Text('It is safe'))),
      ])),
    ]));
  }
}

class _HoldCard extends StatelessWidget {
  final Map<String, dynamic> h; final void Function(String decision)? onDecide;
  const _HoldCard({required this.h, required this.onDecide});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        Icon(Icons.pause_circle_outline, size: 20, color: cs.onSurfaceVariant), const SizedBox(width: 8),
        Expanded(child: Text('Held on ${h['device']} · ${timeAgo(h['ts'] as num?)}', style: t.labelLarge?.copyWith(color: cs.onSurfaceVariant))),
        Pill('Score ${h['score']}', color: Risk.of(Risk.levelFor(((h['score'] as num?) ?? 0).toInt()))),
      ]),
      const SizedBox(height: 10),
      Text(h['label'] as String, style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700)),
      const SizedBox(height: 2),
      SelectableText(h['domain'] as String, style: t.bodyLarge),
      for (final reason in (h['reasons'] as List? ?? [])) Padding(padding: const EdgeInsets.only(top: 4), child: Text('• $reason', style: t.bodyMedium)),
      const SizedBox(height: 14),
      if (onDecide != null) Row(children: [
        Expanded(child: FilledButton(style: FilledButton.styleFrom(backgroundColor: Risk.danger, foregroundColor: Colors.white),
            onPressed: () => onDecide!('deny'), child: const Text('Keep blocked'))),
        const SizedBox(width: 10),
        Expanded(child: OutlinedButton(onPressed: () => onDecide!('approve'), child: const Text('Allow for a day'))),
      ]) else Text('A family member decides this one.', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant, fontStyle: FontStyle.italic)),
    ]));
  }
}

/// "Is this safe?": what kind of thing, and a few words about it. Returns (kind, summary).
Future<(String, String)?> showAskSheet(BuildContext context, {String kind = 'call', String text = ''}) {
  return showModalBottomSheet<(String, String)>(context: context, showDragHandle: true, isScrollControlled: true,
      builder: (_) => _AskSheet(kind: kind, text: text));
}

class _AskSheet extends StatefulWidget {
  final String kind, text;
  const _AskSheet({required this.kind, required this.text});
  @override
  State<_AskSheet> createState() => _AskSheetState();
}

class _AskSheetState extends State<_AskSheet> {
  late String kind = widget.kind;
  late final c = TextEditingController(text: widget.text);
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    return SafeArea(child: Padding(padding: EdgeInsets.fromLTRB(24, 0, 24, 24 + MediaQuery.of(context).viewInsets.bottom),
      child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('Is this safe?', style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800)),
        const SizedBox(height: 4),
        Text('Your circle sees what you write here. Phone numbers, card numbers and codes are removed before it is stored.', style: t.bodyMedium),
        const SizedBox(height: 14),
        Wrap(spacing: 8, runSpacing: 8, children: [
          for (final k in _kinds.entries) ChoiceChip(avatar: Icon(k.value.$2, size: 18), label: Text(k.value.$1), selected: kind == k.key,
              onSelected: (_) => setState(() => kind = k.key)),
        ]),
        const SizedBox(height: 14),
        TextField(controller: c, maxLength: 300, minLines: 3, maxLines: 5, autofocus: widget.text.isEmpty,
            decoration: const InputDecoration(hintText: 'What happened? "A man from the bank wants me to move my savings."')),
        const SizedBox(height: 8),
        SizedBox(width: double.infinity, child: FilledButton(
            onPressed: () { if (c.text.trim().isNotEmpty) Navigator.pop(context, (kind, c.text.trim())); }, child: const Text('Send to my circle'))),
      ])));
  }
}
