"""Generated module 64 (large-repo context challenge)."""

def handler_64(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
