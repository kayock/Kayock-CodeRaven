"""Generated module 20 (large-repo context challenge)."""

def handler_20(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
