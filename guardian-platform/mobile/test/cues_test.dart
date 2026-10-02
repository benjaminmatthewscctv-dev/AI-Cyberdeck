import 'package:flutter_test/flutter_test.dart';
import 'package:security_center/cues.dart';

void main() {
  test('clean call stays clear', () {
    final s = CallState()..feed('Hi Mom, want to do lunch Sunday?');
    expect(s.level, 'clear'); expect(s.score, 0);
  });
  test('IRS gift cards is danger', () {
    final s = CallState()..feed('This is the IRS. There is a warrant. Buy gift cards right now and read me the numbers. Do not tell anyone.');
    expect(s.level, 'danger');
    expect(s.cues.map((c) => c.key).toSet(), containsAll(['gov_impersonation', 'payment_odd', 'urgency', 'secrecy', 'combo']));
  });
  test('dedupes repeated evidence', () {
    final s = CallState()..feed('act right now');
    final first = s.score;
    s.feed('act right now');
    expect(s.score, first);
  });
  test('an ordinary automated call stays clear', () {
    final s = CallState()..feed('this is an automated reminder from your pharmacy press one to confirm your refill');
    expect(s.level, 'clear');
    expect(CallState()..feed('please stay on the line to speak with a representative'), isA<CallState>().having((x) => x.hits.containsKey('secrecy'), 'secrecy', false));
  });
  test('a machine running a scam script is danger', () {
    final s = CallState()..feed('i am a virtual assistant from your bank fraud team')..feed('please read me the six digit code we sent you');
    expect(s.level, 'danger');
    expect(s.combosHit, contains('A recording or AI voice asking for codes or passwords'));
  });
  test('word-for-word repetition and the robot check count as machine tells', () {
    final s = CallState()..feed('we are calling about the balance on your account today okay');
    expect(s.hits.containsKey('automated_caller'), false);
    expect(s.feed('We are calling about the balance on your account today, OKAY!').map((c) => c.key), ['automated_caller']);
    final m = CallState()..feed('you must pay with gift cards today');
    final before = m.score;
    expect(m.mark('automated_caller', 'did not answer a simple off-script question').map((c) => c.key).toSet(), {'automated_caller', 'combo'});
    expect(m.score, greaterThan(before));
    expect(m.mark('no_such_signal', 'x'), isEmpty);
  });
}
