"""Generated module 84 (large-repo context challenge)."""

def handler_84(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
