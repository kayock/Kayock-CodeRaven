"""Generated module 45 (large-repo context challenge)."""

def handler_45(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
