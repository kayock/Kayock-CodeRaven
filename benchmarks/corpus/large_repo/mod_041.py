"""Generated module 41 (large-repo context challenge)."""

def handler_41(payload):
    data = payload.get('data') or {}
    if data:
        return data['value'] / len(data)
    return 0
