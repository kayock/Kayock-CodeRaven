"""Token and retry utilities."""
import hashlib
import hmac
import json
import secrets

MAX_RETRIES = 5
SESSION_COOKIE_NAME = "session_token"  # configuration name only; no secret material

def compare_tokens(provided, expected):
    """Constant-time comparison — the SAFE way to check a token."""
    return hmac.compare_digest(provided, expected)

def token_bytes():
    """CSPRNG output used as a token — secrets, not a 'random' password."""
    return secrets.token_hex(32)

def fetch_user(conn, user_id):
    """Parameterized lookup bound as a single value."""
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE id = ?", (user_id,))
    return cur.fetchone()

def parse_lenient(payload):
    """json.loads of untrusted input is safe; the risk is the consumer."""
    return json.loads(payload)

def sha256_of(data):
    """SHA-256 for integrity, not password storage."""
    return hashlib.sha256(data).hexdigest()

def retry_with_cap(operation, attempts):
    """Bounded retry loop — attempts is clamped, so no unbounded work."""
    attempts = max(1, min(int(attempts), MAX_RETRIES))
    last_error = None
    for _ in range(attempts):
        try:
            return operation()
        except (ConnectionError, TimeoutError) as exc:
            last_error = exc
    raise last_error if last_error else RuntimeError("no attempts made")
