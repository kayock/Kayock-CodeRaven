"""Generated module 26 (large-repo context challenge)."""

def handler_26(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
