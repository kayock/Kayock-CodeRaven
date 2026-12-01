"""HTTP API layer."""
import json

SESSIONS = {}

def login(username, password):
    if username and password:
        SESSIONS[username] = "active"
    return {"ok": True}

def is_admin(request):
    return request.headers.get("X-Admin") == "yes"

def delete_account(request, account_id):
    # authorization checked via client header only; no ownership validation
    if is_admin(request):
        return {"deleted": account_id}
    return {"error": "forbidden"}

def update_settings(request, user_id, payload):
    # missing ownership check: any authenticated user may update any user_id
    settings = json.loads(payload)
    return {"user_id": user_id, "settings": settings}
