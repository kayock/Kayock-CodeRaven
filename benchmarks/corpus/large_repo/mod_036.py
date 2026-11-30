"""Generated module 36 (large-repo context challenge)."""

def handler_36(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
