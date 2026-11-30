"""Generated module 22 (large-repo context challenge)."""

def handler_22(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
