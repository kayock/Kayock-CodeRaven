"""Generated module 24 (large-repo context challenge)."""

def handler_24(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
