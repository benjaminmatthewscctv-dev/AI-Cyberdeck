// Guardian 2 shell. Build 17 split the app in two, four tabs each: Security Center (Today · Protect · Family · Explore)
// and Guardian Money (Home · Budget · Family · More). A bottom bar on phones, a rail on tablets and wide windows. Visited tabs stay mounted in a lazy IndexedStack so switching tabs is instantaneous (0ms).
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

class ShellTab {
  final String label; final IconData icon, selected; final int badge;
  const ShellTab(this.label, this.icon, this.selected, {this.badge = 0});
}

/// Security Center's tabs.
List<ShellTab> guardianTabs({int family = 0}) => [
  const ShellTab('Today', Icons.wb_sunny_outlined, Icons.wb_sunny),
  const ShellTab('Protect', Icons.shield_outlined, Icons.shield),
  ShellTab('Family', Icons.diversity_3_outlined, Icons.diversity_3, badge: family),
  const ShellTab('Explore', Icons.explore_outlined, Icons.explore),
];

/// Guardian Money's tabs: [waiting] (purchases waiting for this phone's own OK) badges Home, [family] (family purchases
/// waiting for this phone as a verifier) badges Family.
List<ShellTab> moneyTabs({int waiting = 0, int family = 0}) => [
  ShellTab('Home', Icons.account_balance_wallet_outlined, Icons.account_balance_wallet, badge: waiting),
  const ShellTab('Budget', Icons.savings_outlined, Icons.savings),
  ShellTab('Family', Icons.diversity_3_outlined, Icons.diversity_3, badge: family),
  const ShellTab('More', Icons.grid_view_outlined, Icons.grid_view),
];

class GuardianShell extends StatefulWidget {
  final int index; final ValueChanged<int> onSelect; final List<Widget> pages; final List<ShellTab> tabs;
  /// The mark at the top of the rail on wide screens: the shield for Security Center, the wallet for Guardian Money.
  final IconData mark;
  const GuardianShell({super.key, required this.index, required this.onSelect, required this.pages, required this.tabs,
      this.mark = Icons.shield_rounded});

  @override
  State<GuardianShell> createState() => _GuardianShellState();
}

class _GuardianShellState extends State<GuardianShell> {
  late final Set<int> _visited = {widget.index};

  @override
  void didUpdateWidget(GuardianShell oldWidget) {
    super.didUpdateWidget(oldWidget);
    _visited.add(widget.index);
  }

  void _handleSelect(int i) {
    if (i != widget.index) HapticFeedback.selectionClick();
    _visited.add(i);
    widget.onSelect(i);
  }

  Widget _icon(ShellTab t, bool sel) {
    final i = Icon(sel ? t.selected : t.icon, size: 22);
    return t.badge > 0 ? Badge(label: Text('${t.badge}'), child: i) : i;
  }

  @override
  Widget build(BuildContext context) {
    _visited.add(widget.index);
    final cs = Theme.of(context).colorScheme;
    final page = IndexedStack(
      index: widget.index,
      children: [
        for (var i = 0; i < widget.pages.length; i++)
          _visited.contains(i) ? KeyedSubtree(key: ValueKey(i), child: widget.pages[i]) : const SizedBox.shrink(),
      ],
    );
    final wide = MediaQuery.sizeOf(context).width >= 840;
    if (!wide) {
      return Scaffold(
        body: page,
        bottomNavigationBar: DecoratedBox(
          decoration: BoxDecoration(border: Border(top: BorderSide(color: cs.outlineVariant.withValues(alpha: .8)))),
          child: NavigationBar(
            selectedIndex: widget.index,
            onDestinationSelected: _handleSelect,
            destinations: [
              for (final t in widget.tabs)
                NavigationDestination(icon: _icon(t, false), selectedIcon: _icon(t, true), label: t.label, tooltip: t.label),
            ],
          ),
        ),
      );
    }
    return Scaffold(body: Row(children: [
      NavigationRail(
        selectedIndex: widget.index,
        onDestinationSelected: _handleSelect,
        labelType: NavigationRailLabelType.all,
        backgroundColor: cs.surfaceContainer,
        groupAlignment: -.85,
        minWidth: 94,
        leading: Padding(
          padding: const EdgeInsets.only(top: 18, bottom: 24),
          child: Container(
            padding: const EdgeInsets.all(11),
            decoration: BoxDecoration(
              gradient: LinearGradient(begin: Alignment.topLeft, end: Alignment.bottomRight, colors: [cs.primary, cs.secondary]),
              borderRadius: BorderRadius.circular(14),
              boxShadow: [BoxShadow(color: cs.primary.withValues(alpha: .3), blurRadius: 12, offset: const Offset(0, 4))],
            ),
            child: Icon(widget.mark, color: cs.onPrimary, size: 22),
          ),
        ),
        destinations: [
          for (final t in widget.tabs)
            NavigationRailDestination(icon: _icon(t, false), selectedIcon: _icon(t, true), label: Text(t.label)),
        ],
      ),
      VerticalDivider(width: 1, color: cs.outlineVariant.withValues(alpha: .8)),
      Expanded(child: page),
    ]));
  }
}
