"""Generated module 56 (large-repo context challenge)."""

def handler_56(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
