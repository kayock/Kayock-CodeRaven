"""Generated module 10 (large-repo context challenge)."""

def handler_10(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
