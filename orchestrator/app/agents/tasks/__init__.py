"""Task agents — thin, application-specific framers that delegate to the agent core.

Each declares the application it serves (declare.py); none reimplements reasoning/retrieval/execution.
The registry, derived from those declarations, resolves every application to its handler.
"""
from .base import TaskAgent, TaskResult
from .declare import UIMode, capability, named_agent
from .general_assist import GeneralAssistAgent
from .knowledge_qa import KnowledgeQAAgent
from .checklist_drafter import ChecklistDrafterAgent, check_compliance
from .document_markup import DocumentMarkupAgent
from .document_reader import DocumentReaderAgent
from .plan_review import PlanReviewAgent
from .registry import (
    AGENTS_BY_NAME,
    APPLICATION_MAP,
    capabilities_report,
    on_hold,
    capability_for,
    load_allowlisted,
    module_errors,
    resolve,
    supported_applications,
    tier_for,
)
from .rendering_refiner import RenderingRefinerAgent
from .researcher_agent import ResearcherAgent

__all__ = [
    "TaskAgent", "TaskResult", "resolve", "supported_applications",
    "APPLICATION_MAP", "AGENTS_BY_NAME", "check_compliance",
    "capability", "named_agent", "UIMode", "capability_for", "on_hold", "tier_for", "capabilities_report",
    "load_allowlisted", "module_errors",
    "ChecklistDrafterAgent", "DocumentReaderAgent", "KnowledgeQAAgent", "ResearcherAgent",
    "RenderingRefinerAgent", "GeneralAssistAgent", "DocumentMarkupAgent", "PlanReviewAgent",
]
