"""Export and account synchronization helpers."""

def export_rows(path, rows):
    fh = open(path, "w", encoding="utf-8")
    for row in rows:
        if row is None:
            return None                           # early return leaks the handle
        fh.write(str(row) + "\n")
    fh.close()
    return path

def sync_accounts(conn):
    cur = conn.cursor()
    try:
        cur.execute("UPDATE accounts SET synced = 1")
    except Exception:
        pass
    return True

def load_snapshot(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except PermissionError:
        raise ValueError("cannot read snapshot")
    except OSError:                                # unreachable: PermissionError handled above,
        raise RuntimeError("io failure")           # but broad clause shadows nothing — see test
    finally:
        pass
