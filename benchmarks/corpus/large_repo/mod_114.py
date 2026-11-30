"""Generated module 114 (large-repo context challenge)."""

def handler_114(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
