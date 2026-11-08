import 'package:flutter/material.dart';
import '../theme.dart';
import 'ui.dart';

/// Autonomous Threat Intervention Card for Guardian Sleek.
/// Surfaces instant high-priority remediation when AI Sentinel flags an elder scam,
/// voice clone, or coercive payment request.
class LiveThreatInterventionCard extends StatelessWidget {
  final String threatCategory;
  final String callerOrSource;
  final int riskScore;
  final String summary;
  final VoidCallback onFreezeMoney;
  final VoidCallback onHoneypotTrap;
  final VoidCallback onAlertCircle;
  final VoidCallback? onTrustCaller;
  final VoidCallback onDismiss;

  const LiveThreatInterventionCard({
    super.key,
    required this.threatCategory,
    required this.callerOrSource,
    required this.riskScore,
    required this.summary,
    required this.onFreezeMoney,
    required this.onHoneypotTrap,
    required this.onAlertCircle,
    this.onTrustCaller,
    required this.onDismiss,
  });

  @override
  Widget build(BuildContext context) {
    final isDanger = riskScore >= 75;
    final accentColor = isDanger ? Risk.danger : Risk.warning;

    return Container(
      margin: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
      padding: const EdgeInsets.all(18),
      decoration: BoxDecoration(
        color: Lumina.slateElevated,
        borderRadius: BorderRadius.circular(22),
        border: Border.all(
          color: accentColor.withValues(alpha: 0.55),
          width: 1.5,
        ),
        boxShadow: [
          BoxShadow(
            color: accentColor.withValues(alpha: 0.22),
            blurRadius: 20,
            offset: const Offset(0, 8),
          ),
        ],
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: [
          // Header: Category & Score Pill
          Row(
            children: [
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                decoration: BoxDecoration(
                  color: accentColor.withValues(alpha: 0.16),
                  borderRadius: BorderRadius.circular(10),
                  border: Border.all(color: accentColor.withValues(alpha: 0.4)),
                ),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Icon(
                      isDanger
                          ? Icons.crisis_alert_rounded
                          : Icons.security_update_warning_rounded,
                      color: accentColor,
                      size: 16,
                    ),
                    const SizedBox(width: 6),
                    Text(
                      threatCategory.toUpperCase(),
                      style: TextStyle(
                        color: accentColor,
                        fontWeight: FontWeight.w800,
                        fontSize: 11,
                        letterSpacing: 0.8,
                      ),
                    ),
                  ],
                ),
              ),
              const Spacer(),
              Text(
                'THREAT $riskScore%',
                style: TextStyle(
                  color: accentColor,
                  fontWeight: FontWeight.w900,
                  fontSize: 12,
                ),
              ),
              const SizedBox(width: 8),
              IconButton(
                padding: EdgeInsets.zero,
                constraints: const BoxConstraints(),
                icon: const Icon(Icons.close, size: 18, color: Colors.white54),
                onPressed: onDismiss,
              ),
            ],
          ),
          const SizedBox(height: Gap.s),

          // Detail Text
          Text(
            callerOrSource,
            style: const TextStyle(
              color: Colors.white,
              fontWeight: FontWeight.w700,
              fontSize: 15,
            ),
          ),
          const SizedBox(height: 4),
          Text(
            summary,
            style: TextStyle(
              color: Colors.white.withValues(alpha: 0.75),
              fontSize: 13,
              height: 1.35,
            ),
          ),
          const SizedBox(height: Gap.m),

          // Action Buttons
          Row(
            children: [
              Expanded(
                child: FilledButton.icon(
                  onPressed: onFreezeMoney,
                  style: FilledButton.styleFrom(
                    backgroundColor: Risk.danger,
                    foregroundColor: Colors.white,
                    padding: const EdgeInsets.symmetric(vertical: 10),
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(12),
                    ),
                  ),
                  icon: const Icon(Icons.lock_rounded, size: 16),
                  label: const Text(
                    'Lock Cards',
                    style: TextStyle(fontSize: 12, fontWeight: FontWeight.bold),
                  ),
                ),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: OutlinedButton.icon(
                  onPressed: onHoneypotTrap,
                  style: OutlinedButton.styleFrom(
                    foregroundColor: Lumina.cyan,
                    side: BorderSide(color: Lumina.cyan.withValues(alpha: 0.6)),
                    padding: const EdgeInsets.symmetric(vertical: 10),
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(12),
                    ),
                  ),
                  icon: const Icon(Icons.smart_toy_outlined, size: 16),
                  label: const Text(
                    'Trap (Bot)',
                    style: TextStyle(fontSize: 12, fontWeight: FontWeight.bold),
                  ),
                ),
              ),
              const SizedBox(width: 8),
              if (onTrustCaller != null) ...[
                IconButton.filledTonal(
                  tooltip: 'Trust Caller (Mark Safe)',
                  onPressed: onTrustCaller,
                  icon: const Icon(Icons.verified_user_rounded, size: 18),
                  style: IconButton.styleFrom(
                    backgroundColor: Risk.ok.withValues(alpha: 0.20),
                    foregroundColor: Risk.ok,
                  ),
                ),
                const SizedBox(width: 8),
              ],
              IconButton.filledTonal(
                tooltip: 'Alert Family Verifier Circle',
                onPressed: onAlertCircle,
                icon: const Icon(Icons.group_add_rounded, size: 18),
                style: IconButton.styleFrom(
                  backgroundColor: Lumina.indigo.withValues(alpha: 0.25),
                  foregroundColor: Lumina.cyan,
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }
}
