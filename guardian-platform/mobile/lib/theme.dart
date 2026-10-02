import 'package:flutter/material.dart';

/// Look and feel shared by every screen: one seed colour, soft tonal surfaces, large rounded panels.
const kSeed = Color(0xFF3B5BDB);

/// Hero gradients: fixed brand colours, so the first thing on screen reads the same in light and dark.
const kProtected = [Color(0xFF3B5BDB), Color(0xFF7048E8)], kSetup = [Color(0xFF1C7ED6), Color(0xFF3B5BDB)],
    kOffline = [Color(0xFF5C677D), Color(0xFF7D8597)], kAlert = [Color(0xFFD23B34), Color(0xFFDD6B20)];

class Risk {
  static const danger = Color(0xFFD23B34), warning = Color(0xFFDD6B20), caution = Color(0xFFB7860B), ok = Color(0xFF2E9E62);
  static Color of(String level) => switch (level) { 'danger' => danger, 'warning' => warning, 'caution' => caution, _ => ok };
  static String levelFor(int score) => score >= 75 ? 'danger' : score >= 50 ? 'warning' : score >= 25 ? 'caution' : 'clear';
}

ThemeData appTheme(Brightness b) {
  final scheme = ColorScheme.fromSeed(seedColor: kSeed, brightness: b, dynamicSchemeVariant: DynamicSchemeVariant.vibrant);
  final base = ThemeData(colorScheme: scheme, useMaterial3: true);
  final round = RoundedRectangleBorder(borderRadius: BorderRadius.circular(18));
  final button = base.textTheme.labelLarge?.copyWith(fontSize: 16, fontWeight: FontWeight.w700);
  return base.copyWith(
    scaffoldBackgroundColor: scheme.surface,
    appBarTheme: AppBarTheme(backgroundColor: scheme.surface, surfaceTintColor: Colors.transparent, centerTitle: false),
    cardTheme: CardThemeData(elevation: 0, color: scheme.surfaceContainerHigh, margin: EdgeInsets.zero,
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(24))),
    filledButtonTheme: FilledButtonThemeData(style: FilledButton.styleFrom(shape: round, minimumSize: const Size(0, 52),
        textStyle: button)),
    outlinedButtonTheme: OutlinedButtonThemeData(style: OutlinedButton.styleFrom(shape: round, minimumSize: const Size(0, 52),
        textStyle: button)),
    inputDecorationTheme: InputDecorationTheme(filled: true, fillColor: scheme.surfaceContainerHighest,
        border: OutlineInputBorder(borderRadius: BorderRadius.circular(16), borderSide: BorderSide.none)),
    navigationBarTheme: NavigationBarThemeData(height: 72, backgroundColor: scheme.surfaceContainer, indicatorColor: scheme.primaryContainer,
        labelBehavior: NavigationDestinationLabelBehavior.alwaysShow),
    dialogTheme: DialogThemeData(shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(28))),
    bottomSheetTheme: BottomSheetThemeData(backgroundColor: scheme.surfaceContainerLow,
        shape: const RoundedRectangleBorder(borderRadius: BorderRadius.vertical(top: Radius.circular(28)))),
  );
}

/// Slightly larger type than the system asks for (never smaller): most of the people this protects are older.
Widget largerText(BuildContext context, Widget? child) {
  final mq = MediaQuery.of(context);
  return MediaQuery(data: mq.copyWith(textScaler: mq.textScaler.clamp(minScaleFactor: 1.06, maxScaleFactor: 1.6)), child: child ?? const SizedBox.shrink());
}

/// A rounded tonal surface. The building block of every screen.
class Panel extends StatelessWidget {
  final Widget child; final Color? color; final VoidCallback? onTap; final EdgeInsets padding;
  const Panel({super.key, required this.child, this.color, this.onTap, this.padding = const EdgeInsets.all(18)});
  @override
  Widget build(BuildContext context) => Material(
    color: color ?? Theme.of(context).colorScheme.surfaceContainerHigh, borderRadius: BorderRadius.circular(24), clipBehavior: Clip.antiAlias,
    child: InkWell(onTap: onTap, child: Padding(padding: padding, child: child)));
}

class SectionHeader extends StatelessWidget {
  final String title; final String? action; final VoidCallback? onAction;
  const SectionHeader(this.title, {super.key, this.action, this.onAction});
  @override
  Widget build(BuildContext context) => Padding(padding: const EdgeInsets.fromLTRB(4, 24, 0, 10), child: Row(children: [
    Expanded(child: Text(title, style: Theme.of(context).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w700))),
    if (action != null) TextButton(onPressed: onAction, child: Text(action!)),
  ]));
}

class Pill extends StatelessWidget {
  final String text; final Color color; final IconData? icon;
  const Pill(this.text, {super.key, required this.color, this.icon});
  @override
  Widget build(BuildContext context) => Container(
    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
    decoration: BoxDecoration(color: color.withValues(alpha: .16), borderRadius: BorderRadius.circular(999)),
    child: Row(mainAxisSize: MainAxisSize.min, children: [
      if (icon != null) Padding(padding: const EdgeInsets.only(right: 5), child: Icon(icon, size: 15, color: color)),
      Text(text, style: TextStyle(color: color, fontWeight: FontWeight.w700, fontSize: 13)),
    ]));
}

class StatTile extends StatelessWidget {
  final IconData icon; final String value, label; final Color? color; final VoidCallback? onTap;
  const StatTile({super.key, required this.icon, required this.value, required this.label, this.color, this.onTap});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final c = color ?? Theme.of(context).colorScheme.primary;
    return Panel(onTap: onTap, padding: const EdgeInsets.all(16), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Container(padding: const EdgeInsets.all(8), decoration: BoxDecoration(color: c.withValues(alpha: .15), borderRadius: BorderRadius.circular(12)),
          child: Icon(icon, size: 20, color: c)),
      const SizedBox(height: 12),
      FittedBox(fit: BoxFit.scaleDown, alignment: Alignment.centerLeft,
          child: Text(value, style: t.headlineMedium?.copyWith(fontWeight: FontWeight.w800, height: 1))),
      const SizedBox(height: 4),
      Text(label, style: t.bodySmall?.copyWith(color: Theme.of(context).colorScheme.onSurfaceVariant), maxLines: 2, overflow: TextOverflow.ellipsis),
    ]));
  }
}

/// Seven small bars, the last one (today) at full strength.
class WeekBars extends StatelessWidget {
  final List<int> values; final List<String> labels; final Color color;
  const WeekBars({super.key, required this.values, required this.labels, required this.color});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme; final top = values.fold(1, (a, b) => b > a ? b : a);
    return SizedBox(height: 132, child: Row(crossAxisAlignment: CrossAxisAlignment.end, children: [
      for (var i = 0; i < values.length; i++) Expanded(child: Column(mainAxisAlignment: MainAxisAlignment.end, children: [
        Text(compact(values[i]), style: t.labelSmall),
        const SizedBox(height: 4),
        AnimatedContainer(duration: const Duration(milliseconds: 350), curve: Curves.easeOutCubic,
            height: values[i] == 0 ? 4 : 8 + 72 * values[i] / top, margin: const EdgeInsets.symmetric(horizontal: 7),
            decoration: BoxDecoration(color: color.withValues(alpha: i == values.length - 1 ? 1 : .4), borderRadius: BorderRadius.circular(8))),
        const SizedBox(height: 8),
        Text(labels[i], style: t.labelMedium?.copyWith(color: Theme.of(context).colorScheme.onSurfaceVariant)),
      ])),
    ]));
  }
}

/// A labelled horizontal bar, for "what scammers tried".
class ShareBar extends StatelessWidget {
  final String label; final int value, top; final Color color;
  const ShareBar({super.key, required this.label, required this.value, required this.top, required this.color});
  @override
  Widget build(BuildContext context) => Padding(padding: const EdgeInsets.only(bottom: 12), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
    Row(children: [Expanded(child: Text(label, maxLines: 1, overflow: TextOverflow.ellipsis)), Text('$value', style: const TextStyle(fontWeight: FontWeight.w700))]),
    const SizedBox(height: 6),
    ClipRRect(borderRadius: BorderRadius.circular(6), child: LinearProgressIndicator(value: top == 0 ? 0 : value / top, minHeight: 8,
        color: color, backgroundColor: color.withValues(alpha: .15))),
  ]));
}

String compact(num n) => n >= 1000000 ? '${(n / 1000000).toStringAsFixed(1)}M' : n >= 10000 ? '${(n / 1000).round()}k'
    : n >= 1000 ? '${(n / 1000).toStringAsFixed(1)}k' : '${n.round()}';

/// "just now", "5 min ago", "3 h ago", "2 d ago" from seconds since the epoch.
String timeAgo(num? ts) {
  if (ts == null) return 'never';
  final s = DateTime.now().millisecondsSinceEpoch / 1000 - ts;
  if (s < 90) return 'just now';
  if (s < 3600) return '${(s / 60).round()} min ago';
  if (s < 86400) return '${(s / 3600).round()} h ago';
  return '${(s / 86400).round()} d ago';
}
