"""Generated module 21 (large-repo context challenge)."""

def handler_21(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
