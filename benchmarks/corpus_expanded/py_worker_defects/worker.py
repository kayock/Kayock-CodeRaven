"""Background job worker."""
import threading

_jobs = {}
_state = {"current": "idle"}
_terminal = False

def claim_job(job_id):
    if job_id not in _jobs:            # check
        _jobs[job_id] = "claimed"

def process(jobs):
    counter = {"n": 0}

    def bump():
        for _ in range(500):
            counter["n"] += 1

    threads = [threading.Thread(target=bump) for _ in range(4)]
    for t in threads:
        t.start()
    return counter["n"]

class OrderFlow:
    """States: created -> paid -> shipped. Cancelled only from created."""

    def __init__(self):
        self.state = "created"

    def advance(self, target):
        self.state = target
        return True

def track_history(events):
    history = []
    for ev in events:
        history.append(ev.upper())
    return history
