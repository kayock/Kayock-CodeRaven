"""Generated module 111 (large-repo context challenge)."""

def handler_111(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
