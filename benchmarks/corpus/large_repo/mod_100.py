"""Generated module 100 (large-repo context challenge)."""

def handler_100(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
