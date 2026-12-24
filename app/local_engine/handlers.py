"""Domain handlers delegating cleanly to app/dialogue.py, app/selling.py, and app/handoff.py."""

from app.decider import Decision
from app.dialogue import Session, Step, step
from app.local_engine.recommendations import RecommendationEngine


class CabBookingHandler:
    """Executes cab booking transitions using existing pricing & validation rules."""

    def __init__(self, recommender: RecommendationEngine | None = None) -> None:
        self.recommender = recommender or RecommendationEngine()

    def handle(self, session: Session, decision: Decision, ride: dict | None = None) -> Step:
        if decision.followup_question_hint == "Would you like the cab right now?":
            return Step(
                action="ask_followup",
                intent="cab_booking",
                slots=dict(session.slots),
                missing_slots=["time"],
                confidence=decision.confidence,
                reason=decision.reason,
                hint="Would you like the cab right now?",
                stage="collecting",
                question="Would you like the cab right now?",
            )
        return step(session, decision, ride=ride)


class FoodOrderingHandler:
    """Executes food ordering transitions with cart totals & allergy safeguards."""

    def __init__(self, recommender: RecommendationEngine | None = None) -> None:
        self.recommender = recommender or RecommendationEngine()

    def handle(self, session: Session, decision: Decision, order: dict | None = None) -> Step:
        return step(session, decision, order=order)


class HumanHandoffHandler:
    """Triggers existing human handoff flow while preserving full conversation history."""

    def handle(self, session: Session, decision: Decision) -> Step:
        return step(session, decision)


class FallbackHandler:
    """Produces a local clarification or fallback step without calling any external LLM."""

    def handle_clarification(self, session: Session, reason: str) -> Step:
        return Step(
            action="ask_followup",
            intent=session.intent or "smalltalk",
            slots=dict(session.slots),
            missing_slots=list(session.missing_slots),
            confidence=0.55,
            reason=reason,
            stage=session.stage,
            question=session.ask["text"] if session.ask else None,
        )

    def handle_fallback(self, session: Session, reason: str) -> Step:
        return Step(
            action="chat",
            intent=session.intent or "smalltalk",
            slots=dict(session.slots),
            missing_slots=list(session.missing_slots),
            confidence=0.25,
            reason=reason,
            stage=session.stage,
            question=session.ask["text"] if session.ask else None,
        )
