"""Generated module 71 (large-repo context challenge)."""

def handler_71(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
