"""ConversationEngine: the complete zero-cost local-first processing pipeline.

Pipeline:
  User Input
  -> TextNormalizer
  -> IntentDetector (with confidence scoring)
  -> EntityExtractor
  -> ContextResolver
  -> ConversationStateManager
  -> Business Logic Handler (Cab / Food / Handoff / Fallback)
  -> ResponseGenerator
"""

import time
from dataclasses import dataclass

from app.decider import Decision
from app.dialogue import Session, Step, step
from app.local_engine.config import DEFAULT_CONFIG, ConversationConfig
from app.local_engine.context import ContextResolver
from app.local_engine.entities import EntityExtractor, ExtractedEntities
from app.local_engine.handlers import (
    CabBookingHandler,
    FallbackHandler,
    FoodOrderingHandler,
    HumanHandoffHandler,
)
from app.local_engine.intent import IntentDetector, IntentResult
from app.local_engine.normalizer import TextNormalizer
from app.local_engine.recommendations import RecommendationEngine
from app.local_engine.responses import ResponseGenerator
from app.local_engine.state import ConversationStateManager


@dataclass
class EngineResult:
    step: Step
    decision: Decision | None
    intent_result: IntentResult
    entities: ExtractedEntities
    reply_key: str | None
    source: str  # "local_engine"
    latency_ms: float
    confidence_band: str  # "high" | "medium" | "low"


class ConversationEngine:
    """Zero-cost local conversational intelligence engine (no external LLM calls)."""

    def __init__(self, config: ConversationConfig = DEFAULT_CONFIG) -> None:
        self.config = config
        self.normalizer = TextNormalizer()
        self.intent_detector = IntentDetector(self.normalizer, config)
        self.entity_extractor = EntityExtractor(self.normalizer)
        self.context_resolver = ContextResolver()
        self.recommender = RecommendationEngine()
        self.cab_handler = CabBookingHandler(self.recommender)
        self.food_handler = FoodOrderingHandler(self.recommender)
        self.handoff_handler = HumanHandoffHandler()
        self.fallback_handler = FallbackHandler()
        self.responses = ResponseGenerator()

    def process(
        self,
        session: Session,
        text: str,
        *,
        ride: dict | None = None,
        order: dict | None = None,
    ) -> EngineResult:
        t0 = time.perf_counter()
        raw = (text or "")[: self.config.max_input_chars]
        state = ConversationStateManager(session)

        # 1. Intent Detection & Entity Extraction (both use TextNormalizer internally)
        intent_res = self.intent_detector.detect(
            raw,
            current_intent=state.domain,
            stage=state.stage,
            ask_key=state.ask_key,
        )
        entities = self.entity_extractor.extract(raw, ask_key=state.ask_key)

        # 2. Context Resolution
        decision = self.context_resolver.resolve(raw, intent_res, entities, state)

        # 3. Confidence band & handler dispatch (never falls back to an external LLM)
        reply_key: str | None = None
        if decision is None or (intent_res.confidence < self.config.medium_confidence and decision.confidence < self.config.medium_confidence):
            if intent_res.confidence < self.config.medium_confidence:
                band = "low"
                result = self.fallback_handler.handle_fallback(
                    session, f"Local fallback: low confidence ({intent_res.confidence:.2f})"
                )
                reply_key = "fallback"
            else:
                band = "medium"
                result = self.fallback_handler.handle_clarification(
                    session, f"Local clarification: medium confidence ({intent_res.confidence:.2f})"
                )
                reply_key = "clarification"
        else:
            band = "high" if decision.confidence >= self.config.high_confidence else "medium"
            if intent_res.intent in ("greeting", "acknowledgement", "goodbye") and not entities.to_slots_dict():
                reply_key = intent_res.intent

            if decision.followup_question_hint == "END_CALL":
                # Politely close the conversation without cancelling any confirmed booking.
                session.clear_task()
                session.pending = []
                result = Step(
                    action="chat",
                    intent="smalltalk",
                    slots={},
                    missing_slots=[],
                    confidence=decision.confidence,
                    reason=decision.reason,
                    hint="END_CALL",
                    stage="ending",
                    question=None,
                )
                reply_key = "goodbye"
            elif decision.intent == "human_handoff" or decision.action == "handoff":
                result = self.handoff_handler.handle(session, decision)
            elif decision.intent == "cab_booking":
                result = self.cab_handler.handle(session, decision, ride=ride)
            elif decision.intent == "food_ordering":
                result = self.food_handler.handle(session, decision, order=order)
            else:
                result = step(session, decision, ride=ride, order=order)

        latency_ms = round((time.perf_counter() - t0) * 1000, 3)
        return EngineResult(
            step=result,
            decision=decision,
            intent_result=intent_res,
            entities=entities,
            reply_key=reply_key,
            source="local_engine",
            latency_ms=latency_ms,
            confidence_band=band,
        )


def create_engine(config: ConversationConfig = DEFAULT_CONFIG) -> ConversationEngine:
    return ConversationEngine(config=config)
