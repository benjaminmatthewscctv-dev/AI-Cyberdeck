import 'package:flutter_test/flutter_test.dart';
import 'package:security_center/cues.dart';
import 'package:security_center/learned_cues.dart';

void main() {
  tearDown(() => extraPatterns.clear());

  test('approved phrases from the node join the on-phone engine', () {
    const line = "you've been chosen for a work from home job we just need you to buy the equipment first";
    final before = CallState()..feed(line);
    LearnedCues.apply([
      {'signal': 'payment_odd', 'pattern': r'\bbuy\W+the\W+equipment\W+first\b'},
    ]);
    expect(LearnedCues.active, 1);
    final after = CallState()..feed(line);
    expect(after.hits.containsKey('payment_odd'), isTrue);
    expect(after.score, greaterThan(before.score));
  });

  test('anything that is not the node\'s phrase shape is ignored', () {
    LearnedCues.apply([
      {'signal': 'urgency', 'pattern': r'(a+)+$'},                 // arbitrary regex
      {'signal': 'no_such_signal', 'pattern': r'\bbuy\W+now\b'},  // unknown signal
      {'signal': 'urgency', 'pattern': 'plain words'},             // no word boundaries
      'not a map',
    ]);
    expect(LearnedCues.active, 0);
  });
}
