"""Generated module 32 (large-repo context challenge)."""

def handler_32(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
