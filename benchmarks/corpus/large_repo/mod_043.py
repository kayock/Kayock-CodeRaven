"""Generated module 43 (large-repo context challenge)."""

def handler_43(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
