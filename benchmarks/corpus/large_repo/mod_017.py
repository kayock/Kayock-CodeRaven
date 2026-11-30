"""Generated module 17 (large-repo context challenge)."""

def handler_17(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
