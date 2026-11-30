"""Generated module 44 (large-repo context challenge)."""

def handler_44(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
