"""Generated module 68 (large-repo context challenge)."""

def handler_68(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
