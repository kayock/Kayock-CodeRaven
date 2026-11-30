"""Generated module 107 (large-repo context challenge)."""

def handler_107(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
