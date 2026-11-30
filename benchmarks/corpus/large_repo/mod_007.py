"""Generated module 7 (large-repo context challenge)."""

def handler_7(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
