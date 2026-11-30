"""Generated module 34 (large-repo context challenge)."""

def handler_34(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
