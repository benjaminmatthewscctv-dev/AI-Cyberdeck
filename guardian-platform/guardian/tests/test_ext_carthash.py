"""The browser extension's cart hash (extension/carthash.js) must equal the server's purchases.cart_hash() byte for
byte: an approval is bound to the hash, so any difference would refuse every web approval as "the cart changed".
Runs the extension's own node test, then (once guardian_features/purchases.py exists) compares a few carts directly."""
import inspect
import json
import shutil
import subprocess
from pathlib import Path

import pytest

EXT = Path(__file__).resolve().parents[2] / "extension"
NODE = shutil.which("node")

CARTS = [
    {"currency": "USD", "merchant": "example-shop.com", "total": 57.5,
     "items": [{"name": "Tea kettle", "qty": 1, "price": "34.00"}, {"name": "Café mug ☕", "qty": 2, "price": 11.75}]},
    {"currency": "USD", "merchant": "kroger.com", "total": "42", "items": []},
    {"currency": "USD", "merchant": "target.com", "total": 1234.5, "items": [{"name": "Zebra \"toy\"", "qty": 3, "price": 9.99},
                                                                           {"name": "apple", "qty": 1, "price": 1204.53}]},
    {"currency": " gbp ", "merchant": {"name": "  Corner  Shop "}, "total": "$1,236.005",       # white space, $ and commas,
     "items": [{"name": "b  x", "qty": "2.5", "price": "$1,234.505"}, {"name": "b x", "qty": None, "price": None},  # half-up, ties,
               {"name": "😀 tee", "qty": 1, "price": 0.125}]},                                     # astral characters
    {"currency": "usd", "merchant": {"name": "Kroger", "domain": "www.Kroger.com"}, "total": 9.48,              # the docstring example
     "items": [{"name": "Milk", "qty": 2, "price": 3.49}, {"name": "Bread", "qty": 1, "price": 2.5}]},
]


def _js_hash(cart):
    r = subprocess.run([NODE, str(EXT / "test" / "carthash.test.js"), "--hash", json.dumps(cart)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[:400]
    return json.loads(r.stdout)["hash"]


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_extension_node_test_passes():
    r = subprocess.run([NODE, str(EXT / "test" / "carthash.test.js")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, (r.stdout + r.stderr)[-800:]


def _server_hash(fn, cart):
    """purchases.cart_hash may take the cart as one dict or as keywords; accept either shape."""
    params = list(inspect.signature(fn).parameters)
    if len(params) == 1:
        return fn(cart)
    kw = {k: cart[k] for k in ("merchant", "items", "total", "currency") if k in params}
    return fn(**kw)


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_extension_hash_matches_server():
    purchases = pytest.importorskip("guardian.guardian_features.purchases")
    fn = getattr(purchases, "cart_hash", None)
    if fn is None:
        pytest.skip("purchases.cart_hash() not built yet")
    for cart in CARTS:
        assert _js_hash(cart) == _server_hash(fn, cart), cart
