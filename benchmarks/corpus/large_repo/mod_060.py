"""Generated module 60 (large-repo context challenge)."""

def handler_60(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
