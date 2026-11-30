"""Generated module 1 (large-repo context challenge)."""

def handler_1(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
