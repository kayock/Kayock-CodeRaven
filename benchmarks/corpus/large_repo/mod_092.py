"""Generated module 92 (large-repo context challenge)."""

def handler_92(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
