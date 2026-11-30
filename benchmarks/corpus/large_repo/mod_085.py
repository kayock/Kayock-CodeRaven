"""Generated module 85 (large-repo context challenge)."""

def handler_85(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
