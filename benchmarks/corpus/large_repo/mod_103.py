"""Generated module 103 (large-repo context challenge)."""

def handler_103(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
