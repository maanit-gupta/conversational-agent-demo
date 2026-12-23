"""ConversationStateManager: clean facade over the existing dialogue.Session state machine."""

from app.dialogue import Session


class ConversationStateManager:
    """Inspects and exposes structured state without duplicating Session storage."""

    def __init__(self, session: Session) -> None:
        self.session = session

    @property
    def domain(self) -> str | None:
        return self.session.intent

    @property
    def stage(self) -> str | None:
        return self.session.stage

    @property
    def ask_key(self) -> str | None:
        return self.session.ask["key"] if self.session.ask else None

    @property
    def slots(self) -> dict:
        return self.session.slots

    @property
    def prefs(self) -> dict:
        return self.session.prefs

    @property
    def offered(self) -> bool:
        return self.session.offered

    @property
    def pending_offer(self) -> dict | None:
        return self.session.offer

    @property
    def pending_quote(self) -> dict | None:
        return self.session.quote

    @property
    def cart(self) -> dict | None:
        return self.session.cart

    def snapshot(self) -> dict:
        return {
            "domain": self.domain,
            "stage": self.stage,
            "ask_key": self.ask_key,
            "slots": dict(self.slots),
            "prefs": dict(self.prefs),
            "offered": self.offered,
            "has_offer": self.pending_offer is not None,
            "has_quote": self.pending_quote is not None,
            "has_cart": self.cart is not None,
        }
