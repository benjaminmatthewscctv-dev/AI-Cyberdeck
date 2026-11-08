import 'package:flutter/material.dart';
import '../theme.dart';

/// Next-Gen Ambient Security Telemetry Shield for Guardian Sleek.
/// Employs smooth radial breathing and reactive threat rings with Obsidian & Lumina aesthetics.
class AmbientPulseShield extends StatefulWidget {
  final int threatScore; // 0 = Calm, 25 = Caution, 50 = Warning, 75+ = Danger
  final bool isInterceptionActive;
  final String statusText;
  final VoidCallback onTap;

  const AmbientPulseShield({
    super.key,
    required this.threatScore,
    this.isInterceptionActive = false,
    required this.statusText,
    required this.onTap,
  });

  @override
  State<AmbientPulseShield> createState() => _AmbientPulseShieldState();
}

class _AmbientPulseShieldState extends State<AmbientPulseShield>
    with SingleTickerProviderStateMixin {
  late final AnimationController _pulseController;

  @override
  void initState() {
    super.initState();
    _pulseController = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 2400),
    )..repeat(reverse: true);
  }

  @override
  void dispose() {
    _pulseController.dispose();
    super.dispose();
  }

  Color get _glowColor {
    if (widget.threatScore >= 75) return Risk.danger;
    if (widget.threatScore >= 50) return Risk.warning;
    if (widget.isInterceptionActive) return Lumina.cyan;
    return Lumina.emerald;
  }

  @override
  Widget build(BuildContext context) {
    return GestureDetector(
      onTap: widget.onTap,
      child: AnimatedBuilder(
        animation: _pulseController,
        builder: (context, child) {
          final scale = 1.0 + (_pulseController.value * 0.04);
          final opacity = 0.25 + (_pulseController.value * 0.25);

          return Container(
            margin: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
            padding: const EdgeInsets.all(20),
            decoration: BoxDecoration(
              color: Lumina.slateCard,
              borderRadius: BorderRadius.circular(24),
              border: Border.all(
                color: _glowColor.withValues(alpha: 0.35),
                width: 1.5,
              ),
              boxShadow: [
                BoxShadow(
                  color: _glowColor.withValues(alpha: opacity * 0.4),
                  blurRadius: 28 * scale,
                  spreadRadius: 2,
                ),
              ],
            ),
            child: Row(
              children: [
                // Animated Ring Core
                Stack(
                  alignment: Alignment.center,
                  children: [
                    Container(
                      width: 56,
                      height: 56,
                      decoration: BoxDecoration(
                        shape: BoxShape.circle,
                        color: _glowColor.withValues(alpha: 0.12),
                      ),
                    ),
                    Transform.scale(
                      scale: scale,
                      child: Container(
                        width: 44,
                        height: 44,
                        decoration: BoxDecoration(
                          shape: BoxShape.circle,
                          border: Border.all(color: _glowColor, width: 2),
                        ),
                      ),
                    ),
                    Icon(
                      widget.threatScore > 50
                          ? Icons.warning_amber_rounded
                          : widget.isInterceptionActive
                              ? Icons.sensors_rounded
                              : Icons.shield_rounded,
                      color: _glowColor,
                      size: 26,
                    ),
                  ],
                ),
                const SizedBox(width: 16),
                // Telemetry Readout
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Row(
                        children: [
                          Text(
                            widget.isInterceptionActive
                                ? 'ACTIVE INTERCEPTION'
                                : 'GUARDIAN AMBIENT SHIELD',
                            style: TextStyle(
                              color: _glowColor,
                              fontSize: 11,
                              fontWeight: FontWeight.w800,
                              letterSpacing: 1.2,
                            ),
                          ),
                          const Spacer(),
                          Text(
                            'RISK ${widget.threatScore}%',
                            style: TextStyle(
                              color: _glowColor,
                              fontSize: 11,
                              fontWeight: FontWeight.w900,
                            ),
                          ),
                        ],
                      ),
                      const SizedBox(height: 4),
                      Text(
                        widget.statusText,
                        style: const TextStyle(
                          color: Colors.white,
                          fontSize: 15,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                      const SizedBox(height: 2),
                      Text(
                        'Autonomous Sentinel Protection · Local AI Mesh',
                        style: TextStyle(
                          color: Colors.white.withValues(alpha: 0.5),
                          fontSize: 11,
                        ),
                      ),
                    ],
                  ),
                ),
              ],
            ),
          );
        },
      ),
    );
  }
}
