"""Generated module 51 (large-repo context challenge)."""

def handler_51(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
