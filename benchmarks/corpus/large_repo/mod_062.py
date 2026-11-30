"""Generated module 62 (large-repo context challenge)."""

def handler_62(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
