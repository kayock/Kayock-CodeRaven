"""Generated module 98 (large-repo context challenge)."""

def handler_98(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
