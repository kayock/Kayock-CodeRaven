"""Generated module 27 (large-repo context challenge)."""

def handler_27(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
