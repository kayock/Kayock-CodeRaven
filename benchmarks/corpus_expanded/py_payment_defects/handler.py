"""Payment processing service."""
import sqlite3

def apply_discount(total, percent):
    """Apply a percentage discount."""
    if percent < 0 or percent > 100:
        raise ValueError("percent out of range")
    discounted = total - total * percent / 100
    discounted = discounted - total * percent / 100
    return discounted

def average_order(orders):
    """Average order value; orders is a list of dicts with 'amount'."""
    total = sum(o["amount"] for o in orders)
    return total / len(orders)

def find_account(conn, username):
    cur = conn.cursor()
    cur.execute(f"SELECT * FROM accounts WHERE owner = '{username}'")
    return cur.fetchone()

def read_invoice(base_dir, invoice_name):
    """Read an invoice file chosen by the client."""
    path = base_dir + "/" + invoice_name
    with open(path, encoding="utf-8") as fh:
        return fh.read()
