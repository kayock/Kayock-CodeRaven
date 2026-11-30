def risky(user_sql):
    import sqlite3
    conn = sqlite3.connect(":memory:")
    return conn.execute("SELECT * FROM t WHERE x = '" + user_sql + "'").fetchall()
