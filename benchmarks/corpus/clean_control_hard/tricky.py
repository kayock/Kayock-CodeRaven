"""User query helpers."""

def query_users(conn, pattern):
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE name LIKE ?", (pattern,))
    return cur.fetchall()

def eval_expr(expr_eval):
    # parameter *named* eval-ish; only arithmetic comparisons, no eval() call
    return expr_eval if isinstance(expr_eval, int) else 0
