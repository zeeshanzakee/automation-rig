"""Owner-only dialogue scopes. Suggestions never grant execution authority."""
from contextlib import contextmanager
from contextvars import ContextVar
import re

ROLES={
    "Adam":("intake","clarify the owner's intent and coordinate next steps"),
    "Mary":("requirements","identify measurable acceptance criteria, gaps and ambiguities"),
    "Aharon":("architecture","assess architecture, data boundaries and alternatives"),
    "David":("delivery","plan dependencies, owners and independent work streams"),
    "Idris":("development","propose scoped implementation and corrective changes"),
    "Noah":("testing","design positive and negative tests with concrete expected outcomes"),
    "Solomon":("quality","challenge claims against evidence and identify gaps. Issue no approvals"),
    "Moshe":("release","assess integration, local deployment, migration and rollback readiness"),
    "Khwarizmi":("knowledge","reconcile references and highlight stale or missing knowledge"),
    "Sarratum":("design","design readable, accessible Living Canvas interactions with restrained bronze and depth"),
}
THREAD=ContextVar("conversation_thread",default="main")
REPORT=ContextVar("control_progress",default=None)
LEASE=ContextVar("advisory_turn",default=None)


def emit(agent,label):
    sink=REPORT.get()
    if sink:
        sink({"agent":agent,"label":label})


def address(message):
    match=re.match(r"^@([\w-]+)(?=\s|[:,]|$)",message)
    if not match:
        return "Adam"
    for name in ROLES:
        if name.casefold()==match[1].casefold():
            return name
    raise ValueError("unknown_specialist")


@contextmanager
def dialogue(name):
    if not isinstance(name,str) or not re.fullmatch("[a-z][a-z0-9-]{0,39}",name):
        raise ValueError("invalid_thread_name")
    token=THREAD.set(name)
    try:
        yield
    finally:
        THREAD.reset(token)


@contextmanager
def lease(role,payload):
    token=LEASE.set((role,payload))
    try:
        yield
    finally:
        LEASE.reset(token)


def authorised_consult(role,workflow,payload):
    return (isinstance(payload,dict) and LEASE.get()==(role,payload)
            and workflow==payload.get("workflow_id")=="adam.intake"
            and payload.get("operation")=="interpret" and payload.get("edit_scope")==[]
            and any(name!="Adam" and name.lower()==payload.get("agent_id") and pair[0]==role
                    for name,pair in ROLES.items()))
