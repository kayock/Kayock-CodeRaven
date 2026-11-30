"""Generated module 119 (large-repo context challenge)."""

def handler_119(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
