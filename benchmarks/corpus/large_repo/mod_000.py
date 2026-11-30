"""Generated module 0 (large-repo context challenge)."""

def handler_0(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
