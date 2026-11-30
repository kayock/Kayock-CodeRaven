"""Generated module 48 (large-repo context challenge)."""

def handler_48(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
