// The intervention card: the one urgent thing, said plainly, with one clear next step. Used on Today when someone in
// the family needs you now (a call that looks like a scam, a question waiting). Theme-aware, large-text safe, and
// every button has a name for TalkBack.
import 'package:flutter/material.dart';
import 'levels.dart';
import 'ui.dart';

class InterventionCard extends StatelessWidget {
  final String title, body;
  /// Level.block for "act now", Level.family / Level.confirm for "please look".
  final Level level;
  final String action;
  final VoidCallback onAction;
  final String? secondary;
  final VoidCallback? onSecondary;
  final VoidCallback? onDismiss;
  const InterventionCard({
    super.key,
    required this.title,
    required this.body,
    required this.action,
    required this.onAction,
    this.level = Level.block,
    this.secondary,
    this.onSecondary,
    this.onDismiss,
  });

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final ink = level.ink(context);
    return G2Card(
      color: level.wash(context),
      border: level.accent,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Padding(
                padding: const EdgeInsets.only(top: 2),
                child: Icon(level == Level.block ? Icons.warning_amber_rounded : Icons.front_hand_outlined, color: ink, size: 30),
              ),
              const SizedBox(width: Gap.m),
              Expanded(
                child: Semantics(
                  header: true,
                  child: Text(title, style: t.titleMedium?.copyWith(fontWeight: FontWeight.w800, height: 1.2)),
                ),
              ),
              if (onDismiss != null)
                IconButton(
                  onPressed: onDismiss,
                  tooltip: 'Dismiss',
                  icon: const Icon(Icons.close),
                ),
            ],
          ),
          if (body.isNotEmpty)
            Padding(
              padding: const EdgeInsets.only(top: Gap.s),
              child: Text(body, style: t.bodyLarge, maxLines: 4, overflow: TextOverflow.ellipsis),
            ),
          const SizedBox(height: Gap.m),
          Wrap(
            spacing: Gap.s,
            runSpacing: Gap.s,
            children: [
              FilledButton(
                onPressed: onAction,
                style: FilledButton.styleFrom(backgroundColor: ink, foregroundColor: Theme.of(context).colorScheme.surface),
                child: Text(action),
              ),
              if (secondary != null && onSecondary != null) OutlinedButton(onPressed: onSecondary, child: Text(secondary!)),
            ],
          ),
        ],
      ),
    );
  }
}
