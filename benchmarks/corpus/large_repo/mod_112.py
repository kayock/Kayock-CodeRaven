"""Generated module 112 (large-repo context challenge)."""

def handler_112(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
