"""Generated module 106 (large-repo context challenge)."""

def handler_106(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
