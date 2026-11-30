"""Generated module 30 (large-repo context challenge)."""

def handler_30(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
