"""Generated module 118 (large-repo context challenge)."""

def handler_118(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
