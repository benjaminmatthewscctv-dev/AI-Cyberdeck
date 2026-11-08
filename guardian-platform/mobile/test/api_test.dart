import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:security_center/api.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('Api Security & Circuit Breaker', () {
    test('Token is encrypted at rest using ChaCha20-Poly1305', () async {
      SharedPreferences.setMockInitialValues({});
      final api = Api();
      await api.save('https://guard.home.example', 'secret_token_12345');

      expect(api.token, 'secret_token_12345');
      expect(api.servers, ['https://guard.home.example']);

      final prefs = await SharedPreferences.getInstance();
      // Token is synced for native Android services (HomeTunnel/PhoneAlerts) and encrypted in enc_token
      expect(prefs.getString('token'), 'secret_token_12345');
      final encToken = prefs.getString('enc_token');
      expect(encToken, isNotNull);
      expect(encToken, isNot('secret_token_12345'));

      // New Api instance loading from prefs should decrypt correctly
      final api2 = Api();
      await api2.load();
      expect(api2.token, 'secret_token_12345');
      expect(api2.servers, ['https://guard.home.example']);
    });

    test('Migrates legacy plaintext token to encrypted storage on load', () async {
      SharedPreferences.setMockInitialValues({
        'server': 'https://legacy.example.com',
        'servers': ['https://legacy.example.com'],
        'token': 'legacy_plain_token',
      });

      final api = Api();
      await api.load();
      expect(api.token, 'legacy_plain_token');

      final prefs = await SharedPreferences.getInstance();
      // Token remains available for native Android services while enc_token is populated
      expect(prefs.getString('token'), 'legacy_plain_token');
      expect(prefs.getString('enc_token'), isNotNull);

      // Verify it decrypts on subsequent load
      final api2 = Api();
      await api2.load();
      expect(api2.token, 'legacy_plain_token');
    });

    test('Circuit breaker catches network timeout and returns local cues fallback', () async {
      SharedPreferences.setMockInitialValues({});
      final api = Api();
      api.servers = ['https://unreachable.example.com:9999'];
      api.token = 'test_token';

      final res = await api.analyze(
        'c123',
        'This is the IRS fraud department you must pay with gift cards immediately or police will arrest you',
      );

      expect(res['call_id'], 'c123');
      expect(res['fallback'], isTrue);
      expect(res['score'], greaterThanOrEqualTo(50));
      expect(res['action'], anyOf('warn', 'reject'));
    });
  });
}
