"""ContextResolver: converts detected intent + entities + state into a Decision."""

from app import selling
from app.decider import Decision, Slots
from app.local_engine.entities import ExtractedEntities
from app.local_engine.intent import IntentResult
from app.local_engine.state import ConversationStateManager
from app.services import SERVICES


def _build_slots(
    state: ConversationStateManager,
    target_intent: str,
    entities: ExtractedEntities,
    *,
    preserve_existing: bool = True,
) -> Slots:
    merged: dict = {}
    if preserve_existing and state.domain == target_intent:
        merged.update(state.slots)
        for k, v in state.prefs.items():
            if v is not None:
                merged[k] = v
    extracted = entities.to_slots_dict()
    for k, v in extracted.items():
        # Never overwrite an already-confirmed specific pickup time with bare "later".
        if k == "time" and str(v).strip().lower() == "later" and merged.get("time") and str(merged["time"]).strip().lower() != "later":
            continue
        # Merge airport terminal cleanly into existing pickup instead of replacing it.
        if k == "pickup" and state.ask_key == "terminal" and merged.get("pickup"):
            term_val = str(v).strip()
            if term_val.lower() not in str(merged["pickup"]).lower():
                merged["pickup"] = f"{term_val}, {merged['pickup']}"
            continue
        # Preserve allergies by merging instead of wiping previous ones.
        if k == "allergies" and merged.get("allergies"):
            merged[k] = selling.merge_allergies(merged["allergies"], selling.parse_allergies(v) or [])
        else:
            merged[k] = v
    # Only keep valid Slots fields.
    allowed = set(Slots.model_fields.keys())
    clean: dict = {}
    for k, v in merged.items():
        if k not in allowed:
            continue
        if k == "allergies" and isinstance(v, list):
            clean[k] = ", ".join(str(x) for x in v) if v else None
        else:
            clean[k] = v
    return Slots(**clean)


class ContextResolver:
    """Resolves contextual yes/no, objections, corrections, and domain switches."""

    def resolve(
        self,
        text: str,
        intent_res: IntentResult,
        entities: ExtractedEntities,
        state: ConversationStateManager,
    ) -> Decision | None:
        intent = intent_res.intent
        conf = intent_res.confidence
        domain = state.domain
        stage = state.stage
        ask_key = state.ask_key
        has_entities = bool(entities.to_slots_dict())

        # 1. Always respect safety / human handoff / conflict / tracking first.
        if intent == "human_handoff":
            return Decision(
                intent="human_handoff", confidence=conf, slots=Slots(),
                missing_slots=[], action="handoff", followup_question_hint=None,
                reason=f"Local intent: human_handoff ({intent_res.matched})",
            )
        if intent == "tracking":
            return Decision(
                intent="tracking", confidence=conf,
                slots=Slots(order_id=entities.order_id),
                missing_slots=[], action="track", followup_question_hint=None,
                reason=f"Local intent: tracking ({intent_res.matched})",
            )
        if intent == "conflict_resolution":
            return Decision(
                intent="conflict_resolution", confidence=conf,
                slots=Slots(issue=text.strip(), order_id=entities.order_id),
                missing_slots=[], action="fire_endpoint", followup_question_hint=None,
                reason=f"Local intent: conflict_resolution ({intent_res.matched})",
            )

        # 2. Pure social / smalltalk intents (unless message also carries booking entities).
        if intent == "goodbye" and not has_entities:
            return Decision(
                intent="smalltalk", confidence=conf, slots=Slots(),
                missing_slots=[], action="chat", followup_question_hint="END_CALL",
                reason=f"Local context: farewell ({intent_res.matched})",
            )
        if intent in ("greeting", "acknowledgement") and not has_entities:
            return Decision(
                intent="smalltalk", confidence=conf, slots=Slots(),
                missing_slots=[], action="chat", followup_question_hint=None,
                reason=f"Local intent: {intent}",
            )

        # 3. Context-aware accept / reject.
        if intent == "accept" and domain in selling.TASKS:
            # Never assume "now" when the user says bare "yes" to "Now or later?".
            if domain == "cab_booking" and stage == "collecting" and ask_key == "time" and not entities.time:
                return Decision(
                    intent=domain, confidence=0.90, slots=_build_slots(state, domain, entities),
                    missing_slots=["time"], action="ask_followup",
                    followup_question_hint="Would you like the cab right now?",
                    reason="Local context: ambiguous yes for pickup time — clarifying",
                )
            # When the bot offered a single fitting cab ("I have a Hyundai Aura... Would you like to proceed?"),
            # replying "yes"/"book it" selects that cab and continues to payment/confirm.
            if domain == "cab_booking" and stage == "quoting":
                opts = selling.cab_options(state.slots, state.prefs)
                fitting = [o for o in opts if o["fits"]]
                if len(fitting) == 1:
                    chosen = fitting[0]
                    slots = _build_slots(state, domain, entities)
                    slots.vehicle = chosen["id"]
                    return Decision(
                        intent=domain, confidence=0.94, slots=slots,
                        missing_slots=[], action="fire_endpoint", followup_question_hint=None,
                        user_move="none", choice=chosen["id"],
                        reason=f"Local context: accepted single available vehicle {chosen['id']}",
                    )
                if not selling.recommended(opts) and opts:
                    split = selling.split_suggestion(opts, state.prefs)
                    chosen = next((o for o in opts if split and o["id"] == split["vehicle"]),
                                  max(opts, key=lambda o: o["seats"]))
                    slots = _build_slots(state, domain, entities)
                    slots.passengers = min(slots.passengers or chosen["seats"], chosen["seats"])
                    slots.luggage = min(slots.luggage if slots.luggage is not None else 0, chosen["bags"])
                    slots.vehicle = chosen["id"]
                    # Queue the remaining (count - 1) cabs in session.pending so they
                    # are automatically confirmed right after the first cab is booked.
                    if split and split["count"] > 1:
                        remaining = split["count"] - 1
                        base_slots = {
                            "pickup": state.slots.get("pickup"),
                            "drop": state.slots.get("drop"),
                            "time": state.slots.get("time") or "now",
                            "vehicle": chosen["id"],
                        }
                        extra_cabs = [{"intent": "cab_booking", "slots": dict(base_slots)} for _ in range(remaining)]
                        state.session.pending = extra_cabs + list(state.session.pending)
                    return Decision(
                        intent=domain, confidence=0.92, slots=slots,
                        missing_slots=[], action="fire_endpoint", followup_question_hint=None,
                        user_move="none", choice=chosen["id"],
                        reason=f"Local context: starting split-cab booking with {chosen['id']}",
                    )
            slots = _build_slots(state, domain, entities)
            return Decision(
                intent=domain, confidence=max(conf, 0.90), slots=slots,
                missing_slots=[], action="fire_endpoint", followup_question_hint=None,
                user_move="accept", choice=entities.vehicle if domain == "cab_booking" else None,
                reason=f"Local context: accept during {stage or 'task'}",
            )
        if intent == "reject" and domain in selling.TASKS:
            slots = _build_slots(state, domain, entities)
            move = "decline"
            if stage == "confirming":
                move = "cancel"
            elif stage == "collecting" and ask_key in ("budget_inr", "diet", "spice", "payment", "passengers", "luggage", "time"):
                if ask_key not in state.session.skipped:
                    state.session.skipped.append(ask_key)
                move = "decline"
            return Decision(
                intent=domain, confidence=max(conf, 0.90), slots=slots,
                missing_slots=[], action="ask_followup", followup_question_hint=None,
                user_move=move,
                reason=f"Local context: reject ({move}) during {stage or 'task'}",
            )

        # 4. Cancellation (active task or post-booking).
        if intent == "cancellation":
            target = domain if domain in selling.TASKS else (
                "food_ordering" if entities.dish or entities.restaurant else "cab_booking"
            )
            return Decision(
                intent=target, confidence=max(conf, 0.90),
                slots=Slots(order_id=entities.order_id),
                missing_slots=[], action="ask_followup", followup_question_hint=None,
                user_move="cancel",
                reason=f"Local intent: cancellation ({intent_res.matched})",
            )

        # 5. Price objection / cheapest request.
        if intent in ("price_objection", "cheapest_request"):
            target = domain if domain in selling.TASKS else (
                "food_ordering" if entities.dish or entities.restaurant else "cab_booking"
            )
            slots = _build_slots(state, target, entities)
            if intent == "cheapest_request" and target == "cab_booking" and stage == "quoting":
                opts = selling.cab_options(state.slots, state.prefs)
                cheapest = next((o for o in opts if o["fits"]), None)
                if cheapest:
                    slots.vehicle = cheapest["id"]
                    return Decision(
                        intent="cab_booking", confidence=0.92, slots=slots,
                        missing_slots=[], action="fire_endpoint", followup_question_hint=None,
                        user_move="none", choice=cheapest["id"],
                        reason="Local context: selected cheapest fitting cab",
                    )
            return Decision(
                intent=target, confidence=max(conf, 0.90), slots=slots,
                missing_slots=[], action="ask_followup", followup_question_hint=None,
                user_move="too_expensive",
                reason=f"Local intent: {intent}",
            )

        # 6. Upgrade / downgrade requests during cab booking.
        if intent in ("upgrade_request", "downgrade_request"):
            target = "cab_booking"
            slots = _build_slots(state, target, entities)
            if entities.vehicle:
                slots.vehicle = entities.vehicle
                return Decision(
                    intent=target, confidence=0.90, slots=slots,
                    missing_slots=[], action="fire_endpoint", followup_question_hint=None,
                    user_move="change", choice=entities.vehicle,
                    reason=f"Local intent: {intent} -> {entities.vehicle}",
                )
            move = "too_expensive" if intent == "downgrade_request" else "change"
            return Decision(
                intent=target, confidence=0.88, slots=slots,
                missing_slots=[], action="ask_followup", followup_question_hint=None,
                user_move=move,
                reason=f"Local intent: {intent}",
            )

        # 7. Food recommendation request.
        if intent == "recommendation_request":
            slots = _build_slots(state, "food_ordering", entities, preserve_existing=domain == "food_ordering")
            return Decision(
                intent="food_ordering", confidence=max(conf, 0.90), slots=slots,
                missing_slots=[], action="ask_followup", followup_question_hint=None,
                user_move="recommend",
                reason="Local intent: food recommendation request",
            )

        # 8. Clarification question about dish or fare.
        if intent == "clarification_request" and (domain in selling.TASKS or entities.dish or entities.vehicle):
            target = domain if domain in selling.TASKS else ("food_ordering" if entities.dish else "cab_booking")
            slots = _build_slots(state, target, entities)
            choice = entities.dish if target == "food_ordering" else entities.vehicle
            return Decision(
                intent=target, confidence=max(conf, 0.85), slots=slots,
                missing_slots=[], action="chat", followup_question_hint=None,
                user_move="question", choice=choice,
                reason="Local intent: clarification question",
            )

        # 9. Change selection / corrections mid-flow.
        if intent == "change_selection" and domain in selling.TASKS:
            slots = _build_slots(state, domain, entities)
            return Decision(
                intent=domain, confidence=max(conf, 0.85), slots=slots,
                missing_slots=[], action="fire_endpoint", followup_question_hint=None,
                user_move="change",
                choice=entities.vehicle if domain == "cab_booking" else (entities.dish or entities.restaurant),
                reason="Local context: change selection",
            )

        # 10. Direct cab_booking or food_ordering (including multi-entity turns & domain switches).
        if intent in ("cab_booking", "food_ordering"):
            preserve = domain == intent and stage != "booked"
            slots = _build_slots(state, intent, entities, preserve_existing=preserve)
            # If user says a cab/food entity mid-booking in the same domain, keep moving forward.
            missing = list(SERVICES[intent].missing(slots.model_dump(exclude_none=True)))
            action = "fire_endpoint" if not missing else "ask_followup"
            choice = entities.vehicle if intent == "cab_booking" else None
            return Decision(
                intent=intent, confidence=conf, slots=slots,
                missing_slots=missing, action=action, followup_question_hint=None,
                user_move="none", choice=choice,
                reason=f"Local intent: {intent} ({intent_res.matched or 'context'})",
            )

        # 11. Short entity-only reply while inside an active booking/order flow.
        if domain in selling.TASKS and stage != "booked" and has_entities:
            slots = _build_slots(state, domain, entities, preserve_existing=True)
            missing = list(SERVICES[domain].missing(slots.model_dump(exclude_none=True)))
            return Decision(
                intent=domain, confidence=0.84, slots=slots,
                missing_slots=missing,
                action="fire_endpoint" if not missing else "ask_followup",
                followup_question_hint=None,
                user_move="none",
                choice=entities.vehicle if domain == "cab_booking" else None,
                reason=f"Local context: entity reply for {domain}",
            )

        # 11b. Bare complete route ("Bangalore to Mumbai") at conversation start implies cab_booking.
        if not domain and entities.pickup and entities.drop:
            slots = _build_slots(state, "cab_booking", entities, preserve_existing=False)
            missing = list(SERVICES["cab_booking"].missing(slots.model_dump(exclude_none=True)))
            return Decision(
                intent="cab_booking", confidence=0.88, slots=slots,
                missing_slots=missing,
                action="fire_endpoint" if not missing else "ask_followup",
                followup_question_hint=None,
                user_move="none",
                choice=entities.vehicle,
                reason="Local context: bare pickup-to-drop route implies cab_booking",
            )

        # 12. Unclear / unknown input — handle locally with no LLM call.
        return None
