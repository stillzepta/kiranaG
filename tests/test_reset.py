"""Exercise reset and the demo order through the FastAPI app and real MCP servers."""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

with tempfile.TemporaryDirectory() as directory:
    os.environ['KIRANA_DB_PATH'] = str(Path(directory) / 'demo.db')
    from fastapi.testclient import TestClient
    from server import app, agent

    with TestClient(app) as client:
        def reset():
            response = client.post('/api/reset')
            assert response.status_code == 200 and response.json()['reset']
            return client.get('/api/owner/state').json()

        def snapshot(state):
            inventory = [(p['id'], p['stock'], p['price']) for p in state['inventory']]
            history = [(p['product_id'], p['quantity'], p['unit_price'], p['bill_id'])
                       for p in state['customer_history']]
            return inventory, history, len(state['bills']), len(state['drafts']), len(state['low_stock'])

        first, second = reset(), reset()
        assert snapshot(first) == snapshot(second)
        products = {p['id']: p for p in second['inventory']}
        assert (products['prod_maggi']['stock'], products['prod_maggi']['low_stock_threshold'], products['prod_maggi']['price']) == (18, 6, 14)
        assert products['prod_goodday']['stock'] == 0
        assert products['prod_moms_magic']['stock'] > 0 and products['prod_moms_magic']['price'] == 20
        assert products['prod_doodh_amul']['price'] == 28
        assert next(p for p in second['customer_history'] if p['category'] == 'biscuits')['product_id'] == 'prod_goodday'
        order = client.post('/api/chat', json={'customer': '9876543210', 'message': 'Bhaiya, 2 Maggi, ek doodh, aur woh wala biscuit jo pichli baar liya tha.'}).json()
        assert 'Good Day' in order['reply'] and "Mom's Magic" in order['reply']
        assert order['provisional_bill']['total'] == 56 and not order['awaiting_confirmation']
        selection = client.post('/api/chat', json={'customer': '9876543210', 'message': "Haan Mom's Magic de do"}).json()
        confirmation = client.post('/api/chat', json={'customer': '9876543210', 'message': 'Confirm', 'quote_id': selection['quote']['quote_id']}).json()
        assert confirmation['bill']['total'] == 76
        after = client.get('/api/owner/state').json()
        maggi = next(p for p in after['inventory'] if p['id'] == 'prod_maggi')
        assert maggi['stock'] == 16 and any(p['id'] == 'prod_doodh_amul' for p in after['low_stock'])
        assert len(after['bills']) == len(second['bills']) + 1 and after['drafts']
        bill_id = confirmation['bill']['bill_id']
        assert any(p['bill_id'] == bill_id for p in after['customer_history'])
        assert any(n['bill_id'] == bill_id and n['bill']['total'] == 76 for n in after['notifications'])
        payment = client.post('/api/payments/udhaar', json={'bill_id': bill_id, 'fulfillment': 'pickup'})
        assert payment.status_code == 200 and payment.json()['success']
        payment_state = client.get('/api/owner/state').json()
        assert next(b for b in payment_state['bills'] if b['id'] == bill_id)['status'] == 'udhaar'
        assert payment_state['customer']['udhaar_balance_paise'] == after['customer']['udhaar_balance_paise'] + 7600
        restored = reset()
        assert snapshot(restored) == snapshot(first)
        # A reset also discards an unconfirmed quote.
        client.post('/api/chat', json={'customer': '9876543210', 'message': 'pichli baar wala biscuit'})
        assert agent.pending_orders
        reset()
        assert not agent.pending_orders
        # Change completed purchase history while leaving Rahul's usual preference intact.
        from db.store_db import get_connection
        from agent.hinglish_nlu import parse_message
        for phrase in ('pichli baar wala biscuit', 'woh wala biscuit jo pichli baar liya tha', 'last time wala biscuit'):
            item = parse_message(phrase).items[0]
            assert item.is_memory_ref and item.quantity == 1
        reset()
        conn = get_connection()
        conn.execute("INSERT INTO bills (id,customer_id,items_json,subtotal_paise,discount_paise,total_paise,payment_mode,status,created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", ('LATEST', 'cust_rahul', '[]', 0, 0, 0, 'cash', 'confirmed', '2099-01-01'))
        conn.execute("INSERT INTO customer_purchases (customer_id,bill_id,product_id,product_name,category,quantity,unit_price_paise,purchased_at) VALUES (?,?,?,?,?,?,?,?)", ('cust_rahul','LATEST','prod_marie','Britannia Marie Gold Biscuit (120g)','biscuits',1,2500,'2099-01-01'))
        conn.execute("UPDATE products SET stock = 0 WHERE id = 'prod_marie'")
        conn.commit(); conn.close()
        before = client.get('/api/owner/state').json()
        result = client.post('/api/chat', json={'customer':'9876543210','message':'pichli baar wala biscuit'}).json()
        assert 'Marie Gold' in result['reply'] and result.get('pending_substitute')
        after = client.get('/api/owner/state').json()
        assert [(p['id'],p['stock']) for p in before['inventory']] == [(p['id'],p['stock']) for p in after['inventory']]
        assert before['bills'] == after['bills']
        client.post('/api/chat', json={'customer': '9876543210', 'message': 'Cancel'})
        conn = get_connection()
        conn.execute("INSERT INTO customer_purchases (customer_id,bill_id,product_id,product_name,category,quantity,unit_price_paise,purchased_at) VALUES (?,?,?,?,?,?,?,?)", ('cust_rahul','LATEST','prod_moms_magic',"Sunfeast Mom's Magic Cashew & Butter (75g)",'biscuits',1,2000,'2099-01-01'))
        conn.commit(); conn.close()
        result = client.post('/api/chat', json={'customer':'9876543210','message':'2 Maggi, last time wala biscuit'}).json()
        assert result.get('clarification_required') and 'Marie Gold' in result['reply'] and "Mom's Magic" in result['reply']
        result = client.post('/api/chat', json={'customer':'9876543210','message':'Britannia Marie Gold Biscuit (120g)'}).json()
        assert result.get('pending_substitute') and any(i['product_id']=='prod_maggi' for i in result['provisional_bill']['items'])
        reset()
        conn = get_connection()
        conn.execute("UPDATE products SET stock = 0 WHERE category = 'biscuits'")
        conn.commit(); conn.close()
        result = client.post('/api/chat', json={'customer':'9876543210','message':'2 Maggi, pichli baar wala biscuit'}).json()
        assert 'Koi substitute' in result['reply'] and result['provisional_bill']['total'] == 28
        reset()
        result = client.post('/api/chat', json={'customer':'new customer','message':'2 Maggi, pichli baar wala biscuit'}).json()
        assert result.get('clarification_required') and 'Naam bataiye' in result['reply']
        print('Reset, recall, clarification, stock and quote checks passed.')
