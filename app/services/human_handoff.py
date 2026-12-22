from app.services.base import MockService, fixture, text_of


class HumanHandoff(MockService):
    """The pipeline passes the conversation summary in the "summary" slot."""

    name = "human_handoff"
    id_prefix = "HUM"

    def __init__(self) -> None:
        super().__init__()
        self.agents = fixture("names.json")["agents"]

    def fire(self, slots: dict) -> dict:
        position = self.rng.randint(1, 4)
        return {
            "handoff_id": self.new_id(),
            "status": "queued",
            "agent": self.rng.choice(self.agents),
            "queue_position": position,
            "wait_minutes": position * 2,
            "summary": text_of(slots.get("summary")) or "No conversation yet.",
        }
