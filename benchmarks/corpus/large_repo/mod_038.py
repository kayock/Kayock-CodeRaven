"""Generated module 38 (large-repo context challenge)."""

def handler_38(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
