// Guardian 2 — Explore (Security Center): the feature map (Calls & messages · Devices · Family · Assurance), every
// feature with a three-step guided tour that ends on its screen, Ask Guardian, Settings and Manage. Build 17: the
// Money features (kMoneyFeatures) live in Guardian Money's More tab; Explore keeps one way there.
import 'package:flutter/material.dart';
import 'levels.dart';
import 'ui.dart';

class Feature {
  final String id, name, line, route; final IconData icon; final List<(String, String)> tour;
  const Feature(this.id, this.name, this.line, this.icon, this.route, this.tour);
}

class FeatureGroup {
  final String name; final IconData icon; final Color Function(BuildContext) color; final List<Feature> features;
  const FeatureGroup(this.name, this.icon, this.color, this.features);
}

Color _money(BuildContext c) => Level.notify.ink(c);
Color _calls(BuildContext c) => Theme.of(c).colorScheme.primary;
Color _devices(BuildContext c) => Theme.of(c).colorScheme.secondary;
Color _family(BuildContext c) => Level.family.ink(c);
Color _assure(BuildContext c) => Level.auto.ink(c);

/// Guardian Money's features (its More tab). Build 17 moved them out of Security Center's map.
const kMoneyFeatures =
  FeatureGroup('Money', Icons.account_balance_wallet_outlined, _money, [
    Feature('approvals', 'Approvals', 'Big or unusual purchases wait for the right OK', Icons.fact_check_outlined, 'money.approvals', [
      ('Every purchase is checked first', 'Before money leaves, Guardian gives the purchase a level from L0 (approved quietly) to L4 (blocked).'),
      ('You or the family decide', 'L2 waits for your own fingerprint. L3 waits for someone in your circle, never yourself and never a caregiver.'),
      ('Always with a reason', 'Tap any purchase to see why it got its level, and the best next step.'),
    ]),
    Feature('envelopes', 'Budget envelopes', 'A monthly amount for each kind of spending', Icons.savings_outlined, 'money.envelopes', [
      ('Give spending lanes', 'Groceries, dining, gifts… each envelope has a monthly amount.'),
      ('Rings show what is left', 'At 80 % you are told about each purchase. Over the envelope, purchases wait for your OK.'),
      ('Let Guardian suggest', 'It looks at the last three months and proposes amounts. You keep the ones you like.'),
    ]),
    Feature('cards', 'Cards and Try a tap', 'See how every tap is checked', Icons.credit_card, 'money.cards', [
      ('A practice card', 'Create a practice card. It cannot be used in a shop and no money moves.'),
      ('Lock and limits', 'Lock it in one tap, cap each purchase, and block gift-card shops, crypto and wires.'),
      ('Try a tap', 'Pick a shop and tap: you see the answer a real terminal would get, live.'),
    ]),
    Feature('agents', 'Assistants', 'Let an AI assistant shop inside your limits', Icons.smart_toy_outlined, 'money.agents', [
      ('Its own key', 'Each assistant gets its own token. Disconnect it any time and the token stops working.'),
      ('Your limits', 'Set what it may spend per purchase and per day, and where it may shop.'),
      ('Always asks first', 'A new shop waits for your OK. Gift cards, crypto and wires are blocked for assistants.'),
    ]),
    Feature('buy', "I'm about to buy", 'Ask Guardian before you pay', Icons.shopping_cart_checkout, 'money.buy', [
      ('Tell it where and how much', 'The shop or website, the amount and what kind of thing it is.'),
      ('Get the level', 'Guardian checks the shop, your budget and any scam signs, and answers in seconds.'),
      ('Go ahead, or wait', 'Approved purchases are recognised for 15 minutes. Anything big waits for the right OK.'),
    ]),
      Feature('levels', 'How approvals work', 'Slide an amount and watch the level change', Icons.tune, 'explore.levels', [
      ('Five levels', 'From approved quietly to blocked, each with its own colour.'),
      ('Your limits', 'Your own amounts decide where each level starts.'),
      ('The AI only raises', 'Guardian\'s AI may raise a level when something looks off. It never lowers one.'),
    ]),
  ]);

/// Security Center's feature map.
const kFeatureMap = [
  FeatureGroup('Calls & messages', Icons.forum_outlined, _calls, [
    Feature('calls', 'Call warnings', 'Known scam numbers stopped before they ring', Icons.phone_in_talk_outlined, 'protect.calls', [
      ('Screening', 'With call screening on, reported scam numbers are rejected and spam is silenced.'),
      ('Suspect calls', 'Unknown callers are listed so you can check them afterwards.'),
      ('Report', 'Reporting a number warns every other family on Guardian.'),
    ]),
    Feature('listen', 'Listen along', 'Hear the warning signs during a call', Icons.hearing, 'protect.listen', [
      ('On the phone only', 'Your phone\'s own speech recognition listens. Nothing is recorded or uploaded.'),
      ('Warning signs', 'Gift cards, secrecy, "stay on the line", a bank asking you to move money: each one is flagged.'),
      ('Your circle can help', 'A risky call tells your circle in a short line, never the recording.'),
    ]),
    Feature('messages', 'Connected apps', 'Texts, Google Voice, WhatsApp and more', Icons.mark_chat_read_outlined, 'protect.messages', [
      ('Allow once', 'Turn on notification access and pick the apps to check.'),
      ('Checked on the phone', 'Message notifications are checked here. Ordinary messages leave no trace.'),
      ('Flagged with a reason', 'A scam text is flagged with what gave it away and what to do.'),
    ]),
    Feature('check', 'Check a link', 'Paste or share anything to check it', Icons.link, 'protect.check', [
      ('Share it in', 'Use Share in any app, or paste a link, a phone number or a message.'),
      ('Shorteners followed', 'Short links are followed to where they really go.'),
      ('A clear answer', 'Safe, careful or scam, with the reasons.'),
    ]),
    Feature('photo', 'Photo check', 'Photograph a text, email or letter', Icons.photo_camera_outlined, 'protect.photo', [
      ('Take a picture', 'A screenshot of a text or a photo of a letter.'),
      ('The reader at home', 'Your home PC reads it: phone numbers, links, amounts, how it asks to be paid.'),
      ('What the real agency does', 'For "IRS" or "Medicare" letters you get their real number to call.'),
    ]),
    Feature('voicemail', 'Voicemail check', 'Share a voicemail to have it checked', Icons.voicemail_outlined, 'protect.voicemail', [
      ('Share it', 'From your phone or voicemail app, share the recording to Guardian.'),
      ('Played and listened to', 'It is played on the loudspeaker for the on-phone recogniser.'),
      ('A verdict', 'The same warning signs as a live call, with what to do.'),
    ]),
  ]),
  FeatureGroup('Devices', Icons.devices_outlined, _devices, [
    Feature('computers', 'Protected computers', 'Remote-control scams on family PCs', Icons.computer_outlined, 'protect.computers', [
      ('The sentinel', 'A small program on each family PC watches for remote-control tools.'),
      ('Payments pause', 'A risky remote session pauses payments for a day and tells the circle.'),
      ('Clear it', 'When you know it was fine, clear it here.'),
    ]),
    Feature('devices', 'Home devices', 'TVs, cameras and speakers on your Wi-Fi', Icons.devices_other_outlined, 'protect.devices', [
      ('See what is connected', 'Everything your home network sees, with a light for each.'),
      ('Name them', 'Give each a name you recognise.'),
      ('Cut one off', 'An admin can quarantine a device that misbehaves.'),
    ]),
    Feature('tunnel', 'Away from home', "Guardian's protection on any Wi-Fi or mobile data", Icons.vpn_lock_outlined, 'protect.tunnel', [
      ('Through home', "Away from home, the phone's internet goes through your home first, so Guardian checks it like on the home Wi-Fi."),
      ('Rests at home', 'On the home Wi-Fi it switches itself off: the home network already protects the phone.'),
      ('Fingerprint to turn off', 'Turning it off asks for your fingerprint or face, so nobody else can switch it off quietly.'),
    ]),
    Feature('exposure', 'My exposure', 'What is out there about you, and how to fix it', Icons.person_search_outlined, 'protect.exposure', [
      ('Only your own details', 'Add your email, phone, usernames, name and city from your own phone. Nobody can add them for someone else.'),
      ('Breaches and old accounts', 'Your emails are checked against breach lists; your usernames against public sites.'),
      ('People-search sites', 'Open each search yourself, mark what you found, and ask for removal. Guardian keeps the list.'),
    ]),
    Feature('accounts', 'Accounts and SIM', 'SIM swaps, breaches and passkeys', Icons.manage_accounts_outlined, 'protect.accounts', [
      ('SIM swap alerts', 'If your number moves to another phone, you and your circle hear at once.'),
      ('Breach watch', 'Find out when an email address shows up in a breach.'),
      ('A short checklist', 'Port-out PIN, passkeys, recovery email: one step at a time.'),
    ]),
    Feature('apps', 'New apps', 'Every new app checked when installed', Icons.install_mobile_outlined, 'settings', [
      ('Checked on install', 'Its powers and where it came from are looked at.'),
      ('Keep or delete', 'You get a calm card: keep it, or delete it in one tap.'),
      ('Turn it off', 'It is on by default; the switch is in Settings.'),
    ]),
  ]),
  FeatureGroup('Family', Icons.diversity_3_outlined, _family, [
    Feature('circle', 'Trusted circle', 'A second pair of eyes for calls, links and purchases', Icons.diversity_3, 'family.circle', [
      ('Invite someone', 'A son, daughter or friend installs Guardian and enters a code.'),
      ('Ask: is this safe?', 'Send a call, link or message for them to check from their phone.'),
      ('They approve big purchases', 'L3 purchases wait for them. They never see your calls or browsing.'),
    ]),
    Feature('kids', 'Kids and teens', 'Allowances and gaming-scam blocking', Icons.child_care_outlined, 'family.kids', [
      ('Mark the phone', 'Tell Guardian a phone is a child\'s or a teen\'s.'),
      ('Lower limits', 'Purchases over the allowance wait for a parent.'),
      ('Calm cards', 'If something looks like a trick, your child sees a calm card. Nobody is in trouble.'),
    ]),
    Feature('drills', 'Family drills', 'Practise a pretend scam, together', Icons.theater_comedy_outlined, 'family.drills', [
      ('Consent first', 'The person turns on "Family drills" on their own phone.'),
      ('In person', 'A verifier reads or shows a pretend scam. Nothing is sent to the other phone.'),
      ('Note how it went', 'So the family knows what to practise next.'),
    ]),
    Feature('safeword', 'Family safe word', 'Is it really family on the phone?', Icons.key_outlined, 'protect.tools', [
      ('Agree a word', 'One word the family knows and a cloned voice cannot.'),
      ('Ask for it', 'A caller says they are family and need money? Ask for the word.'),
      ('Check it here', 'Type what they said; Guardian tells you if it matches.'),
    ]),
  ]),
  FeatureGroup('Assurance', Icons.verified_outlined, _assure, [
    Feature('certificate', 'Protection certificate', 'Protected is measured, not assumed', Icons.workspace_premium_outlined, 'certificate', [
      ('Six checks', 'Every protection reported, every member covered, the daily drill, the courts, the workers, the backup.'),
      ('A daily drill', 'Guardian plants fake scams every day to prove it still catches them.'),
      ('Fix what is missing', 'Anything not covered comes with the next step to fix it.'),
    ]),
    Feature('transparency', 'What Guardian keeps', 'The last 30 days, and what is stored', Icons.fact_check_outlined, 'transparency', [
      ('In numbers', 'What was checked, blocked and sent to you in the last 30 days.'),
      ('What is kept', 'Every kind of record and how long it is kept.'),
      ('Purchases', 'Shop, amount and category for budgeting, 13 months. Never card numbers.'),
    ]),
    Feature('corrections', 'Corrections', 'Report a miss or a false alarm', Icons.rate_review_outlined, 'corrections', [
      ('Something got through?', 'Report a scam that was missed.'),
      ('A false alarm?', 'Tell Guardian it was safe.'),
      ('See what was done', 'Every report gets an answer.'),
    ]),
  ]),
];

class ExploreTab extends StatelessWidget {
  final void Function(String route) open;
  final bool canManage;
  /// Part 10: false when the household does not run the Money app; the card that opens it is left out.
  final bool showMoney;
  const ExploreTab({super.key, required this.open, this.canManage = true, this.showMoney = true});

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return SafeArea(child: PageBody(children: [
      const PageHeader('Explore', subtitle: 'Everything Guardian can do, and how'),
      const SizedBox(height: Gap.l),
      TileGrid(min: 340, children: [
        G2Card(onTap: () => open('ask'), color: cs.primaryContainer, border: Colors.transparent, child: Row(children: [
          Container(padding: const EdgeInsets.all(12), decoration: BoxDecoration(color: cs.primary, borderRadius: BorderRadius.circular(16)),
              child: Icon(Icons.chat_bubble_outline, color: cs.onPrimary)),
          const SizedBox(width: Gap.m),
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text('Ask Guardian', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800, color: cs.onPrimaryContainer)),
            Text('"Is this text a scam?" "Why was that site blocked?"', style: t.bodyMedium?.copyWith(color: cs.onPrimaryContainer)),
          ])),
          Icon(Icons.arrow_forward, color: cs.onPrimaryContainer),
        ])),
        if (showMoney) G2Card(key: const ValueKey('explore-money'), onTap: () => open('money'), child: Row(children: [
          Container(padding: const EdgeInsets.all(12), decoration: BoxDecoration(color: Level.notify.ink(context), borderRadius: BorderRadius.circular(16)),
              child: Icon(Icons.account_balance_wallet_outlined, color: cs.surface)),
          const SizedBox(width: Gap.m),
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text('Guardian Money', style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
            Text('Approvals, budget, cards and assistants: their own app', style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
          ])),
          const Icon(Icons.open_in_new),
        ])),
      ]),
      for (final g in kFeatureMap) ...[
        G2Section(g.name, trailing: Icon(g.icon, color: g.color(context))),
        TileGrid(min: 200, children: [for (final f in g.features) FeatureCard(f: f, color: g.color(context), onTap: () => showTour(context, f, g.color(context), open))]),
      ],
      const G2Section('Your Guardian'),
      G2Card(padding: const EdgeInsets.symmetric(horizontal: Gap.m, vertical: Gap.s), child: Column(children: [
        G2Row(leading: IconTile(Icons.tune, color: cs.primary, size: 40), title: 'Settings', subtitle: 'Link this phone, protections, child\'s phone, updates, privacy',
            trailing: const Icon(Icons.chevron_right), onTap: () => open('settings')),
        if (canManage) G2Row(leading: IconTile(Icons.admin_panel_settings_outlined, color: cs.tertiary, size: 40), title: 'Manage',
            subtitle: 'For the household admin: the detection log, lists, users, routers and approval limits', trailing: const Icon(Icons.chevron_right), onTap: () => open('manage')),
        G2Row(leading: IconTile(Icons.insights_outlined, color: cs.secondary, size: 40), title: 'This week in numbers',
            subtitle: 'Threats stopped, scam calls caught, what scammers tried', trailing: const Icon(Icons.chevron_right), onTap: () => open('overview')),
        G2Row(leading: IconTile(Icons.replay, color: cs.onSurfaceVariant, size: 40), title: 'Answer the first questions again',
            subtitle: 'Who this phone is for, your goals, who signs off', trailing: const Icon(Icons.chevron_right), onTap: () => open('onboarding')),
      ])),
    ]));
  }
}

class FeatureCard extends StatelessWidget {
  final Feature f; final Color color; final VoidCallback onTap;
  const FeatureCard({super.key, required this.f, required this.color, required this.onTap});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    return G2Card(onTap: onTap, padding: const EdgeInsets.all(Gap.l), child: Row(children: [
      IconTile(f.icon, color: color, size: 42), const SizedBox(width: Gap.m),
      Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(f.name, style: t.titleSmall?.copyWith(fontWeight: FontWeight.w800)),
        Text(f.line, style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant), maxLines: 2, overflow: TextOverflow.ellipsis),
      ])),
      Icon(Icons.play_circle_outline, color: color),
    ]));
  }
}

/// The three-step tour. The last step opens the feature.
Future<void> showTour(BuildContext context, Feature f, Color color, void Function(String route) open) => showModalBottomSheet(context: context, isScrollControlled: true,
    showDragHandle: true, builder: (_) => TourSheet(feature: f, color: color, onOpen: () { Navigator.pop(context); open(f.route); }));

class TourSheet extends StatefulWidget {
  final Feature feature; final Color color; final VoidCallback onOpen; final int initialStep;
  const TourSheet({super.key, required this.feature, required this.color, required this.onOpen, this.initialStep = 0});
  @override
  State<TourSheet> createState() => _TourSheetState();
}

class _TourSheetState extends State<TourSheet> {
  late int step = widget.initialStep;
  late final ctl = PageController(initialPage: widget.initialStep);
  @override
  void dispose() { ctl.dispose(); super.dispose(); }
  void _go(int i) { setState(() => step = i); ctl.animateToPage(i, duration: motion(context, 320), curve: Curves.easeOutCubic); }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final cs = Theme.of(context).colorScheme;
    final f = widget.feature; final last = step == f.tour.length - 1;
    return SafeArea(child: Padding(padding: const EdgeInsets.fromLTRB(Gap.xl, 0, Gap.xl, Gap.xl), child: Column(mainAxisSize: MainAxisSize.min, children: [
      Row(children: [
        IconTile(f.icon, color: widget.color, size: 36), const SizedBox(width: Gap.m),
        Expanded(child: Text(f.name, style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800))),
        Text('${step + 1} of ${f.tour.length}', style: t.labelLarge?.copyWith(color: cs.onSurfaceVariant)),
      ]),
      const SizedBox(height: Gap.l),
      SizedBox(height: 230, child: PageView(controller: ctl, onPageChanged: (i) => setState(() => step = i), children: [
        for (var i = 0; i < f.tour.length; i++) SingleChildScrollView(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Container(width: 52, height: 52, alignment: Alignment.center, decoration: BoxDecoration(color: widget.color.withValues(alpha: .14), shape: BoxShape.circle),
              child: Text('${i + 1}', style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w900, color: widget.color))),
          const SizedBox(height: Gap.m),
          Text(f.tour[i].$1, style: t.headlineSmall?.copyWith(fontWeight: FontWeight.w800)),
          const SizedBox(height: Gap.s),
          Text(f.tour[i].$2, style: t.bodyLarge),
        ])),
      ])),
      Row(mainAxisAlignment: MainAxisAlignment.center, children: [
        for (var i = 0; i < f.tour.length; i++) AnimatedContainer(duration: motion(context, 200), margin: const EdgeInsets.all(3), width: i == step ? 22 : 8, height: 8,
            decoration: BoxDecoration(color: i == step ? widget.color : cs.outlineVariant, borderRadius: BorderRadius.circular(8))),
      ]),
      const SizedBox(height: Gap.l),
      Row(children: [
        if (step > 0) Expanded(child: OutlinedButton(onPressed: () => _go(step - 1), child: const Text('Back'))) else Expanded(child: TextButton(onPressed: widget.onOpen, child: const Text('Skip'))),
        const SizedBox(width: Gap.m),
        Expanded(child: FilledButton(onPressed: last ? widget.onOpen : () => _go(step + 1), child: Text(last ? 'Open it' : 'Next'))),
      ]),
    ])));
  }
}
