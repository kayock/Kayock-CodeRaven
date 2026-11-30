"""Generated module 105 (large-repo context challenge)."""

def handler_105(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
