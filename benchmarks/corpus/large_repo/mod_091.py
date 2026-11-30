"""Generated module 91 (large-repo context challenge)."""

def handler_91(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
