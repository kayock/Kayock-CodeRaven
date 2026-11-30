"""Generated module 9 (large-repo context challenge)."""

def handler_9(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
