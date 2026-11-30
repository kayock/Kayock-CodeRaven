"""Generated module 76 (large-repo context challenge)."""

def handler_76(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
