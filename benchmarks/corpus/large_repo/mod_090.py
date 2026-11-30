"""Generated module 90 (large-repo context challenge)."""

def handler_90(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
