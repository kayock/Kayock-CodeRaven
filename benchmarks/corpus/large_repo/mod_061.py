"""Generated module 61 (large-repo context challenge)."""

def handler_61(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
