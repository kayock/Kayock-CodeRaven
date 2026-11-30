"""Generated module 101 (large-repo context challenge)."""

def handler_101(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
