"""Generated module 75 (large-repo context challenge)."""

def handler_75(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
