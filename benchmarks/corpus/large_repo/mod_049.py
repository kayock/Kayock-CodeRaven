"""Generated module 49 (large-repo context challenge)."""

def handler_49(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
