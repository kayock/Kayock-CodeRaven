"""Generated module 42 (large-repo context challenge)."""

def handler_42(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
