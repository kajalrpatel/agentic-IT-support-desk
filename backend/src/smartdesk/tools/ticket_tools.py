import re
from dataclasses import asdict
from difflib import get_close_matches

from smartdesk.application.conversation_models import ChatResponse, Draft, TicketView
from smartdesk.application.ticket_service import TicketService
from smartdesk.domain.support_models import Identity, ServiceError
from smartdesk.workflows.conversation_state import ChatState

_STATUS_WORDS = {
    "a",
    "about",
    "all",
    "an",
    "any",
    "can",
    "check",
    "could",
    "do",
    "for",
    "give",
    "have",
    "i",
    "is",
    "latest",
    "me",
    "my",
    "of",
    "on",
    "please",
    "show",
    "status",
    "tell",
    "the",
    "there",
    "ticket",
    "tickets",
    "update",
    "updates",
    "was",
    "what",
    "whats",
    "with",
    "you",
}
_ISSUE_ALIASES = {"revovery": "recovery", "recover": "recovery", "reset": "recovery"}


def _issue_words(value: str) -> set[str]:
    return {
        _ISSUE_ALIASES.get(word, word)
        for word in re.findall(r"[a-z0-9]+", value.lower())
        if word not in _STATUS_WORDS
    }


def _matching_tickets(query: str, available: list) -> list:
    requested = _issue_words(query)
    if not requested:
        return available
    matches = []
    for ticket in available:
        subject = _issue_words(ticket.summary)
        if all(
            word in subject or get_close_matches(word, subject, n=1, cutoff=0.85)
            for word in requested
        ):
            matches.append(ticket)
    return matches


def build_ticket_nodes(tickets: TicketService):
    def prepare_ticket_draft(state: ChatState):
        details = state["route"]
        if (
            not details.get("summary")
            or not details.get("description")
            or len(details["description"]) < 10
        ):
            return {
                "draft": None,
                "response": ChatResponse(
                    text="Please describe the issue and what you have tried so I can prepare your ticket."
                ).model_dump(),
            }
        value = Draft(
            email=state["email"],
            summary=details["summary"][:200],
            description=details["description"][:5000],
            category=details["category"],
            priority=details["priority"],
        )
        version = state.get("draft_version", 0) + 1
        return {
            "draft": value.model_dump(mode="json"),
            "draft_version": version,
            "approved_version": None,
        }

    def create_confirmed_ticket(state: ChatState):
        try:
            ticket = tickets.create(
                state["conversation_id"],
                Identity(state["user_id"], state["email"]),
                Draft.model_validate(state["draft"]),
                state["draft_version"],
                state.get("approved_version"),
            )
        except ServiceError as exc:
            return {
                "response": ChatResponse(
                    text=str(exc),
                    draft=Draft.model_validate(state["draft"]),
                    draft_version=state["draft_version"],
                    pending_approval=True,
                ).model_dump(),
                "approval_action": "retry",
                "approved_version": None,
            }
        return {
            "response": ChatResponse(
                text=f"Done! Ticket {ticket.id} has been created. You can use the link below or ask me for an update anytime.",
                tickets=[TicketView.model_validate(asdict(ticket))],
            ).model_dump(),
            "draft": None,
            "approval_action": "done",
            "approved_version": None,
        }

    def lookup_ticket_status(state: ChatState):
        identity = Identity(state["user_id"], state["email"])
        ticket_id = state["route"].get("ticket_id")
        if ticket_id:
            found = [tickets.detail(identity, ticket_id.upper())]
        else:
            available = tickets.list(identity)
            found = _matching_tickets(state["text"], available)
            if len(found) == 1:
                found = [tickets.detail(identity, found[0].id)]
            elif available and not found:
                return {
                    "response": ChatResponse(
                        text="I couldn't match that description. Here are your tickets. Please choose one.",
                        tickets=[TicketView.model_validate(asdict(t)) for t in available],
                    ).model_dump()
                }
        text = (
            "No tickets were found for your account."
            if not found
            else "I found multiple matching tickets. Please choose one and I'll check its details."
            if len(found) > 1
            else f"Here's the latest update: {found[0].id} is {found[0].status}."
        )
        return {
            "response": ChatResponse(
                text=text, tickets=[TicketView.model_validate(asdict(t)) for t in found]
            ).model_dump()
        }

    return prepare_ticket_draft, create_confirmed_ticket, lookup_ticket_status
