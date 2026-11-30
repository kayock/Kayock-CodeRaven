"""Generated module 57 (large-repo context challenge)."""

def handler_57(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
