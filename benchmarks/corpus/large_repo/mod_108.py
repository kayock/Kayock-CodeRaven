"""Generated module 108 (large-repo context challenge)."""

def handler_108(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
