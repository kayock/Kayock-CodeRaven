"""Generated module 23 (large-repo context challenge)."""

def handler_23(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
