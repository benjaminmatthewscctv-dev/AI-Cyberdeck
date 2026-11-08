import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:qr_flutter/qr_flutter.dart';
import 'package:url_launcher/url_launcher.dart';
import 'api.dart';

/// Parsed pairing / invite information from a deep link, SMS/email text, or typed code.
class PairingInfo {
  final String code;
  final String server;
  final String backup;
  final String name;
  final String role;
  final bool isBearerToken;

  const PairingInfo({
    required this.code,
    this.server = '',
    this.backup = '',
    this.name = '',
    this.role = 'verifier',
    this.isBearerToken = false,
  });
}

final _inviteCodePattern = RegExp(r'\b([A-HJ-NP-Z2-9]{5})-?([A-HJ-NP-Z2-9]{5})\b', caseSensitive: false);
final _guardianUriPattern = RegExp(r'guardian://(?:pair|join|invite)\?[^\s"<>]+', caseSensitive: false);
final _webPairUriPattern = RegExp(r'https?://[^\s"<>]+/pair(?:/[A-Za-z0-9-]+|\?[^\s"<>]+)', caseSensitive: false);

String normalizeInviteCode(String raw) {
  final clean = raw.trim().toUpperCase().replaceAll(RegExp(r'[^A-Z0-9]'), '');
  if (clean.length == 10) {
    return '${clean.substring(0, 5)}-${clean.substring(5)}';
  }
  return raw.trim().toUpperCase();
}

/// Build the deep link (`guardian://pair?...`) that automatically opens the Guardian app.
String buildPairingDeepLink({
  required String code,
  required String server,
  String backup = '',
  String name = '',
  String role = 'verifier',
}) {
  final params = <String, String>{
    'code': normalizeInviteCode(code),
    if (server.trim().isNotEmpty) 'server': server.trim(),
    if (backup.trim().isNotEmpty) 'backup': backup.trim(),
    if (name.trim().isNotEmpty) 'name': name.trim(),
    if (role.trim().isNotEmpty) 'role': role.trim(),
  };
  return Uri(scheme: 'guardian', host: 'pair', queryParameters: params).toString();
}

/// Build the HTTP(S) `/pair` landing URL that redirects into the Guardian app or shows the code.
String buildPairingWebLink({
  required String code,
  required String server,
  String backup = '',
  String name = '',
  String role = 'verifier',
}) {
  final base = server.trim().replaceAll(RegExp(r'/+$'), '');
  if (base.isEmpty) return buildPairingDeepLink(code: code, server: server, backup: backup, name: name, role: role);
  final u = Uri.tryParse(base);
  if (u == null) return buildPairingDeepLink(code: code, server: server, backup: backup, name: name, role: role);
  final params = <String, String>{
    'code': normalizeInviteCode(code),
    'server': base,
    if (backup.trim().isNotEmpty) 'backup': backup.trim(),
    if (name.trim().isNotEmpty) 'name': name.trim(),
    if (role.trim().isNotEmpty) 'role': role.trim(),
  };
  return u.replace(path: '${u.path}/pair', queryParameters: params).toString();
}

/// Build the human-readable SMS / Email invite message containing the auto-open link and typed pairing code.
String buildPairingMessage({
  required String code,
  required String server,
  String backup = '',
  String name = '',
  String role = 'verifier',
}) {
  final normCode = normalizeInviteCode(code);
  final deepLink = buildPairingDeepLink(code: normCode, server: server, backup: backup, name: name, role: role);
  final webLink = buildPairingWebLink(code: normCode, server: server, backup: backup, name: name, role: role);
  final headline = role == 'owner'
      ? 'Link your device to Guardian Security Center:'
      : 'You are invited to join my Guardian Security Center family circle:';
  return '$headline\n\n'
      '1. Tap to open Guardian automatically:\n$deepLink\n\n'
      'Or open in browser:\n$webLink\n\n'
      '2. Or type this pairing code in the Guardian app:\n'
      'Pairing Code: $normCode\n'
      'Server: $server';
}

/// Parse a deep link, web `/pair` URL, JSON payload, or SMS/Email text into [PairingInfo].
/// Set [allowBareCode] to true when the user is typing directly into a pairing code field.
PairingInfo? parsePairingInput(String raw, {String defaultServer = '', bool allowBareCode = false}) {
  final text = raw.trim();
  if (text.isEmpty) return null;

  // 1. Check for embedded guardian://pair?... link in text or direct URI
  final gMatch = _guardianUriPattern.firstMatch(text);
  if (gMatch != null || text.toLowerCase().startsWith('guardian://')) {
    final uriStr = gMatch?.group(0) ?? text;
    final u = Uri.tryParse(uriStr);
    if (u != null && (u.host == 'pair' || u.host == 'join' || u.host == 'invite')) {
      final code = (u.queryParameters['code'] ?? u.queryParameters['join'] ?? '').trim();
      final token = (u.queryParameters['token'] ?? '').trim();
      final srv = (u.queryParameters['server'] ?? defaultServer).trim();
      final bkp = (u.queryParameters['backup'] ?? '').trim();
      final name = (u.queryParameters['name'] ?? '').trim();
      final role = (u.queryParameters['role'] ?? 'verifier').trim();
      if (token.isNotEmpty) {
        return PairingInfo(code: token, server: srv, backup: bkp, name: name, role: 'owner', isBearerToken: true);
      }
      if (code.isNotEmpty) {
        return PairingInfo(code: normalizeInviteCode(code), server: srv, backup: bkp, name: name, role: role);
      }
    }
  }

  // 2. Check for HTTP(S) /pair link
  final wMatch = _webPairUriPattern.firstMatch(text);
  if (wMatch != null) {
    final u = Uri.tryParse(wMatch.group(0)!);
    if (u != null) {
      var code = (u.queryParameters['code'] ?? '').trim();
      if (code.isEmpty && u.pathSegments.length >= 2 && u.pathSegments[u.pathSegments.length - 2] == 'pair') {
        code = u.pathSegments.last.trim();
      }
      final origin = '${u.scheme}://${u.authority}';
      final srv = (u.queryParameters['server'] ?? origin).trim();
      final bkp = (u.queryParameters['backup'] ?? '').trim();
      final name = (u.queryParameters['name'] ?? '').trim();
      final role = (u.queryParameters['role'] ?? 'verifier').trim();
      if (code.isNotEmpty) {
        return PairingInfo(code: normalizeInviteCode(code), server: srv, backup: bkp, name: name, role: role);
      }
    }
  }

  // 3. Check for JSON payload (from Circle QR code or legacy payload)
  if (text.startsWith('{') && text.endsWith('}')) {
    try {
      final j = jsonDecode(text) as Map<String, dynamic>;
      final list = (j['servers'] as List?)?.map((e) => e.toString()).toList() ??
          [if (j['server'] != null) j['server'].toString()];
      final srv = list.isNotEmpty ? list.first : defaultServer;
      final bkp = list.length > 1 ? list[1] : '';
      if (j['join'] != null) {
        return PairingInfo(
          code: normalizeInviteCode(j['join'].toString()),
          server: srv,
          backup: bkp,
          name: (j['name'] ?? '').toString(),
          role: (j['role'] ?? 'verifier').toString(),
        );
      }
      if (j['token'] != null) {
        return PairingInfo(
          code: j['token'].toString().trim(),
          server: srv,
          backup: bkp,
          role: 'owner',
          isBearerToken: true,
        );
      }
    } catch (_) {}
  }

  // 4. Check for "Pairing Code: XXXXX-YYYYY" inside shared SMS/Email text
  if (text.toLowerCase().contains('pairing code:') || allowBareCode) {
    if (text.startsWith('gd_') && !text.contains(' ')) {
      return PairingInfo(code: text, server: defaultServer, role: 'owner', isBearerToken: true);
    }
    final m = _inviteCodePattern.firstMatch(text);
    if (m != null) {
      final code = '${m.group(1)!.toUpperCase()}-${m.group(2)!.toUpperCase()}';
      var srv = defaultServer;
      final srvMatch = RegExp(r'Server:\s*(https?://[^\s]+)', caseSensitive: false).firstMatch(text);
      if (srvMatch != null) srv = srvMatch.group(1)!.trim();
      return PairingInfo(code: code, server: srv);
    }
  }

  return null;
}

/// Launch the phone's SMS app with the pairing code and auto-open link.
Future<bool> sendInviteSms({
  required String code,
  required String server,
  String backup = '',
  String name = '',
  String role = 'verifier',
}) async {
  final msg = buildPairingMessage(code: code, server: server, backup: backup, name: name, role: role);
  final uri = Uri(scheme: 'sms', queryParameters: {'body': msg});
  try {
    return await launchUrl(uri, mode: LaunchMode.externalApplication);
  } catch (_) {
    return false;
  }
}

/// Launch the phone's Email app with the pairing code and auto-open link.
Future<bool> sendInviteEmail({
  required String code,
  required String server,
  String backup = '',
  String name = '',
  String role = 'verifier',
}) async {
  final msg = buildPairingMessage(code: code, server: server, backup: backup, name: name, role: role);
  final subject = role == 'owner'
      ? 'Guardian Security Center — Device Pairing Code'
      : 'Guardian Security Center — Family Circle Invite';
  final uri = Uri(
    scheme: 'mailto',
    query: 'subject=${Uri.encodeComponent(subject)}&body=${Uri.encodeComponent(msg)}',
  );
  try {
    return await launchUrl(uri, mode: LaunchMode.externalApplication);
  } catch (_) {
    return false;
  }
}

/// Show the pairing dialog (typed pairing code or opened automatically via deep link).
/// Never uses a QR scanner for unlinked initial setup.
Future<bool> showPairingDialog(
  BuildContext context, {
  required Api api,
  PairingInfo? initial,
  String defaultDeviceName = '',
  VoidCallback? onLinked,
}) async {
  final codeCtrl = TextEditingController(text: initial?.code ?? '');
  final nameCtrl = TextEditingController(
    text: (initial?.name.isNotEmpty == true) ? initial!.name : defaultDeviceName,
  );
  final srvCtrl = TextEditingController(
    text: (initial?.server.isNotEmpty == true)
        ? initial!.server
        : (api.primary.isNotEmpty ? api.primary : 'http://127.0.0.1:8080'),
  );
  final bkpCtrl = TextEditingController(
    text: (initial?.backup.isNotEmpty == true) ? initial!.backup : api.backup,
  );
  String? errorText;
  bool busy = false;

  final linked = await showDialog<bool>(
    context: context,
    builder: (d) => StatefulBuilder(
      builder: (d, set) => AlertDialog(
        title: Text(initial != null && initial.code.isNotEmpty ? 'Link Device with Pairing Code' : 'Enter Pairing Code'),
        content: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Text(
                'Enter the 10-character pairing code (or paste the invite link) sent to you via text or email.',
              ),
              const SizedBox(height: 14),
              TextField(
                controller: codeCtrl,
                autofocus: (initial?.code ?? '').isEmpty,
                textCapitalization: TextCapitalization.characters,
                decoration: const InputDecoration(
                  labelText: 'Pairing code or invite link',
                  hintText: 'ABCDE-23456',
                ),
                onChanged: (v) {
                  final parsed = parsePairingInput(v, defaultServer: srvCtrl.text, allowBareCode: false);
                  if (parsed != null && parsed.code != v) {
                    codeCtrl.text = parsed.code;
                    if (parsed.server.isNotEmpty) srvCtrl.text = parsed.server;
                    if (parsed.backup.isNotEmpty) bkpCtrl.text = parsed.backup;
                    if (parsed.name.isNotEmpty && nameCtrl.text.trim().isEmpty) nameCtrl.text = parsed.name;
                  }
                },
              ),
              const SizedBox(height: 12),
              TextField(
                controller: nameCtrl,
                autofocus: (initial?.code ?? '').isNotEmpty && nameCtrl.text.isEmpty,
                textCapitalization: TextCapitalization.words,
                maxLength: 60,
                decoration: const InputDecoration(
                  labelText: 'Device or person name',
                  hintText: 'Galaxy Z Fold 7',
                ),
              ),
              const SizedBox(height: 8),
              TextField(
                controller: srvCtrl,
                keyboardType: TextInputType.url,
                decoration: const InputDecoration(
                  labelText: 'Security Center address',
                ),
              ),
              if (errorText != null) ...[
                const SizedBox(height: 12),
                Text(
                  errorText!,
                  style: TextStyle(color: Theme.of(d).colorScheme.error, fontWeight: FontWeight.w600),
                ),
              ],
            ],
          ),
        ),
        actions: [
          TextButton(
            onPressed: busy ? null : () => Navigator.pop(d, false),
            child: const Text('Cancel'),
          ),
          FilledButton.icon(
            onPressed: busy
                ? null
                : () async {
                    final rawInput = codeCtrl.text.trim();
                    final parsed = parsePairingInput(rawInput, defaultServer: srvCtrl.text, allowBareCode: true);
                    final finalCode = parsed?.code ?? normalizeInviteCode(rawInput);
                    final finalSrv = (parsed?.server.isNotEmpty == true) ? parsed!.server : srvCtrl.text.trim();
                    final finalBkp = (parsed?.backup.isNotEmpty == true) ? parsed!.backup : bkpCtrl.text.trim();
                    final finalName = nameCtrl.text.trim().isNotEmpty
                        ? nameCtrl.text.trim()
                        : (parsed?.name.isNotEmpty == true ? parsed!.name : 'Phone');

                    if (finalCode.isEmpty || finalSrv.isEmpty) {
                      set(() => errorText = 'Enter the pairing code and Security Center address.');
                      return;
                    }
                    set(() {
                      busy = true;
                      errorText = null;
                    });
                    try {
                      if (parsed?.isBearerToken == true || finalCode.startsWith('gd_')) {
                        await api.save(finalSrv, finalCode, backupAddr: finalBkp);
                      } else {
                        await api.joinCircle(finalSrv, finalCode, finalName, backupAddr: finalBkp);
                      }
                      if (d.mounted) Navigator.pop(d, true);
                    } catch (e) {
                      set(() {
                        busy = false;
                        errorText = e.toString();
                      });
                    }
                  },
            icon: busy
                ? const SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2))
                : const Icon(Icons.link),
            label: const Text('Link Device'),
          ),
        ],
      ),
    ),
  );

  if (linked == true) {
    onLinked?.call();
    return true;
  }
  return false;
}

/// Sheet displaying a newly minted pairing code with Email, SMS/Text, Copy Link, and (only when [showQr] is true) Circle QR Code.
class InvitePairingSheet extends StatelessWidget {
  final String code;
  final String server;
  final String backup;
  final String name;
  final String role;
  final bool showQr;

  const InvitePairingSheet({
    super.key,
    required this.code,
    required this.server,
    this.backup = '',
    this.name = '',
    this.role = 'verifier',
    this.showQr = false,
  });

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final cs = Theme.of(context).colorScheme;
    final normCode = normalizeInviteCode(code);
    final servers = [server, if (backup.trim().isNotEmpty && backup != server) backup];
    final qrPayload = jsonEncode({'join': normCode, 'servers': servers, 'role': role, if (name.isNotEmpty) 'name': name});
    final deepLink = buildPairingDeepLink(code: normCode, server: server, backup: backup, name: name, role: role);

    return SafeArea(
      child: SingleChildScrollView(
        padding: const EdgeInsets.fromLTRB(24, 8, 24, 24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text(
              role == 'owner' ? 'Device Pairing Code' : 'Family Circle Invite Code',
              style: t.titleLarge?.copyWith(fontWeight: FontWeight.w800),
            ),
            const SizedBox(height: 6),
            Text(
              'Send this pairing code by text or email so tapping the link automatically opens Guardian, or type the code directly in the app. Single-use, valid for 24 hours.',
              style: t.bodyMedium,
              textAlign: TextAlign.center,
            ),
            const SizedBox(height: 16),
            InkWell(
              borderRadius: BorderRadius.circular(16),
              onTap: () {
                Clipboard.setData(ClipboardData(text: normCode));
                ScaffoldMessenger.of(context).showSnackBar(
                  const SnackBar(content: Text('Pairing code copied to clipboard')),
                );
              },
              child: Container(
                width: double.infinity,
                padding: const EdgeInsets.symmetric(vertical: 16, horizontal: 16),
                decoration: BoxDecoration(
                  color: cs.surfaceContainerHighest,
                  borderRadius: BorderRadius.circular(16),
                  border: Border.all(color: cs.primary.withValues(alpha: 0.4)),
                ),
                child: Column(
                  children: [
                    Text(
                      normCode,
                      style: t.headlineMedium?.copyWith(
                        fontWeight: FontWeight.w900,
                        letterSpacing: 3,
                        fontFeatures: const [FontFeature.tabularFigures()],
                      ),
                    ),
                    const SizedBox(height: 4),
                    Text(
                      'Tap code to copy · Type in Guardian → Settings',
                      style: t.bodySmall?.copyWith(color: cs.onSurfaceVariant),
                    ),
                  ],
                ),
              ),
            ),
            const SizedBox(height: 14),
            Row(
              children: [
                Expanded(
                  child: FilledButton.icon(
                    onPressed: () async {
                      final ok = await sendInviteSms(
                        code: normCode,
                        server: server,
                        backup: backup,
                        name: name,
                        role: role,
                      );
                      if (!ok && context.mounted) {
                        Clipboard.setData(ClipboardData(
                          text: buildPairingMessage(code: normCode, server: server, backup: backup, name: name, role: role),
                        ));
                        ScaffoldMessenger.of(context).showSnackBar(
                          const SnackBar(content: Text('Invite message copied to clipboard')),
                        );
                      }
                    },
                    icon: const Icon(Icons.sms_outlined),
                    label: const Text('Send Text'),
                  ),
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: FilledButton.tonalIcon(
                    onPressed: () async {
                      final ok = await sendInviteEmail(
                        code: normCode,
                        server: server,
                        backup: backup,
                        name: name,
                        role: role,
                      );
                      if (!ok && context.mounted) {
                        Clipboard.setData(ClipboardData(
                          text: buildPairingMessage(code: normCode, server: server, backup: backup, name: name, role: role),
                        ));
                        ScaffoldMessenger.of(context).showSnackBar(
                          const SnackBar(content: Text('Invite email copied to clipboard')),
                        );
                      }
                    },
                    icon: const Icon(Icons.email_outlined),
                    label: const Text('Send Email'),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 8),
            SizedBox(
              width: double.infinity,
              child: OutlinedButton.icon(
                onPressed: () {
                  Clipboard.setData(ClipboardData(text: deepLink));
                  ScaffoldMessenger.of(context).showSnackBar(
                    const SnackBar(content: Text('Auto-open app link copied')),
                  );
                },
                icon: const Icon(Icons.link),
                label: const Text('Copy Auto-Open App Link'),
              ),
            ),
            if (showQr) ...[
              const SizedBox(height: 18),
              const Divider(),
              const SizedBox(height: 8),
              Text(
                'Circle QR Code (for members who already have Guardian set up)',
                style: t.labelMedium?.copyWith(color: cs.onSurfaceVariant, fontWeight: FontWeight.w600),
                textAlign: TextAlign.center,
              ),
              const SizedBox(height: 10),
              Container(
                padding: const EdgeInsets.all(12),
                decoration: BoxDecoration(
                  color: Colors.white,
                  borderRadius: BorderRadius.circular(20),
                ),
                child: QrImageView(
                  data: qrPayload,
                  size: 190,
                  backgroundColor: Colors.white,
                ),
              ),
            ],
            const SizedBox(height: 16),
            SizedBox(
              width: double.infinity,
              child: FilledButton.tonal(
                onPressed: () => Navigator.pop(context),
                child: const Text('Done'),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
