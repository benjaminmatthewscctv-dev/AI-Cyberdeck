// Guardian 2 shell: five tabs (Today · Money · Protect · Family · Explore). A bottom bar on phones, a rail on
// tablets and wide windows. The page change is a short fade (none under "reduce motion").
import 'package:flutter/material.dart';
import 'ui.dart';

class ShellTab {
  final String label; final IconData icon, selected; final int badge;
  const ShellTab(this.label, this.icon, this.selected, {this.badge = 0});
}

List<ShellTab> guardianTabs({int money = 0, int family = 0}) => [
  const ShellTab('Today', Icons.wb_sunny_outlined, Icons.wb_sunny),
  ShellTab('Money', Icons.account_balance_wallet_outlined, Icons.account_balance_wallet, badge: money),
  const ShellTab('Protect', Icons.shield_outlined, Icons.shield),
  ShellTab('Family', Icons.diversity_3_outlined, Icons.diversity_3, badge: family),
  const ShellTab('Explore', Icons.explore_outlined, Icons.explore),
];

class GuardianShell extends StatelessWidget {
  final int index; final ValueChanged<int> onSelect; final List<Widget> pages; final List<ShellTab> tabs;
  const GuardianShell({super.key, required this.index, required this.onSelect, required this.pages, required this.tabs});

  Widget _icon(ShellTab t, bool sel) {
    final i = Icon(sel ? t.selected : t.icon);
    return t.badge > 0 ? Badge(label: Text('${t.badge}'), child: i) : i;
  }

  @override
  Widget build(BuildContext context) {
    final page = AnimatedSwitcher(duration: motion(context, 220), switchInCurve: Curves.easeOut, switchOutCurve: Curves.easeIn,
        child: KeyedSubtree(key: ValueKey(index), child: pages[index]));
    final wide = MediaQuery.sizeOf(context).width >= 840;
    if (!wide) {
      return Scaffold(body: page, bottomNavigationBar: NavigationBar(selectedIndex: index, onDestinationSelected: onSelect, destinations: [
        for (final t in tabs) NavigationDestination(icon: _icon(t, false), selectedIcon: _icon(t, true), label: t.label, tooltip: t.label),
      ]));
    }
    final cs = Theme.of(context).colorScheme;
    return Scaffold(body: Row(children: [
      NavigationRail(selectedIndex: index, onDestinationSelected: onSelect, labelType: NavigationRailLabelType.all, backgroundColor: cs.surfaceContainer,
        groupAlignment: -.85, minWidth: 92,
        leading: Padding(padding: const EdgeInsets.only(top: Gap.l, bottom: Gap.xl), child: Container(padding: const EdgeInsets.all(10),
            decoration: BoxDecoration(color: cs.primary, borderRadius: BorderRadius.circular(16)), child: Icon(Icons.shield, color: cs.onPrimary))),
        destinations: [for (final t in tabs) NavigationRailDestination(icon: _icon(t, false), selectedIcon: _icon(t, true), label: Text(t.label))]),
      const VerticalDivider(width: 1),
      Expanded(child: page),
    ]));
  }
}
