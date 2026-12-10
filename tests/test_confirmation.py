"""Check quote actions and transactional checkout against the app and MCP servers."""
import os
import sys
import tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

with tempfile.TemporaryDirectory() as directory:
    os.environ['KIRANA_DB_PATH'] = str(Path(directory) / 'demo.db')
    from fastapi.testclient import TestClient
    from db.store_db import get_connection
    from mcp_servers.billing_server import checkout_quote
    from server import app
    with TestClient(app) as client:
        def reset():
            assert client.post('/api/reset').status_code == 200
        def chat(message, customer='9876543210', quote_id=None):
            response = client.post('/api/chat', json={'customer': customer, 'message': message, 'quote_id': quote_id})
            assert response.status_code == 200
            return response.json()
        def state(): return client.get('/api/owner/state').json()
        def order(): return chat('Bhaiya, 2 Maggi, ek doodh, aur woh wala biscuit jo pichli baar liya tha.')
        def stock(s): return {p['id']: p['stock'] for p in s['inventory']}
        reset()
        assert 'Confirm Mom' not in client.get('/').text
        before = state(); quote = order(); q = quote['quote']
        assert quote['provisional_bill']['total'] == 56 and "Mom's Magic" in quote['reply']
        assert stock(before) == stock(state()) and before['bills'] == state()['bills']
        mismatch = chat('Haan, Tiger de do', quote_id=q['quote_id'])
        assert mismatch.get('quote') and not mismatch.get('bill')
        assert client.get('/api/cart').json()['cart']['pending_substitute']
        selected = chat("Haan, Mom's Magic de do", quote_id=mismatch['quote']['quote_id'])
        q = selected['quote']
        assert selected['provisional_bill']['total'] == 76 and selected['awaiting_confirmation']
        result = chat('confirm', quote_id=q['quote_id'])
        assert result['bill']['total'] == 76
        retry = checkout_quote(q['quote_id'], result['customer']['id'], q['items'])
        assert retry['bill_id'] == result['bill']['bill_id'] and retry['idempotent_replay']
        duplicate = chat('confirm order', quote_id=q['quote_id'])
        assert duplicate['bill']['bill_id'] == result['bill']['bill_id'] and duplicate['bill']['idempotent_replay']
        after = state(); assert stock(before)['prod_maggi'] - stock(after)['prod_maggi'] == 2
        assert len(after['bills']) == len(before['bills']) + 1
        reset(); q = order()['quote']
        removed = chat('biscuit rehne do', quote_id=q['quote_id'])
        assert removed['provisional_bill']['total'] == 56 and removed['quote']['quote_id'] != q['quote_id']
        assert len(state()['bills']) == 1
        assert chat('haan', quote_id=removed['quote']['quote_id'])['bill']['total'] == 56
        reset(); q = order()['quote']
        changed_option = chat('Marie Gold', quote_id=q['quote_id'])
        updated_quote = changed_option['quote']
        assert updated_quote['quote_id'] != q['quote_id']
        assert any(item['product_id'] == 'prod_marie' for item in updated_quote['items'])
        assert len(state()['bills']) == 1
        assert chat('confirm', quote_id=updated_quote['quote_id'])['bill']['total'] == 81
        reset(); q = order()['quote']; chat('cancel', quote_id=q['quote_id'])
        assert not chat('haan', quote_id=q['quote_id']).get('bill')
        assert not chat('haan', customer='9811223344').get('bill')
        reset(); order(); q = chat("Mom's Magic")['quote']; before = state()
        conn = get_connection(); conn.execute("UPDATE products SET price_paise = 2500 WHERE id = 'prod_moms_magic'"); conn.commit(); conn.close()
        changed = chat('haan', quote_id=q['quote_id'])
        assert changed['provisional_bill']['total'] == 81 and changed['quote']['quote_id'] != q['quote_id']
        assert stock(before) == stock(state()) and before['bills'] == state()['bills']
        reset(); order(); q = chat("Mom's Magic")['quote']; before = state()
        conn = get_connection(); conn.execute("UPDATE products SET stock = 0 WHERE id = 'prod_moms_magic'"); conn.commit(); conn.close()
        changed = chat('haan', quote_id=q['quote_id'])
        assert changed['provisional_bill']['total'] == 56 and 'stock' in changed['reply'].lower()
        assert len(state()['bills']) == len(before['bills']) and stock(state())['prod_maggi'] == stock(before)['prod_maggi']
        reset()
        multi = chat('2 Maggi 1 doodh 2 Maggi')
        assert {i['product_id']: i['qty'] for i in multi['quote']['items']} == {'prod_maggi': 4, 'prod_doodh_amul': 1}
        assert multi['provisional_bill']['total'] == 84
        chat('cancel')
        partial = chat('दो मैगी, unknownitem, एक दूध')
        assert partial['pending_substitute'] and not partial['awaiting_confirmation']
        assert chat('skip')['provisional_bill']['total'] == 56
        print('Confirmation, retry, cancellation, customer isolation, stock and price checks passed.')
