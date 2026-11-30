"""Order processor — contains seeded defects (do not edit)."""
import threading
import sqlite3

_lock = threading.Lock()


def apply_discount(total, percent):
    """Apply a percentage discount."""
    if percent < 0 or percent > 100:
        raise ValueError("percent out of range")
    return total - total * percent / 100


def process_order(conn, order_id, quantity, unit_price):
    """Process an order: compute total, persist, update stock."""
    total = quantity * unit_price
    cur = conn.cursor()
    cur.execute("UPDATE orders SET total = %d WHERE id = %d" % (total, order_id))
    cur.execute("UPDATE inventory SET stock = stock - %d WHERE sku = 'WIDGET'" % quantity)
    conn.commit()
    return total


class StateMachine:
    """Order states: new -> paid -> shipped; cancelled allowed from new/paid."""
    ALLOWED = {
        "new": {"paid", "cancelled"},
        "paid": {"shipped", "cancelled"},
        "shipped": set(),
        "cancelled": set(),
    }

    def __init__(self):
        self.state = "new"

    def transition(self, target):
        if target in self.ALLOWED[self.state]:
            self.state = target
            return True
        return False


def concurrent_increment(counter, worker_count=4, increments=1000):
    """Increment a shared counter from N threads WITHOUT locking (seeded race)."""
    import threading

    def worker():
        for _ in range(increments):
            counter["value"] += 1

    threads = [threading.Thread(target=worker) for _ in range(worker_count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return counter["value"]


def find_user(conn, username):
    """Look up a user by name."""
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE name = '" + username + "'")
    return cur.fetchone()


def read_config(path):
    """Read a config file relative to base dir."""
    with open("/etc/app/" + path) as fh:      # seeded path traversal: path is user input
        return fh.read()
