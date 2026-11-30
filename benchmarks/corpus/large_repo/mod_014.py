"""Generated module 14 (large-repo context challenge)."""

def handler_14(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
