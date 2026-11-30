"""Generated module 63 (large-repo context challenge)."""

def handler_63(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
