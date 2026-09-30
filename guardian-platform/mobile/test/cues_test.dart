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
}
