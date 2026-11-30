"""Generated module 40 (large-repo context challenge)."""

def handler_40(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
