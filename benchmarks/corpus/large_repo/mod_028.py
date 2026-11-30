"""Generated module 28 (large-repo context challenge)."""

def handler_28(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
