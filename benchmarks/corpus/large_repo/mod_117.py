"""Generated module 117 (large-repo context challenge)."""

def handler_117(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
