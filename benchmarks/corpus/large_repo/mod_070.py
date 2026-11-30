"""Generated module 70 (large-repo context challenge)."""

def handler_70(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
