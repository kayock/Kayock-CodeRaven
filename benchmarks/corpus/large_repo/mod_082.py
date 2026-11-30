"""Generated module 82 (large-repo context challenge)."""

def handler_82(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
