// Guardian 2 — Family: the trusted circle with each person's type and coverage, purchases waiting for this phone as a
// verifier (L3), the kids and teens, family drills and the caregiver's log. The full circle screen (questions, held
// sites, invites) stays one tap away.
import 'package:flutter/material.dart';
import '../api.dart';
import '../assurance.dart';
import '../circle.dart';
import '../drills.dart';
import '../theme.dart';
import 'levels.dart';
import 'models.dart';
import 'money_app.dart';
import 'money_model.dart';
import 'ui.dart';

class FamilyTab extends StatelessWidget {
  final Api api; final CircleModel circle; final MoneyModel money; final void Function(String route) open;
  const FamilyTab({super.key, required this.api, required this.circle, required this.money, required this.open});

  static String initials(String name) {
    final parts = name.trim().split(RegExp(r'\s+')).where((p) => p.isNotEmpty).toList();
    if (parts.isEmpty) return '?';
    return (parts.first[0] + (parts.length > 1 ? parts.last[0] : '')).toUpperCase();
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    if (!api.linked) {
      return SafeArea(child: PageBody(children: [
        const PageHeader('Family', subtitle: 'The people who look out for each other'),
        const SizedBox(height: Gap.l),
        G2Card(child: EmptyState(icon: Icons.diversity_3, title: 'A second pair of eyes',
            body: 'Someone you trust can check a call, a link or a big purchase before it happens. If a family member sent you an invite code, join their circle.',
            action: 'Join with an invite code', onAction: () => open('family.join'))),
      ]));
    }
    final waiting = money.forFamily;
    final people = <({String name, String role, String? type, Map<String, dynamic>? cov, bool you, dynamic seen})>[
      for (final m in circle.members) (name: str(m['name']), role: str(m['role']), type: circle.profileFor(m)?['type']?.toString(),
          cov: circle.coverageFor(str(circle.profileFor(m)?['device'] ?? m['name'])), you: m['you'] == true, seen: m['last_seen']),
      for (final p in circle.extraProfiles) (name: str(p['label'] ?? p['device']), role: str(p['role']), type: p['type']?.toString(),
          cov: circle.coverageFor(str(p['device'])), you: p['you'] == true, seen: p['last_seen']),
    ];
    final kids = [
      for (final p in circle.profiles.where((p) => p['type'] == 'child' || p['type'] == 'teen')) p,
    ];
    final left = <Widget>[
      // build 17: family purchases are decided in Guardian Money; this only points there when something waits
      if (waiting.isNotEmpty) MoneyWaitingCard(mine: 0, family: waiting.length, onOpen: () => open('money.family')),
      if (circle.attention > 0) Padding(padding: const EdgeInsets.only(top: Gap.m), child: G2Card(onTap: () => open('family.circle'),
          color: circle.alerts.isNotEmpty ? Level.block.wash(context) : null, child: Row(children: [
        IconTile(circle.alerts.isNotEmpty ? Icons.warning_amber_rounded : Icons.mark_chat_unread_outlined,
            color: circle.alerts.isNotEmpty ? Level.block.ink(context) : Level.confirm.ink(context)),
        const SizedBox(width: Gap.m),
        Expanded(child: Text('${circle.attention} question${circle.attention == 1 ? '' : 's'} or held site${circle.attention == 1 ? '' : 's'} waiting in the circle',
            style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700))),
        const Icon(Icons.chevron_right),
      ]))),
      G2Section('People', action: 'Manage circle', onAction: () => open('family.circle')),
      if (people.isEmpty) G2Card(child: EmptyState(icon: Icons.person_add_alt_1, title: 'Nobody in the circle yet',
          body: 'Add a son, daughter or friend you trust: they install this app and enter a code.', action: 'Add a trusted person', onAction: () => open('family.circle')))
      else G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
        for (var i = 0; i < people.length; i++) ...[
          if (i > 0) const Divider(height: 1),
          Padding(padding: const EdgeInsets.symmetric(vertical: Gap.m), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            SpreadRow(leading: CircleAvatar(radius: 22, backgroundColor: people[i].role == 'verifier' ? cs.tertiaryContainer : people[i].role == 'caregiver' ? cs.secondaryContainer : cs.primaryContainer,
                  child: Text(initials(people[i].name), style: TextStyle(fontWeight: FontWeight.w800,
                      color: people[i].role == 'verifier' ? cs.onTertiaryContainer : people[i].role == 'caregiver' ? cs.onSecondaryContainer : cs.onPrimaryContainer))),
              main: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text('${people[i].name}${people[i].you ? ' (you)' : ''}', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
                Text([switch (people[i].role) { 'verifier' => 'Verifies for the family', 'caregiver' => 'Caregiver, reads only', 'owner' => 'Protected', _ => 'Linked device' },
                    if (people[i].seen != null) 'seen ${timeAgo(people[i].seen as num?)}'].join(' · '), style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
              ]),
              trailing: people[i].type == null ? null : MemberTypeChip(people[i].type!),
            ),
            if (people[i].cov != null) Padding(padding: const EdgeInsets.only(top: Gap.s, left: 56), child: CoverageBar(member: people[i].cov!)),
          ])),
        ],
      ])),
    ];
    final right = <Widget>[
      const G2Section('Kids and teens'),
      if (kids.isEmpty) G2Card(child: Row(children: [
        IconTile(Icons.child_care_outlined, color: cs.secondary), const SizedBox(width: Gap.m),
        Expanded(child: Text('No child or teen phones yet. Mark a phone as a child\'s in Settings, or set a person\'s type in the circle.', style: t.bodyMedium)),
      ]))
      else TileGrid(min: 160, children: [for (final k in kids) _KidSafetyTile(profile: k, onOpen: () => open('family.kids'))]),
      if (kids.isNotEmpty) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Text('Allowances and spending limits are in Guardian Money.',
          style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
      // Part 8B: household-only lookups (only people who said yes; they are told every time)
      const G2Section('Family checks'),
      G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
        G2Row(key: const ValueKey('family-checks'), leading: IconTile(Icons.person_search_outlined, color: cs.primary, size: 40), title: 'Check a family member',
            subtitle: "Their exposure, only if they said yes. They're told each time.", trailing: const Icon(Icons.chevron_right), onTap: () => open('family.checks')),
        G2Row(key: const ValueKey('family-consent'), leading: IconTile(Icons.how_to_reg_outlined, color: cs.primary, size: 40), title: 'Who may check me',
            subtitle: 'Choose who in the circle may check you', trailing: const Icon(Icons.chevron_right), onTap: () => open('family.consent')),
      ])),
      const G2Section('Family drills'),
      if (!circle.isVerifier) G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.xs, vertical: Gap.xs), child: DrillConsentTile(api: api))
      else G2Card(onTap: circle.drillable.isNotEmpty ? () => push(context, RunDrillScreen(api: api, members: circle.drillable)) : null,
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          IconTile(Icons.theater_comedy_outlined, color: cs.primary), const SizedBox(width: Gap.m),
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text('Run a drill', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
            Text('A pretend scam, done in person, so the real one is easy to spot.', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
          ])),
          if (circle.drillable.isNotEmpty) const Icon(Icons.chevron_right),
        ]),
      ])),
      if (circle.caregiverLog.isNotEmpty) ...[
        const G2Section('What the caregiver did'),
        G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.l, vertical: Gap.s), child: Column(children: [
          for (final e in circle.caregiverLog.take(8)) G2Row(dense: true, leading: const Icon(Icons.history, size: 20), title: CircleTab.caregiverActionWords(e),
              subtitle: [if (str(e['device'] ?? e['who']).isNotEmpty) str(e['device'] ?? e['who']), timeAgo(e['ts'] as num?)].join(' · ')),
        ])),
      ],
    ];
    return SafeArea(child: PageBody(onRefresh: () async { await Future.wait([circle.refresh(), money.refresh()]); }, children: [
      PageHeader('Family', subtitle: circle.verifiers == 0 ? 'Nobody is verifying yet' : '${circle.verifiers} trusted ${circle.verifiers == 1 ? 'person verifies' : 'people verify'} for this household',
          trailing: Pill(circle.roleLabel, color: circle.isCaregiver ? cs.secondary : circle.isVerifier ? cs.tertiary : cs.primary)),
      const SizedBox(height: Gap.s),
      TwoPane(left: left, right: right),
    ]));
  }
}

class MemberTypeChip extends StatelessWidget {
  final String type;
  const MemberTypeChip(this.type, {super.key});
  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final icon = switch (type) { 'elder' => Icons.elderly, 'child' => Icons.child_care, 'teen' => Icons.school_outlined, 'caregiver' => Icons.volunteer_activism_outlined,
        'guest' => Icons.tv_outlined, _ => Icons.person_outline };
    return Container(padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5), decoration: BoxDecoration(color: cs.tertiaryContainer, borderRadius: BorderRadius.circular(999)),
        child: Row(mainAxisSize: MainAxisSize.min, children: [Icon(icon, size: 15, color: cs.onTertiaryContainer), const SizedBox(width: 5),
          Flexible(child: Text(kMemberTypes[type] ?? type, maxLines: 1, overflow: TextOverflow.ellipsis, style: TextStyle(color: cs.onTertiaryContainer, fontWeight: FontWeight.w700, fontSize: 13)))]));
  }
}

/// Security Center: a child's or teen's phone, by name and type; tap for the child's-phone settings.
class _KidSafetyTile extends StatelessWidget {
  final Map<String, dynamic> profile; final VoidCallback onOpen;
  const _KidSafetyTile({required this.profile, required this.onOpen});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final type = str(profile['type']);
    return G2Card(padding: const EdgeInsets.all(Gap.l), onTap: onOpen, child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        CircleAvatar(backgroundColor: cs.secondaryContainer, child: Icon(type == 'teen' ? Icons.school_outlined : Icons.child_care, color: cs.onSecondaryContainer)),
        const SizedBox(width: Gap.s), Expanded(child: Align(alignment: Alignment.centerRight, child: MemberTypeChip(type))),
      ]),
      const SizedBox(height: Gap.m),
      Text(str(profile['label'] ?? profile['device']), style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800), maxLines: 1, overflow: TextOverflow.ellipsis),
      Text('Calm cards and safe browsing', style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
    ]));
  }
}

/// Guardian Money: a child or teen, their spending this month against their limits; tap for the details.
class KidMoneyTile extends StatefulWidget {
  final Api api; final Map<String, dynamic> profile;
  const KidMoneyTile({super.key, required this.api, required this.profile});
  @override
  State<KidMoneyTile> createState() => _KidMoneyTileState();
}

class _KidMoneyTileState extends State<KidMoneyTile> {
  Budget? b; Policy? p;
  String get device => str(widget.profile['device']);
  @override
  void initState() {
    super.initState();
    widget.api.budget(member: device).then((r) { if (mounted) setState(() => b = Budget.fromJson(r)); }).catchError((_) {});
    widget.api.purchasePolicy(member: device).then((r) { if (mounted) setState(() => p = Policy.fromJson(r)); }).catchError((_) {});
  }
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final type = str(widget.profile['type']);
    final pol = p ?? Policy.defaultsFor(type);
    final spent = b?.spent ?? 0, limit = b?.limit ?? 0;
    return G2Card(padding: const EdgeInsets.all(Gap.l), onTap: () => showModalBottomSheet(context: context, showDragHandle: true, builder: (c) => SafeArea(child: Padding(
        padding: const EdgeInsets.fromLTRB(Gap.xl, 0, Gap.xl, Gap.xl), child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(str(widget.profile['label'] ?? device), style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800)),
      const SizedBox(height: Gap.m),
      for (final l in [Level.auto, Level.notify, Level.confirm, Level.family]) Padding(padding: const EdgeInsets.only(bottom: Gap.s), child: Row(children: [
        LevelBadge(l, compact: true), const SizedBox(width: Gap.m),
        Expanded(child: Text(switch (l) {
          Level.auto => pol.autoUnder <= 0 ? 'Nothing is approved without a note' : 'Up to ${moneyShort(pol.autoUnder)}: approved quietly',
          Level.notify => 'Up to ${moneyShort(pol.confirmOver)}: approved, a parent is told',
          Level.confirm => 'Up to ${moneyShort(pol.familyOver)}: waits for their own OK',
          _ => 'Over ${moneyShort(pol.familyOver)}, gift cards, crypto: waits for a parent' }, style: t.bodyMedium)),
      ])),
      if (b != null) Text('This month: ${moneyShort(spent)}${limit > 0 ? ' of ${moneyShort(limit)}' : ''}', style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
    ])))),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          CircleAvatar(backgroundColor: cs.secondaryContainer, child: Icon(type == 'teen' ? Icons.school_outlined : Icons.child_care, color: cs.onSecondaryContainer)),
          const SizedBox(width: Gap.s), Expanded(child: Align(alignment: Alignment.centerRight, child: MemberTypeChip(type))),
        ]),
        const SizedBox(height: Gap.m),
        Text(str(widget.profile['label'] ?? device), style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800), maxLines: 1, overflow: TextOverflow.ellipsis),
        Text(limit > 0 ? '${moneyShort(spent)} of ${moneyShort(limit)} this month' : 'Family OK over ${moneyShort(pol.familyOver)}',
            style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
        if (limit > 0) Padding(padding: const EdgeInsets.only(top: Gap.s), child: Bar(value: (spent / limit).toDouble(), color: spent > limit ? Level.confirm.accent : cs.secondary, height: 7)),
      ]));
  }
}
