"""Generated module 115 (large-repo context challenge)."""

def handler_115(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
