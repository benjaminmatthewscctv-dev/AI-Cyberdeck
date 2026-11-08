// Guardian 2 UI kit: sleek, high-contrast, security-focused building blocks with instant tactile feedback,
// smooth 120Hz scrolling, and large-type readability; animations shrink to nothing under "reduce motion".
import 'dart:async';
import 'dart:io';
import 'dart:math' as math;
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:http/http.dart' as http;
import '../api.dart' show ApiError;
import 'levels.dart';

/// Spacing scale (4-pt grid).
class Gap {
  static const xs = 4.0, s = 8.0, m = 12.0, l = 16.0, xl = 24.0, xxl = 32.0;
}

/// True when the type is set large (about 140% and up): rows of "title + badge + amount" stack instead of squeezing.
bool largeText(BuildContext context) => (MediaQuery.maybeTextScalerOf(context) ?? TextScaler.noScaling).scale(10) >= 14;

/// True when the person asked the system for less motion.
bool reduceMotion(BuildContext context) => MediaQuery.maybeOf(context)?.disableAnimations ?? false;
Duration motion(BuildContext context, int ms) => reduceMotion(context) ? Duration.zero : Duration(milliseconds: ms);

/// The one sentence for "the node at home can't be reached". Every screen says it the same way.
const kOfflineLine = "Guardian at home isn't answering right now. Your internet still works.";
const _kGenericError = 'That did not work just now. Try again in a minute.';

/// True when [e] means the node did not answer (no network path, a timeout, the PC is off or restarting).
/// [e] may be an exception or a message already passed through [plainError].
bool isOffline(Object? e) {
  if (e == null) return false;
  if (e is TimeoutException || e is SocketException || e is HandshakeException || e is http.ClientException) return true;
  if (e is ApiError) {
    if (e.status != null) return e.status! >= 502 && e.status! <= 504;
    return _offlineWords(e.message);
  }
  if (e is String) return e == kOfflineLine || _offlineWords(e);
  return false;
}

bool _offlineWords(String m) {
  final s = m.toLowerCase();
  return s.contains('did not answer') || s.contains('node answered') || s.contains('not answering') || s.contains('not reachable');
}

/// Words a person can read for any failure: the node's own calm message when it sent one, the offline line when it
/// could not be reached, and a plain fallback otherwise. Never an exception class, a stack or a raw status code.
String plainError(Object? e) {
  if (e == null) return '';
  if (isOffline(e)) return kOfflineLine;
  final String m;
  if (e is ApiError) {
    m = e.message.trim();
  } else if (e is String) {
    m = e.trim();
  } else {
    return _kGenericError;
  }
  if (m.isEmpty || RegExp(r'^(Server error|HTTP) ?\d+').hasMatch(m) || m.startsWith('{') || m.startsWith('[') ||
      RegExp(r'Exception|Error:|#\d+ |\.dart\b|<!DOCTYPE|<html').hasMatch(m)) {
    return _kGenericError;
  }
  return m;
}

/// The single loading / error / offline vocabulary used across the app.
///
/// Full-page: [ErrorState] (big, centred, with "Try again"). Inline: [ErrorNote] (one calm line inside a card or form).
class ErrorState extends StatelessWidget {
  final Object? error;
  final VoidCallback? onRetry;
  const ErrorState({super.key, required this.error, this.onRetry});
  @override
  Widget build(BuildContext context) {
    final offline = isOffline(error);
    return G2Card(
      child: EmptyState(
        icon: offline ? Icons.cloud_off_outlined : Icons.info_outline,
        title: offline ? kOfflineLine : plainError(error),
        body: offline ? 'Protection on this phone keeps working. Guardian will catch up when the PC at home is back.' : null,
        action: onRetry == null ? null : 'Try again',
        onAction: onRetry,
      ),
    );
  }
}

/// One calm line for a failure inside a card, sheet or form, with an optional "Try again".
class ErrorNote extends StatelessWidget {
  final Object? error;
  final VoidCallback? onRetry;
  final EdgeInsetsGeometry padding;
  const ErrorNote(this.error, {super.key, this.onRetry, this.padding = const EdgeInsets.only(top: Gap.m)});
  @override
  Widget build(BuildContext context) {
    if (error == null) return const SizedBox.shrink();
    final offline = isOffline(error);
    final ink = Level.confirm.ink(context);
    final t = Theme.of(context).textTheme;
    return Padding(
      padding: padding,
      child: Semantics(
        liveRegion: true,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Padding(
                  padding: const EdgeInsets.only(top: 2),
                  child: Icon(offline ? Icons.cloud_off_outlined : Icons.info_outline, size: 20, color: ink),
                ),
                const SizedBox(width: Gap.s),
                Expanded(child: Text(plainError(error), style: t.bodyMedium?.copyWith(color: ink, fontWeight: FontWeight.w600))),
              ],
            ),
            if (onRetry != null)
              Align(
                alignment: Alignment.centerLeft,
                child: TextButton.icon(onPressed: onRetry, icon: const Icon(Icons.refresh, size: 18), label: const Text('Try again')),
              ),
          ],
        ),
      ),
    );
  }
}

/// A calm full-width loading placeholder: two skeleton cards (motionless under "reduce motion").
class LoadingState extends StatelessWidget {
  final int cards;
  const LoadingState({super.key, this.cards = 2});
  @override
  Widget build(BuildContext context) => Semantics(
        label: 'Loading',
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            for (var i = 0; i < cards; i++) ...[if (i > 0) const SizedBox(height: Gap.m), Skeleton.card()],
          ],
        ),
      );
}

/// An elevated security card: the surface of every G2 block.
class G2Card extends StatelessWidget {
  final Widget child;
  final VoidCallback? onTap;
  final Color? color;
  final EdgeInsetsGeometry padding;
  final double radius;
  final Color? border;
  const G2Card({
    super.key,
    required this.child,
    this.onTap,
    this.color,
    this.padding = const EdgeInsets.all(Gap.l + 2),
    this.radius = 20,
    this.border,
  });
  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final dark = Theme.of(context).brightness == Brightness.dark;
    return Material(
      color: color ?? (dark ? cs.surfaceContainerHigh : cs.surfaceContainerLowest),
      elevation: dark ? 0 : 0.8,
      shadowColor: Colors.black.withValues(alpha: .10),
      surfaceTintColor: Colors.transparent,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(radius),
        side: BorderSide(
          color: border ?? (dark ? cs.outlineVariant.withValues(alpha: .85) : cs.outlineVariant),
          width: border != null && border != Colors.transparent ? 1.4 : 1.0,
        ),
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

/// A section title with an optional "See all" action.
class G2Section extends StatelessWidget {
  final String title;
  final String? action;
  final VoidCallback? onAction;
  final Widget? trailing;
  const G2Section(this.title, {super.key, this.action, this.onAction, this.trailing});
  @override
  Widget build(BuildContext context) => largeText(context) && action != null
      ? Padding(
          // large type: the title gets the full width, the action sits under it
          padding: const EdgeInsets.fromLTRB(4, Gap.xl - 2, 0, Gap.xs),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(children: [
              Flexible(child: Semantics(header: true, child: Text(title, style: Theme.of(context).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w800)))),
              if (trailing != null) ...[const SizedBox(width: Gap.s), trailing!],
            ]),
            TextButton(
              onPressed: onAction == null ? null : () { HapticFeedback.selectionClick(); onAction!(); },
              style: TextButton.styleFrom(padding: const EdgeInsets.symmetric(horizontal: 4)),
              child: Text(action!),
            ),
          ]),
        )
      : Padding(
        padding: const EdgeInsets.fromLTRB(4, Gap.xl - 2, 0, Gap.s),
        child: Row(
          children: [
            Expanded(
              flex: 3,
              child: Row(
                children: [
                  Flexible(
                    child: Semantics(header: true, child: Text(
                      title,
                      style: Theme.of(context).textTheme.titleMedium?.copyWith(
                            fontWeight: FontWeight.w800,
                            letterSpacing: -0.1,
                          ),
                    )),
                  ),
                  if (trailing != null) ...[const SizedBox(width: Gap.s), trailing!],
                ],
              ),
            ),
            if (action != null)
              Flexible(
                flex: 2,
                child: Align(
                  alignment: Alignment.centerRight,
                  child: TextButton(
                    onPressed: onAction == null
                        ? null
                        : () {
                            HapticFeedback.selectionClick();
                            onAction!();
                          },
                    child: Text(action!, maxLines: 1, overflow: TextOverflow.ellipsis),
                  ),
                ),
              ),
          ],
        ),
      );
}

/// The level badge: "L2 · Your OK" in the level's accent.
class LevelBadge extends StatelessWidget {
  final Level? level;
  final bool compact;
  const LevelBadge(this.level, {super.key, this.compact = false});
  @override
  Widget build(BuildContext context) {
    final l = level;
    if (l == null) return const SizedBox.shrink();
    final ink = l.ink(context);
    return Semantics(
      label: 'Level ${l.n}, ${l.short}',
      child: Container(
        padding: EdgeInsets.symmetric(horizontal: compact ? 8 : 10, vertical: compact ? 3 : 5),
        decoration: BoxDecoration(
          color: l.wash(context),
          borderRadius: BorderRadius.circular(999),
          border: Border.all(color: l.accent.withValues(alpha: .45)),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(l.icon, size: compact ? 13 : 15, color: ink),
            const SizedBox(width: 5),
            Flexible(
              child: Text(
                compact ? l.code : '${l.code} · ${l.short}',
                style: TextStyle(color: ink, fontWeight: FontWeight.w800, fontSize: compact ? 12 : 13),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

/// A small status dot (green / amber / red / grey for unknown).
class StatusDot extends StatelessWidget {
  final Color? color;
  final double size;
  const StatusDot(this.color, {super.key, this.size = 10});
  @override
  Widget build(BuildContext context) => Container(
        width: size,
        height: size,
        decoration: BoxDecoration(
          color: color ?? Theme.of(context).colorScheme.outline,
          shape: BoxShape.circle,
          boxShadow: color == null ? null : [BoxShadow(color: color!.withValues(alpha: .45), blurRadius: 6)],
        ),
      );
}

/// A rounded icon tile with a subtle crisp inner border.
class IconTile extends StatelessWidget {
  final IconData icon;
  final Color color;
  final double size;
  const IconTile(this.icon, {super.key, required this.color, this.size = 44});
  @override
  Widget build(BuildContext context) {
    final dark = Theme.of(context).brightness == Brightness.dark;
    return Container(
      width: size,
      height: size,
      decoration: BoxDecoration(
        color: color.withValues(alpha: dark ? .20 : .12),
        borderRadius: BorderRadius.circular(size * .30),
        border: Border.all(color: color.withValues(alpha: dark ? .32 : .20)),
      ),
      child: Icon(icon, color: color, size: size * .52),
    );
  }
}

/// A calm empty state: an icon, one line, an optional action.
class EmptyState extends StatelessWidget {
  final IconData icon;
  final String title;
  final String? body;
  final String? action;
  final VoidCallback? onAction;
  const EmptyState({super.key, required this.icon, required this.title, this.body, this.action, this.onAction});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final cs = Theme.of(context).colorScheme;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: Gap.l, horizontal: Gap.s),
      child: Column(
        children: [
          IconTile(icon, color: cs.primary, size: 52),
          const SizedBox(height: Gap.m),
          Text(title, textAlign: TextAlign.center, style: t.titleMedium?.copyWith(fontWeight: FontWeight.w700)),
          if (body != null)
            Padding(
              padding: const EdgeInsets.only(top: Gap.xs),
              child: Text(body!, textAlign: TextAlign.center, style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
            ),
          if (action != null)
            Padding(
              padding: const EdgeInsets.only(top: Gap.m),
              child: FilledButton.tonal(onPressed: onAction, child: Text(action!)),
            ),
        ],
      ),
    );
  }
}

/// A loading placeholder that gently pulses (still under reduce motion).
class Skeleton extends StatefulWidget {
  final double height, width;
  final double radius;
  const Skeleton({super.key, this.height = 16, this.width = double.infinity, this.radius = 10});

  /// A card-shaped stack of skeleton lines.
  static Widget card({int lines = 3}) => G2Card(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Skeleton(height: 18, width: 160),
            for (var i = 0; i < lines; i++) ...[
              const SizedBox(height: 10),
              Skeleton(height: 14, width: i == lines - 1 ? 200 : double.infinity),
            ],
          ],
        ),
      );
  @override
  State<Skeleton> createState() => _SkeletonState();
}

class _SkeletonState extends State<Skeleton> with SingleTickerProviderStateMixin {
  late final AnimationController c = AnimationController(vsync: this, duration: const Duration(milliseconds: 900));
  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (reduceMotion(context)) {
      c.stop();
    } else if (!c.isAnimating) {
      c.repeat(reverse: true);
    }
  }

  @override
  void dispose() {
    c.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final base = Theme.of(context).colorScheme.onSurface;
    return AnimatedBuilder(
      animation: c,
      builder: (_, __) => Container(
        height: widget.height,
        width: widget.width,
        decoration: BoxDecoration(
          color: base.withValues(alpha: .06 + .06 * c.value),
          borderRadius: BorderRadius.circular(widget.radius),
        ),
      ),
    );
  }
}

/// A progress ring for an envelope: the arc colour follows the level the budget would trigger.
class Ring extends StatelessWidget {
  final double value;
  final Color color;
  final double size, stroke;
  final Widget? center;
  const Ring({super.key, required this.value, required this.color, this.size = 64, this.stroke = 7, this.center});
  @override
  Widget build(BuildContext context) {
    final track = Theme.of(context).colorScheme.onSurface.withValues(alpha: .08);
    return TweenAnimationBuilder<double>(
      tween: Tween(begin: 0, end: value.clamp(0, 1).toDouble()),
      duration: motion(context, 420),
      curve: Curves.easeOutCubic,
      builder: (_, v, __) => SizedBox(
        width: size,
        height: size,
        child: CustomPaint(painter: _RingPainter(v, color, track, stroke), child: Center(child: center)),
      ),
    );
  }
}

class _RingPainter extends CustomPainter {
  final double v;
  final Color color, track;
  final double stroke;
  _RingPainter(this.v, this.color, this.track, this.stroke);
  @override
  void paint(Canvas canvas, Size size) {
    final r = Rect.fromLTWH(stroke / 2, stroke / 2, size.width - stroke, size.height - stroke);
    final p = Paint()
      ..style = PaintingStyle.stroke
      ..strokeWidth = stroke
      ..strokeCap = StrokeCap.round;
    canvas.drawArc(r, 0, math.pi * 2, false, p..color = track);
    if (v > 0) canvas.drawArc(r, -math.pi / 2, math.pi * 2 * v, false, p..color = color);
  }

  @override
  bool shouldRepaint(_RingPainter o) => o.v != v || o.color != color || o.track != track;
}

/// A rounded progress bar.
class Bar extends StatelessWidget {
  final double value;
  final Color color;
  final double height;
  const Bar({super.key, required this.value, required this.color, this.height = 10});
  @override
  Widget build(BuildContext context) => TweenAnimationBuilder<double>(
        tween: Tween(begin: 0, end: value.clamp(0, 1).toDouble()),
        duration: motion(context, 380),
        curve: Curves.easeOutCubic,
        builder: (_, v, __) => ClipRRect(
          borderRadius: BorderRadius.circular(height),
          child: LinearProgressIndicator(
            value: v,
            minHeight: height,
            color: color,
            backgroundColor: color.withValues(alpha: .15),
          ),
        ),
      );
}

/// Page body: a scroll view whose content is centred and width-limited on tablets, with a pull-to-refresh
/// and a generous cacheExtent for zero-jank 120Hz scrolling.
class PageBody extends StatelessWidget {
  final List<Widget> children;
  final Future<void> Function()? onRefresh;
  final double maxWidth;
  final EdgeInsets padding;
  const PageBody({
    super.key,
    required this.children,
    this.onRefresh,
    this.maxWidth = 1120,
    this.padding = const EdgeInsets.fromLTRB(Gap.l + 2, Gap.m, Gap.l + 2, Gap.xxl + 8),
  });
  @override
  Widget build(BuildContext context) {
    final list = ListView(
      padding: padding,
      // ignore: deprecated_member_use
      cacheExtent: 1200,
      children: [
        for (final c in children)
          Center(
            child: ConstrainedBox(constraints: BoxConstraints(maxWidth: maxWidth), child: c),
          ),
      ],
    );
    return onRefresh == null ? list : RefreshIndicator(onRefresh: onRefresh!, child: list);
  }
}

/// Two columns on a wide screen, one stacked column on a phone.
class TwoPane extends StatelessWidget {
  final List<Widget> left, right;
  final double breakpoint;
  const TwoPane({super.key, required this.left, required this.right, this.breakpoint = 900});
  @override
  Widget build(BuildContext context) => LayoutBuilder(
        builder: (context, c) {
          if (c.maxWidth < breakpoint) {
            return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [...left, ...right]);
          }
          return Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Expanded(flex: 11, child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: left)),
              const SizedBox(width: Gap.xl),
              Expanded(flex: 9, child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: right)),
            ],
          );
        },
      );
}

/// A responsive grid of equal tiles: [min] is the smallest tile width.
class TileGrid extends StatelessWidget {
  final List<Widget> children;
  final double min, spacing;
  const TileGrid({super.key, required this.children, this.min = 160, this.spacing = Gap.m});
  @override
  Widget build(BuildContext context) => LayoutBuilder(
        builder: (context, c) {
          // Tiles grow with the text size, so large type gets fewer, wider tiles instead of crushed ones.
          final grow = (MediaQuery.maybeTextScalerOf(context) ?? TextScaler.noScaling).scale(1).clamp(1.0, 2.0);
          final min = this.min * (1 + (grow - 1) * .75);
          final n = math.max(1, ((c.maxWidth + spacing) / (min + spacing)).floor());
          final w = (c.maxWidth - spacing * (n - 1)) / n;
          return Wrap(spacing: spacing, runSpacing: spacing, children: [for (final ch in children) SizedBox(width: w, child: ch)]);
        },
      );
}

/// A big screen header: the title and a supporting line.
class PageHeader extends StatelessWidget {
  final String title;
  final String? subtitle;
  final Widget? trailing;
  const PageHeader(this.title, {super.key, this.subtitle, this.trailing});
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final cs = Theme.of(context).colorScheme;
    final words = Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Semantics(header: true, child: Text(title, style: t.headlineMedium?.copyWith(fontWeight: FontWeight.w800, letterSpacing: -.4))),
        if (subtitle != null)
          Padding(
            padding: const EdgeInsets.only(top: 2),
            child: Text(subtitle!, style: t.bodyLarge?.copyWith(color: cs.onSurfaceVariant)),
          ),
      ],
    );
    return Padding(
      padding: const EdgeInsets.only(top: Gap.s, bottom: Gap.xs),
      // At large text the badge goes under the title instead of crushing it.
      child: trailing == null
          ? Align(alignment: Alignment.centerLeft, child: words)
          : largeText(context)
              ? Column(crossAxisAlignment: CrossAxisAlignment.start, children: [words, const SizedBox(height: Gap.s), trailing!])
              : Row(crossAxisAlignment: CrossAxisAlignment.start, children: [Expanded(child: words), trailing!]),
    );
  }
}

/// [leading] · [main] (takes the room) · [trailing]. At large text the trailing piece (a badge, an amount, a button)
/// moves under [main], so a name or a sentence is never crushed into a sliver beside it.
class SpreadRow extends StatelessWidget {
  final Widget? leading;
  final Widget main;
  final Widget? trailing;
  final double gap;
  final CrossAxisAlignment crossAxisAlignment;
  const SpreadRow({super.key, this.leading, required this.main, this.trailing, this.gap = Gap.m, this.crossAxisAlignment = CrossAxisAlignment.center});
  @override
  Widget build(BuildContext context) {
    final stack = trailing != null && largeText(context);
    return Row(
      crossAxisAlignment: stack ? CrossAxisAlignment.start : crossAxisAlignment,
      children: [
        if (leading != null) ...[leading!, SizedBox(width: gap)],
        Expanded(
          child: stack
              ? Column(crossAxisAlignment: CrossAxisAlignment.start, children: [main, const SizedBox(height: Gap.xs), trailing!])
              : main,
        ),
        if (trailing != null && !stack) ...[const SizedBox(width: Gap.s), trailing!],
      ],
    );
  }
}

/// A list row inside a card: icon tile, title, subtitle, trailing.
class G2Row extends StatelessWidget {
  final Widget leading;
  final String title;
  final String? subtitle;
  final Widget? trailing;
  final VoidCallback? onTap;
  final bool dense;
  const G2Row({
    super.key,
    required this.leading,
    required this.title,
    this.subtitle,
    this.trailing,
    this.onTap,
    this.dense = false,
  });
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final cs = Theme.of(context).colorScheme;
    return InkWell(
      onTap: onTap == null
          ? null
          : () {
              HapticFeedback.selectionClick();
              onTap!();
            },
      borderRadius: BorderRadius.circular(14),
      child: Padding(
        padding: EdgeInsets.symmetric(vertical: dense ? 6 : 10, horizontal: 2),
        child: SpreadRow(
          leading: leading,
          trailing: trailing,
          main: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(title, style: t.titleSmall?.copyWith(fontWeight: FontWeight.w700), maxLines: 2, overflow: TextOverflow.ellipsis),
                  if (subtitle != null && subtitle!.isNotEmpty)
                    Text(
                      subtitle!,
                      style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant),
                      maxLines: 3,
                      overflow: TextOverflow.ellipsis,
                    ),
                ],
              ),
        ),
      ),
    );
  }
}

/// Snackbar helper.
void say(BuildContext context, String m) =>
    ScaffoldMessenger.maybeOf(context)?.showSnackBar(SnackBar(content: Text(m), behavior: SnackBarBehavior.floating));

/// Push a screen with the platform's page transition.
Future<T?> push<T>(BuildContext context, Widget screen) =>
    Navigator.of(context).push<T>(MaterialPageRoute(builder: (_) => screen));
