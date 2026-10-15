import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:security_center/calls.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('suspect call round-trips through JSON with its transcript and duration', () {
    final c = SuspectCall(id: 'c1', number: '+12565550100', at: 1000, action: 'silence', category: 'spam',
        durationSec: 125, durationFromLog: true, transcript: ['this is [NAME] from the irs'], score: 60, cues: ['Pretends to be the IRS']);
    final back = SuspectCall.fromJson(c.toJson());
    expect(back.number, '+12565550100');
    expect(back.durationSec, 125);
    expect(back.durationFromLog, isTrue);
    expect(back.transcript.single, contains('irs'));
    expect(back.level, 'warning');
    expect(back.hasTranscript, isTrue);
  });

  test('durations read naturally', () {
    expect(formatDuration(null), 'duration unknown');
    expect(formatDuration(42), '42s');
    expect(formatDuration(125), '2m 05s');
  });

  test('store keeps transcripts on the phone and deletes them on request', () async {
    SharedPreferences.setMockInitialValues({});
    // no native side in tests: the drain call is simply skipped
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMethodCallHandler(const MethodChannel('securitycenter/calls'), null);
    final s = CallStore();
    await s.load();
    final c = s.manual('+12565550100');
    await s.attach(c, transcript: ['send gift cards'], score: 80, cues: ['Asks for gift cards'], listenedSec: 30);
    final again = CallStore();
    await again.load();
    expect(again.calls.single.transcript, ['send gift cards']);
    expect(again.calls.single.durationSec, 30);
    await again.deleteTranscript(again.calls.single);
    final third = CallStore();
    await third.load();
    expect(third.calls.single.hasTranscript, isFalse);
    expect(third.calls.single.number, '+12565550100');          // the call stays, only the words go
  });
}
