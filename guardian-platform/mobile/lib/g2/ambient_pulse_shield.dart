// The ambient shield: one calm line at the top of Protect saying how things stand, with a soft breathing glow in
// the level's colour. The glow stands still under "reduce motion" (and while the tab is off screen), and the card
// reads the same in light and dark and at the largest text size.
import 'package:flutter/material.dart';
import 'levels.dart';
import 'ui.dart';

enum ShieldState { calm, attention, danger, offline }

class AmbientPulseShield extends StatefulWidget {
  final ShieldState state;
  final String title;
  final String? detail;
  final VoidCallback? onTap;
  const AmbientPulseShield({super.key, required this.state, required this.title, this.detail, this.onTap});

  @override
  State<AmbientPulseShield> createState() => _AmbientPulseShieldState();
}

class _AmbientPulseShieldState extends State<AmbientPulseShield> with SingleTickerProviderStateMixin {
  late final AnimationController _pulse = AnimationController(vsync: this, duration: const Duration(milliseconds: 2400));

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    _sync();
  }

  @override
  void didUpdateWidget(AmbientPulseShield old) {
    super.didUpdateWidget(old);
    _sync();
  }

  void _sync() {
    // Breathing only when there is something live to show and the person has not asked for less motion.
    final still = reduceMotion(context) || widget.state == ShieldState.offline;
    if (still) {
      _pulse.stop();
      _pulse.value = 0;
    } else if (!_pulse.isAnimating) {
      _pulse.repeat(reverse: true);
    }
  }

  @override
  void dispose() {
    _pulse.dispose();
    super.dispose();
  }

  (Color, IconData) _look(BuildContext context) => switch (widget.state) {
        ShieldState.calm => (Level.auto.ink(context), Icons.verified_user_rounded),
        ShieldState.attention => (Level.confirm.ink(context), Icons.shield_outlined),
        ShieldState.danger => (Level.block.ink(context), Icons.gpp_maybe_rounded),
        ShieldState.offline => (Theme.of(context).colorScheme.onSurfaceVariant, Icons.cloud_off_outlined),
      };

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final cs = Theme.of(context).colorScheme;
    final (color, icon) = _look(context);
    final card = AnimatedBuilder(
      animation: _pulse,
      builder: (context, child) => DecoratedBox(
        decoration: BoxDecoration(
          borderRadius: BorderRadius.circular(22),
          boxShadow: [BoxShadow(color: color.withValues(alpha: .10 + .14 * _pulse.value), blurRadius: 18 + 10 * _pulse.value, spreadRadius: 1)],
        ),
        child: child,
      ),
      child: G2Card(
        onTap: widget.onTap,
        radius: 22,
        border: color.withValues(alpha: .45),
        color: Color.alphaBlend(color.withValues(alpha: .08), cs.surfaceContainerHigh),
        child: Row(
          children: [
            SizedBox(
              width: 56,
              height: 56,
              child: Stack(alignment: Alignment.center, children: [
                Container(decoration: BoxDecoration(shape: BoxShape.circle, color: color.withValues(alpha: .14))),
                AnimatedBuilder(
                  animation: _pulse,
                  builder: (_, __) => Transform.scale(
                    scale: 1 + .06 * _pulse.value,
                    child: Container(
                      width: 44,
                      height: 44,
                      decoration: BoxDecoration(shape: BoxShape.circle, border: Border.all(color: color, width: 2)),
                    ),
                  ),
                ),
                Icon(icon, color: color, size: 26),
              ]),
            ),
            const SizedBox(width: Gap.l),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                mainAxisSize: MainAxisSize.min,
                children: [
                  Text(widget.title, style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800, height: 1.2)),
                  if (widget.detail != null && widget.detail!.isNotEmpty) ...[
                    const SizedBox(height: 2),
                    Text(widget.detail!, style: t.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
                  ],
                ],
              ),
            ),
            if (widget.onTap != null) ...[const SizedBox(width: Gap.s), Icon(Icons.chevron_right_rounded, color: cs.onSurfaceVariant)],
          ],
        ),
      ),
    );
    return Semantics(
      container: true,
      button: widget.onTap != null,
      label: [widget.title, if (widget.detail != null) widget.detail!].join('. '),
      excludeSemantics: true,
      onTap: widget.onTap,
      child: card,
    );
  }
}
