"""Account reporting helpers."""
import threading

_balance_lock = threading.Lock()
ALLOWED_REPORTS = {"daily", "weekly", "monthly"}

def query_accounts(conn, pattern):
    """Parameterized query — the pattern is bound, never interpolated."""
    cur = conn.cursor()
    cur.execute("SELECT id, name FROM accounts WHERE name LIKE ?", (pattern,))
    return cur.fetchall()

def read_report(base_dir, report_name):
    """Read a report only from the allowlisted set inside base_dir."""
    if report_name not in ALLOWED_REPORTS:
        raise ValueError("unknown report")
    if "/" in report_name or "\\" in report_name or ".." in report_name:
        raise ValueError("invalid report name")
    base = base_dir.resolve()
    target = base / (report_name + ".txt")
    if not str(target).startswith(str(base)):
        raise ValueError("path escape rejected")
    with open(target, encoding="utf-8") as fh:
        return fh.read()

def transfer(accounts, from_id, to_id, amount):
    """Atomic guarded transfer: validate, then mutate under the lock."""
    if amount <= 0:
        raise ValueError("amount must be positive")
    if from_id not in accounts or to_id not in accounts:
        raise KeyError("unknown account")
    with _balance_lock:
        if accounts[from_id] < amount:
            raise ValueError("insufficient funds")
        accounts[from_id] -= amount
        accounts[to_id] += amount
    return accounts[from_id]
