// Part 9 P1: HTTPS for the app without Tailscale. The serverAllowed matrix for production and testing builds,
// and the migration of stored node lists to the node's own https name.
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:security_center/api.dart';
import 'package:security_center/testing_phase.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  const home = 'https://smith-home.duckdns.org:8443';

  group('serverAllowed', () {
    test('https is allowed everywhere, in both builds', () {
      for (final testing in [true, false]) {
        for (final u in [home, 'https://laptop.example.ts.net', 'https://192.168.1.32:8443', 'https://guard.example.com']) {
          expect(serverAllowed(Uri.parse(u), testing: testing), isTrue, reason: '$u testing=$testing');
        }
      }
    });

    test('production: plain http only to the tunnel address and loopback', () {
      for (final u in ['http://10.66.66.1:8080', 'http://127.0.0.1:8080', 'http://localhost:8080', 'http://[::1]:8080']) {
        expect(serverAllowed(Uri.parse(u), testing: false), isTrue, reason: u);
      }
      for (final u in ['http://192.168.1.32:8080', 'http://10.66.66.2:8080', 'http://100.101.188.108:8080',
                       'http://laptop.example.ts.net', 'http://deckhub:8081', 'http://smith-home.duckdns.org:8443',
                       'ftp://127.0.0.1', 'https://']) {
        expect(serverAllowed(Uri.parse(u), testing: false), isFalse, reason: u);
      }
    });

    test('testing: also the home network and Tailscale, never public names over http', () {
      for (final u in ['http://192.168.1.32:8080', 'http://100.101.188.108:8080', 'http://deckhub:8081',
                       'http://172.20.0.4:8080', 'http://laptop.example.ts.net']) {
        expect(serverAllowed(Uri.parse(u), testing: true), isTrue, reason: u);
      }
      for (final u in ['http://172.40.0.4:8080', 'http://smith-home.duckdns.org:8443', 'http://evil.example']) {
        expect(serverAllowed(Uri.parse(u), testing: true), isFalse, reason: u);
      }
    });

    test('the default follows the build switch (tests run as a production build)', () {
      expect(testingPhase, isFalse);
      expect(serverAllowed(Uri.parse('http://192.168.1.32:8080')), isFalse);
      expect(serverAllowed(Uri.parse('http://10.66.66.1:8080')), isTrue);
    });
  });

  group('migrateServers', () {
    test('the https name goes first, unusable http entries are dropped, duplicates go', () {
      final out = Api.migrateServers(
          ['http://192.168.1.32:8080', 'https://laptop.example.ts.net/', 'http://10.66.66.1:8080', 'https://laptop.example.ts.net'],
          https: home);
      expect(out, [home, 'https://laptop.example.ts.net', 'http://10.66.66.1:8080']);
      // learning the same name again changes nothing
      expect(Api.migrateServers(out, https: home), out);
    });

    test('a list with nothing usable keeps the tunnel address instead of unlinking the phone', () {
      expect(Api.migrateServers(['http://192.168.1.32:8080'], fallback: ''), [Api.tunnelServer]);
      // a phone linked over plain http keeps a way home through the built-in https address
      expect(Api.migrateServers(['http://192.168.1.32:8080'], fallback: 'https://home.example.ts.net'),
          ['https://home.example.ts.net']);
      expect(Api.migrateServers(['https://a.example'], fallback: 'https://home.example.ts.net'),
          ['https://a.example', 'https://home.example.ts.net']);
      expect(Api.migrateServers([], fallback: 'https://home.example.ts.net'), isEmpty);         // not linked: nothing
      expect(Api.migrateServers([]), isEmpty);
      expect(Api.migrateServers(['http://192.168.1.32:8080'], https: home), [home]);
    });

    test('only an https address is ever taken from the node', () {
      expect(Api.migrateServers(['https://laptop.example.ts.net'], https: 'http://smith-home.duckdns.org:8080'),
          ['https://laptop.example.ts.net']);
    });

    test('load() migrates what an older testing build stored, for the native helpers too', () async {
      SharedPreferences.setMockInitialValues({
        'servers': ['http://192.168.1.32:8080', 'https://laptop.example.ts.net'],
        'server': 'http://192.168.1.32:8080',
        'token': 'tok',
      });
      final api = Api();
      await api.load();
      expect(api.servers, ['https://laptop.example.ts.net']);
      final p = await SharedPreferences.getInstance();
      expect(p.getStringList('servers'), ['https://laptop.example.ts.net']);
      expect(p.getString('server'), 'https://laptop.example.ts.net');
    });

    test('save() drops a backup this build cannot use but keeps the link', () async {
      SharedPreferences.setMockInitialValues({});
      final api = Api();
      await api.save(home, 'tok', backupAddr: 'http://192.168.1.32:8080');
      expect(api.servers, [home]);
      await expectLater(api.save('http://192.168.1.32:8080', 'tok'), throwsA(isA<ApiError>()));
    });
  });
}
