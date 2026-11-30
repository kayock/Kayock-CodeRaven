"""Generated module 74 (large-repo context challenge)."""

def handler_74(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
