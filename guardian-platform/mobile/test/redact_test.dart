import 'package:flutter_test/flutter_test.dart';
import 'package:security_center/redact.dart';

void main() {
  test('strips identifiers, keeps amounts, returns indicators', () {
    final r = redact('my name is Ben and my social is 412-55-6789, routing 062000019, card 4111 1111 1111 1111, '
        'the code is 483921, I owe \$4,000, send it to bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq');
    for (final tag in ['[NAME]', '[SSN]', '[ROUTING]', '[CARD]', '[CODE]', '[CRYPTO]']) { expect(r.text, contains(tag)); }
    expect(r.text, contains('\$4,000'));
    expect(r.text, isNot(contains('412-55-6789')));
    expect(r.indicators, [{'kind': 'crypto', 'value': 'bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq'}]);
  });
  test('spoken digits and luhn gate', () {
    expect(redact('four one two five five six seven eight nine').text, contains('[SSN]'));
    expect(redact('order 1234 5678 9012 3456').text, isNot(contains('[CARD]')));
    expect(redact('card 5555 5555 5555 4444').text, contains('[CARD]'));
  });
  test('callback numbers become indicators', () {
    final r = redact('call me back at 256-555-0199 or email refund@irs-help.com');
    expect(r.text, contains('[PHONE]'));
    expect(r.indicators.map((i) => i['kind']).toSet(), {'phone', 'email'});
  });
}
