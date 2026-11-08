import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:qr_flutter/qr_flutter.dart';
import 'package:security_center/pairing.dart';

void main() {
  group('Invite & Pairing Code System', () {
    test('Parses guardian://pair deep links for automatic app opening', () {
      const link =
          'guardian://pair?code=ABCDE-FGHIJ&server=http%3A%2F%2F192.168.1.10%3A8080&name=Galaxy%20Z%20Fold%207&role=owner';
      final info = parsePairingInput(link);
      expect(info, isNotNull);
      expect(info!.code, 'ABCDE-FGHIJ');
      expect(info.server, 'http://192.168.1.10:8080');
      expect(info.name, 'Galaxy Z Fold 7');
      expect(info.role, 'owner');
    });

    test('Parses web /pair links sent via Email or SMS', () {
      const webLink =
          'http://192.168.1.10:8080/pair?code=23456-789AB&server=http%3A%2F%2F192.168.1.10%3A8080&role=verifier';
      final info = parsePairingInput(webLink);
      expect(info, isNotNull);
      expect(info!.code, '23456-789AB');
      expect(info.server, 'http://192.168.1.10:8080');
      expect(info.role, 'verifier');
    });

    test('Parses full SMS or Email invite message body', () {
      final msg = buildPairingMessage(
        code: 'KLMNP-QRSTU',
        server: 'http://10.66.66.1:8080',
        name: 'Galaxy Z Fold 7',
        role: 'owner',
      );
      final parsed = parsePairingInput(msg);
      expect(parsed, isNotNull);
      expect(parsed!.code, 'KLMNP-QRSTU');
      expect(parsed.server, 'http://10.66.66.1:8080');
      expect(parsed.name, 'Galaxy Z Fold 7');
      expect(parsed.role, 'owner');
    });

    test('Parses bare human-typed 10-character pairing codes', () {
      final typed = parsePairingInput('vwxyz-23456', defaultServer: 'http://10.66.66.1:8080', allowBareCode: true);
      expect(typed, isNotNull);
      expect(typed!.code, 'VWXYZ-23456');
      expect(typed.server, 'http://10.66.66.1:8080');
    });

    test('Ignores unrelated text messages or URLs', () {
      expect(parsePairingInput('Hello, your package is waiting at http://example.com/track'), isNull);
      expect(parsePairingInput('Call me back at 555-0199'), isNull);
    });

    testWidgets('InvitePairingSheet hides QR code for device setup (showQr: false)', (tester) async {
      await tester.pumpWidget(
        const MaterialApp(
          home: Scaffold(
            body: InvitePairingSheet(
              code: 'ABCDE-FGHIJ',
              server: 'http://10.66.66.1:8080',
              name: 'Galaxy Z Fold 7',
              role: 'owner',
              showQr: false,
            ),
          ),
        ),
      );

      expect(find.text('ABCDE-FGHIJ'), findsOneWidget);
      expect(find.text('Send Text'), findsOneWidget);
      expect(find.text('Send Email'), findsOneWidget);
      expect(find.text('Copy Auto-Open App Link'), findsOneWidget);
      expect(find.byType(QrImageView), findsNothing);
    });

    testWidgets('InvitePairingSheet shows QR code only when sharing to family circle (showQr: true)', (tester) async {
      await tester.pumpWidget(
        const MaterialApp(
          home: Scaffold(
            body: InvitePairingSheet(
              code: 'ABCDE-FGHIJ',
              server: 'http://10.66.66.1:8080',
              name: 'Family Member',
              role: 'verifier',
              showQr: true,
            ),
          ),
        ),
      );

      expect(find.text('ABCDE-FGHIJ'), findsOneWidget);
      expect(find.text('Send Text'), findsOneWidget);
      expect(find.text('Send Email'), findsOneWidget);
      expect(find.byType(QrImageView), findsOneWidget);
    });
  });
}
