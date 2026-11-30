"""Generated module 18 (large-repo context challenge)."""

def handler_18(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
