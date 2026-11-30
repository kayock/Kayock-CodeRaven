"""Generated module 78 (large-repo context challenge)."""

def handler_78(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
