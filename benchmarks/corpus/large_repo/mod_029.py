"""Generated module 29 (large-repo context challenge)."""

def handler_29(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
