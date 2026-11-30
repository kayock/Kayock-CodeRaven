"""Generated module 102 (large-repo context challenge)."""

def handler_102(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
