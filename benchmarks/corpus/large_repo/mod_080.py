"""Generated module 80 (large-repo context challenge)."""

def handler_80(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
