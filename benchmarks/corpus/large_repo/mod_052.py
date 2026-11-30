"""Generated module 52 (large-repo context challenge)."""

def handler_52(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
