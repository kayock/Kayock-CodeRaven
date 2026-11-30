"""Generated module 16 (large-repo context challenge)."""

def handler_16(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
