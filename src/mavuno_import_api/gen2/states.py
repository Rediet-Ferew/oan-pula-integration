"""The submission state machine."""
from enum import StrEnum


class State(StrEnum):
    VALIDATED = "validated"
    WAITING_FOR_HEAD = "waiting_for_head"
    MEDIA_READY = "media_ready"
    READY = "ready"
    WRITE_FAILED = "write_failed"
    SENT = "sent"
    HELD_AS_DRAFT = "held_as_draft"
    PENDING_APPROVAL = "pending_approval"
    REGISTERED = "registered"
    SKIPPED = "skipped"
    REJECTED = "rejected"
    REJECTED_BY_REVIEWER = "rejected_by_reviewer"
    SUPERSEDED = "superseded"
    CANCELLED = "cancelled"
    DEAD = "dead"


# The worker acts only on these, so a row set to any other state can never run,
# whatever is still sitting in the broker.
PREPARE_STATES = frozenset({State.VALIDATED, State.MEDIA_READY})
WRITE_STATES = frozenset({State.READY, State.WRITE_FAILED})
# In the registry, waiting for approval: the tracker follows these.
TRACK_STATES = frozenset({State.SENT, State.HELD_AS_DRAFT, State.PENDING_APPROVAL})
RUNNABLE_STATES = PREPARE_STATES | WRITE_STATES | TRACK_STATES
ACTIVE_STATES = frozenset(s.value for s in RUNNABLE_STATES | {State.WAITING_FOR_HEAD})
TERMINAL_STATES = frozenset({State.REGISTERED, State.SKIPPED, State.REJECTED, State.REJECTED_BY_REVIEWER,
                             State.SUPERSEDED, State.CANCELLED, State.DEAD})
REQUEUE_STATES = frozenset({State.DEAD, State.WRITE_FAILED})
