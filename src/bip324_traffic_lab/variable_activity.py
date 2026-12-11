"""Independent, seeded arrival clocks; no message-type phases or label feedback."""

import math
import random


class ArrivalClock:
    def __init__(self, seed, mean_seconds):
        self.rng = random.Random(seed)
        self.mean = mean_seconds * self.rng.uniform(0.75, 1.25)
        self.level = self.rng.uniform(-0.7, 0.7)
        self.change_at = None
        self.events = 0

    def next(self, now):
        if self.change_at is None or now >= self.change_at:
            self.level = max(-1.1, min(1.1, 0.65 * self.level + self.rng.gauss(0, 0.55)))
            self.change_at = now + self.rng.expovariate(1 / 60)
        # Exponential arrivals with a drifting positive rate. Never a hard-off state.
        interval = self.rng.expovariate(1 / (self.mean * math.exp(self.level)))
        self.events += 1
        return now + max(0.1, interval)


class VariableActivity:
    def __init__(self, seed, names, probabilities, load_mean):
        self.clocks = {
            name: ArrivalClock(f"{seed}:activity:{name}", 5.5 / probabilities[name])
            for name in names
        }
        self.clocks["block_load"] = ArrivalClock(f"{seed}:activity:block_load", load_mean)
        self.due = {}

    def ready(self, name, now):
        if name not in self.due:
            self.due[name] = self.clocks[name].next(now)
        if now < self.due[name]:
            return False
        # Skip missed arrivals rather than replaying a catch-up burst after slow RPCs.
        self.due[name] = self.clocks[name].next(now)
        return True

    def metadata(self):
        return {
            "profile": "varied-v1",
            "rate_modulation": "independent positive log-rate per sender/load stream",
            "rate_change_mean_seconds": 60,
            "hard_off_states": False,
            "message_type_phases": False,
            "feedback_from_labels": False,
            "clock": "one-second RPC loop; scheduler deadlines are approximate",
            "base_interval_seconds": {k: v.mean for k, v in self.clocks.items()},
            "scheduled_arrivals": {k: v.events for k, v in self.clocks.items()},
        }
