import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

/// Look and feel shared by every screen: sleek security-focused palette, crisp borders, and responsive surfaces.
const kSeed = Color(0xFF0F52BA);

/// Hero gradients: authoritative, modern security command-center colours that read clearly in light and dark.
const kProtected = [Color(0xFF0A192F), Color(0xFF0D7490)],
    kSetup = [Color(0xFF0F2942), Color(0xFF1D4ED8)],
    kOffline = [Color(0xFF334155), Color(0xFF475569)],
    kAlert = [Color(0xFFB91C1C), Color(0xFFD97706)];

class Lumina {
  static const teal = Color(0xFF2DD4BF);
  static const tealDeep = Color(0xFF0D9488);
  static const emerald = Color(0xFF10B981);
  static const indigo = Color(0xFF6366F1);
  static const cyan = Color(0xFF38BDF8);
  static const amber = Color(0xFFF59E0B);
  static const rose = Color(0xFFF43F5E);
  static const obsidian = Color(0xFF070B14);
  static const slateCard = Color(0xFF101829);
  static const slateElevated = Color(0xFF162238);
}

class Risk {
  static const danger = Color(0xFFDC2626),
      warning = Color(0xFFEA580C),
      caution = Color(0xFFD97706),
      ok = Color(0xFF10B981);
  static Color of(String level) => switch (level) {
        'danger' => danger,
        'warning' => warning,
        'caution' => caution,
        _ => ok,
      };
  static String levelFor(int score) =>
      score >= 75 ? 'danger' : score >= 50 ? 'warning' : score >= 25 ? 'caution' : 'clear';
}

ThemeData appTheme(Brightness b) {
  final dark = b == Brightness.dark;
  final rawScheme = ColorScheme.fromSeed(
    seedColor: kSeed,
    brightness: b,
    dynamicSchemeVariant: DynamicSchemeVariant.fidelity,
  );
  final scheme = rawScheme.copyWith(
    primary: dark ? const Color(0xFF38BDF8) : const Color(0xFF0F52BA),
    onPrimary: dark ? const Color(0xFF041322) : Colors.white,
    primaryContainer: dark ? const Color(0xFF112A46) : const Color(0xFFDBEAFE),
    onPrimaryContainer: dark ? const Color(0xFFE0F2FE) : const Color(0xFF0C2D57),
    secondary: dark ? const Color(0xFF2DD4BF) : const Color(0xFF0D9488),
    secondaryContainer: dark ? const Color(0xFF0D3331) : const Color(0xFFCCFBF1),
    onSecondaryContainer: dark ? const Color(0xFF99F6E4) : const Color(0xFF115E59),
    tertiary: dark ? const Color(0xFF818CF8) : const Color(0xFF4F46E5),
    tertiaryContainer: dark ? const Color(0xFF1E2249) : const Color(0xFFE0E7FF),
    onTertiaryContainer: dark ? const Color(0xFFE0E7FF) : const Color(0xFF312E81),
    surface: dark ? const Color(0xFF070B14) : const Color(0xFFF4F7FB),
    onSurface: dark ? const Color(0xFFF8FAFC) : const Color(0xFF0F172A),
    onSurfaceVariant: dark ? const Color(0xFF94A3B8) : const Color(0xFF475569),
    surfaceContainerLowest: dark ? const Color(0xFF0B111E) : Colors.white,
    surfaceContainerLow: dark ? const Color(0xFF0E1626) : const Color(0xFFF8FAFC),
    surfaceContainer: dark ? const Color(0xFF101829) : const Color(0xFFEEF2F8),
    surfaceContainerHigh: dark ? const Color(0xFF131D31) : Colors.white,
    surfaceContainerHighest: dark ? const Color(0xFF192640) : const Color(0xFFE2E8F0),
    outline: dark ? const Color(0xFF475569) : const Color(0xFF94A3B8),
    outlineVariant: dark ? const Color(0xFF1E2D4A) : const Color(0xFFDCE4F0),
  );
  final base = ThemeData(colorScheme: scheme, useMaterial3: true);
  final round = RoundedRectangleBorder(borderRadius: BorderRadius.circular(16));
  final button = base.textTheme.labelLarge?.copyWith(fontSize: 15.5, fontWeight: FontWeight.w700, letterSpacing: 0.1);
  return base.copyWith(
    scaffoldBackgroundColor: scheme.surface,
    splashFactory: InkSparkle.splashFactory,
    appBarTheme: AppBarTheme(
      backgroundColor: scheme.surface,
      surfaceTintColor: Colors.transparent,
      centerTitle: false,
      titleTextStyle: base.textTheme.titleLarge?.copyWith(
        color: scheme.onSurface,
        fontWeight: FontWeight.w800,
        letterSpacing: -0.3,
      ),
    ),
    cardTheme: CardThemeData(
      elevation: 0,
      color: scheme.surfaceContainerHigh,
      margin: EdgeInsets.zero,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(20),
        side: BorderSide(color: scheme.outlineVariant),
      ),
    ),
    filledButtonTheme: FilledButtonThemeData(
      style: FilledButton.styleFrom(
        shape: round,
        minimumSize: const Size(0, 50),
        padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 12),
        textStyle: button,
        elevation: 0,
      ),
    ),
    outlinedButtonTheme: OutlinedButtonThemeData(
      style: OutlinedButton.styleFrom(
        shape: round,
        minimumSize: const Size(0, 50),
        padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 12),
        side: BorderSide(color: scheme.outlineVariant, width: 1.4),
        textStyle: button,
      ),
    ),
    inputDecorationTheme: InputDecorationTheme(
      filled: true,
      fillColor: dark ? scheme.surfaceContainerHighest.withValues(alpha: 0.65) : Colors.white,
      contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 15),
      border: OutlineInputBorder(
        borderRadius: BorderRadius.circular(14),
        borderSide: BorderSide(color: scheme.outlineVariant),
      ),
      enabledBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(14),
        borderSide: BorderSide(color: scheme.outlineVariant),
      ),
      focusedBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(14),
        borderSide: BorderSide(color: scheme.primary, width: 1.8),
      ),
    ),
    navigationBarTheme: NavigationBarThemeData(
      height: 70,
      elevation: 0,
      backgroundColor: dark ? const Color(0xFF0A101D) : Colors.white,
      surfaceTintColor: Colors.transparent,
      indicatorColor: scheme.primaryContainer,
      labelBehavior: NavigationDestinationLabelBehavior.alwaysShow,
      labelTextStyle: WidgetStateProperty.resolveWith((states) {
        final selected = states.contains(WidgetState.selected);
        return TextStyle(
          fontSize: 12,
          fontWeight: selected ? FontWeight.w800 : FontWeight.w600,
          color: selected ? scheme.primary : scheme.onSurfaceVariant,
        );
      }),
    ),
    dialogTheme: DialogThemeData(
      backgroundColor: dark ? const Color(0xFF101829) : Colors.white,
      surfaceTintColor: Colors.transparent,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(24),
        side: BorderSide(color: scheme.outlineVariant),
      ),
    ),
    bottomSheetTheme: BottomSheetThemeData(
      backgroundColor: dark ? const Color(0xFF101829) : Colors.white,
      surfaceTintColor: Colors.transparent,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(26)),
      ),
    ),
  );
}

/// Slightly larger type than the system asks for (never smaller): most of the people this protects are older.
Widget largerText(BuildContext context, Widget? child) {
  final mq = MediaQuery.of(context);
  return MediaQuery(
    data: mq.copyWith(textScaler: mq.textScaler.clamp(minScaleFactor: 1.06, maxScaleFactor: 1.6)),
    child: child ?? const SizedBox.shrink(),
  );
}

/// A rounded tonal surface with a crisp security border. The building block of every screen.
class Panel extends StatelessWidget {
  final Widget child;
  final Color? color;
  final VoidCallback? onTap;
  final EdgeInsets padding;
  const Panel({
    super.key,
    required this.child,
    this.color,
    this.onTap,
    this.padding = const EdgeInsets.all(18),
  });
  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return Material(
      color: color ?? cs.surfaceContainerHigh,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(20),
        side: BorderSide(color: cs.outlineVariant.withValues(alpha: color != null ? 0.45 : 0.85)),
      ),
      clipBehavior: Clip.antiAlias,
      child: InkWell(
        onTap: onTap == null
            ? null
            : () {
                HapticFeedback.selectionClick();
                onTap!();
              },
        child: Padding(padding: padding, child: child),
      ),
    );
  }
}

class SectionHeader extends StatelessWidget {
  final String title;
  final String? action;
  final VoidCallback? onAction;
  const SectionHeader(this.title, {super.key, this.action, this.onAction});
  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.fromLTRB(4, 22, 0, 10),
        child: Row(
          children: [
            Expanded(
              child: Text(
                title,
                style: Theme.of(context).textTheme.titleMedium?.copyWith(
                      fontWeight: FontWeight.w800,
                      letterSpacing: -0.1,
                    ),
              ),
            ),
            if (action != null) TextButton(onPressed: onAction, child: Text(action!)),
          ],
        ),
      );
}

class Pill extends StatelessWidget {
  final String text;
  final Color color;
  final IconData? icon;
  const Pill(this.text, {super.key, required this.color, this.icon});
  @override
  Widget build(BuildContext context) => Container(
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
        decoration: BoxDecoration(
          color: color.withValues(alpha: .14),
          borderRadius: BorderRadius.circular(999),
          border: Border.all(color: color.withValues(alpha: .32)),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            if (icon != null)
              Padding(
                padding: const EdgeInsets.only(right: 5),
                child: Icon(icon, size: 15, color: color),
              ),
            Text(text, style: TextStyle(color: color, fontWeight: FontWeight.w800, fontSize: 12.5)),
          ],
        ),
      );
}

class StatTile extends StatelessWidget {
  final IconData icon;
  final String value, label;
  final Color? color;
  final VoidCallback? onTap;
  const StatTile({
    super.key,
    required this.icon,
    required this.value,
    required this.label,
    this.color,
    this.onTap,
  });
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final c = color ?? Theme.of(context).colorScheme.primary;
    return Panel(
      onTap: onTap,
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Container(
            padding: const EdgeInsets.all(8),
            decoration: BoxDecoration(
              color: c.withValues(alpha: .14),
              borderRadius: BorderRadius.circular(12),
              border: Border.all(color: c.withValues(alpha: .25)),
            ),
            child: Icon(icon, size: 20, color: c),
          ),
          const SizedBox(height: 12),
          FittedBox(
            fit: BoxFit.scaleDown,
            alignment: Alignment.centerLeft,
            child: Text(value, style: t.headlineMedium?.copyWith(fontWeight: FontWeight.w800, height: 1)),
          ),
          const SizedBox(height: 4),
          Text(
            label,
            style: t.bodySmall?.copyWith(color: Theme.of(context).colorScheme.onSurfaceVariant, fontWeight: FontWeight.w600),
            maxLines: 2,
            overflow: TextOverflow.ellipsis,
          ),
        ],
      ),
    );
  }
}

/// Seven small bars, the last one (today) at full strength.
class WeekBars extends StatelessWidget {
  final List<int> values;
  final List<String> labels;
  final Color color;
  const WeekBars({super.key, required this.values, required this.labels, required this.color});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final top = values.fold(1, (a, b) => b > a ? b : a);
    return SizedBox(
      height: 132,
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.end,
        children: [
          for (var i = 0; i < values.length; i++)
            Expanded(
              child: Column(
                mainAxisAlignment: MainAxisAlignment.end,
                children: [
                  Text(compact(values[i]), style: t.labelSmall),
                  const SizedBox(height: 4),
                  AnimatedContainer(
                    duration: const Duration(milliseconds: 260),
                    curve: Curves.easeOutCubic,
                    height: values[i] == 0 ? 4 : 8 + 72 * values[i] / top,
                    margin: const EdgeInsets.symmetric(horizontal: 7),
                    decoration: BoxDecoration(
                      color: color.withValues(alpha: i == values.length - 1 ? 1 : .42),
                      borderRadius: BorderRadius.circular(8),
                    ),
                  ),
                  const SizedBox(height: 8),
                  Text(labels[i], style: t.labelMedium?.copyWith(color: Theme.of(context).colorScheme.onSurfaceVariant)),
                ],
              ),
            ),
        ],
      ),
    );
  }
}

/// A labelled horizontal bar, for "what scammers tried".
class ShareBar extends StatelessWidget {
  final String label;
  final int value, top;
  final Color color;
  const ShareBar({super.key, required this.label, required this.value, required this.top, required this.color});
  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.only(bottom: 12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Expanded(child: Text(label, maxLines: 1, overflow: TextOverflow.ellipsis)),
                Text('$value', style: const TextStyle(fontWeight: FontWeight.w700)),
              ],
            ),
            const SizedBox(height: 6),
            ClipRRect(
              borderRadius: BorderRadius.circular(6),
              child: LinearProgressIndicator(
                value: top == 0 ? 0 : value / top,
                minHeight: 8,
                color: color,
                backgroundColor: color.withValues(alpha: .15),
              ),
            ),
          ],
        ),
      );
}

String compact(num n) => n >= 1000000
    ? '${(n / 1000000).toStringAsFixed(1)}M'
    : n >= 10000
        ? '${(n / 1000).round()}k'
        : n >= 1000
            ? '${(n / 1000).toStringAsFixed(1)}k'
            : '${n.round()}';

/// "just now", "5 min ago", "3 h ago", "2 d ago" from seconds since the epoch.
String timeAgo(num? ts) {
  if (ts == null) return 'never';
  final s = DateTime.now().millisecondsSinceEpoch / 1000 - ts;
  if (s < 90) return 'just now';
  if (s < 3600) return '${(s / 60).round()} min ago';
  if (s < 86400) return '${(s / 3600).round()} h ago';
  return '${(s / 86400).round()} d ago';
}
