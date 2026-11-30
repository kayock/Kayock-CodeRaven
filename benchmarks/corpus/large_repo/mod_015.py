"""Generated module 15 (large-repo context challenge)."""

def handler_15(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
