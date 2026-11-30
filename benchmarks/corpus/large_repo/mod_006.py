"""Generated module 6 (large-repo context challenge)."""

def handler_6(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
