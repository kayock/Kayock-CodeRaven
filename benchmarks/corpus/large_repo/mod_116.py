"""Generated module 116 (large-repo context challenge)."""

def handler_116(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
