"""Generated module 11 (large-repo context challenge)."""

def handler_11(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
