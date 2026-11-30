"""Generated module 113 (large-repo context challenge)."""

def handler_113(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
