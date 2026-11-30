"""Generated module 2 (large-repo context challenge)."""

def handler_2(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
