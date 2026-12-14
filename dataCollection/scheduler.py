import asyncio
import math
import random

class Scheduler:
    def __init__(self, config: dict, session):
        self.session = session
        self.changed = asyncio.Event()
        self.updateSettings(config)

    def updateSettings(self, config: dict):
        self.minimumMs = config["minimumIntervalSec"] * 1000
        self.groupSize = config["participantsPerPrompt"]
        self.averageMs = config["averagePromptIntervalMin"] * 60000
        self.timeoutMs = config["responseTimeoutSec"] * 1000
        self.changed.set()

    def minimumParticipants(self) -> int:
        return max(self.groupSize, math.ceil(self.groupSize * self.minimumMs / self.averageMs))

    def select(self, eligible: list) -> list:
        pool = eligible.copy()
        smallestCount = min(participant.promptCount for participant in pool)
        selected = []
        for _ in range(self.groupSize):
            weights = [1 / (1 + participant.promptCount - smallestCount) ** 2 for participant in pool]
            participant = random.choices(pool, weights=weights)[0]
            selected.append(participant)
            pool.remove(participant)
        return selected

    async def run(self):
        dueMs = None
        averageMs = self.averageMs
        while self.session.state not in ("stopping", "finished", "cancelled"):
            self.changed.clear()
            if averageMs != self.averageMs:
                averageMs = self.averageMs
                dueMs = None
            nowMs = self.session.now()
            nextMs = self.session.expirePrompts(nowMs)
            if self.session.state == "recording":
                dueMs = dueMs if dueMs is not None else nowMs + random.expovariate(1 / averageMs)
                if nowMs >= dueMs:
                    eligible, eligibilityMs = self.session.eligibleParticipants(nowMs)
                    if len(eligible) >= self.groupSize:
                        self.session.issuePrompts(self.select(eligible), nowMs)
                        dueMs = None
                        nextMs = nowMs
                    elif eligibilityMs is not None:
                        nextMs = min(nextMs, eligibilityMs) if nextMs is not None else eligibilityMs
                else:
                    nextMs = min(nextMs, dueMs) if nextMs is not None else dueMs
            else:
                dueMs = None
            if nextMs is None:
                await self.changed.wait()
            else:
                try:
                    await asyncio.wait_for(self.changed.wait(), max(0, nextMs - self.session.now()) / 1000)
                except TimeoutError:
                    pass
