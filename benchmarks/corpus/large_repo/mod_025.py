"""Generated module 25 (large-repo context challenge)."""

def handler_25(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
