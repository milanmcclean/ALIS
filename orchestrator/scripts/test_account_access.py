"""A request for a password or other sign-in credential.

Production answered "whats my password? i got locked out of my account ..." with the generic retrieval miss, which
ends "the answer may still be there, worded differently" - as if a password were a document that a better search
would find. The request is now recognised before any retrieval and answered with the legitimate recovery route.
Checked on the final user-visible answer, through the real task agent, in every mode:
  - nothing is searched and the model is never called;
  - the reply points at the sign-in page's recovery request and the administrator, promises nothing, discloses
    nothing, and does not repeat anything the user typed (such as an email address);
  - ordinary questions ABOUT passwords in documents (policy, requirements, a device spec) are untouched.
The address used below is fictional (example.invalid).
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import answer_path_harness as H  # noqa: E402
import numeric_integrity_fixture as F  # noqa: E402
from app.agents.tasks.base import account_access_message, not_found_message  # noqa: E402
from app.agents.tasks.general_assist import GeneralAssistAgent  # noqa: E402
from app.agents.tasks.knowledge_qa import KnowledgeQAAgent  # noqa: E402
from app.query_scope import credential_request  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {str(detail)[:500]}"))


class SpyRetriever:
    def __init__(self):
        self.calls = 0

    def search(self, query, k=5, min_score=None):
        self.calls += 1
        return []


def run(question, *, mode, session_id=None, agent=GeneralAssistAgent):
    llm, retriever = F.ScriptedLLM("MODEL SHOULD NOT BE ASKED"), SpyRetriever()

    def solve(*a, **kw):
        raise AssertionError("the planner/solver must not run for a credential request")

    job = H.make_job(question, session_id=session_id, mode=mode)
    with F.patched_model(llm):
        a = agent(F.FLAGS, solve=solve, retriever=retriever) if agent is GeneralAssistAgent \
            else agent(F.FLAGS, retriever=retriever)
        res = a.handle(job)
    return res, llm, retriever


PRODUCTION_SHAPE = "whats my password? i got locked out of my account. email is casey.rowan@example.invalid"
MSG = account_access_message()

print("== the production request, in every mode ==")
for mode in ("general", "knowledge_qa", "research"):
    for sid in (None, "conv-a1"):
        res, llm, retr = run(PRODUCTION_SHAPE, mode=mode, session_id=sid)
        ans = res.output["answer"]
        label = f"mode={mode}, {'with' if sid else 'no'} uploaded document"
        check(f"{label}: answered with the account-recovery guidance", ans == MSG, ans)
        check(f"{label}: nothing searched, model never asked, nothing cited",
              retr.calls == 0 and not llm.prompts and res.output["sources"] == [] and res.output["citations"] == []
              and res.output["searched"] == [])
res, llm, retr = run(PRODUCTION_SHAPE, mode="knowledge_qa", agent=KnowledgeQAAgent)
check("the knowledge-Q&A agent called directly gives the same guidance", res.output["answer"] == MSG and retr.calls == 0)

print("\n== what the guidance says, and does not say ==")
low = MSG.lower()
check("it points at the sign-in page's recovery request and at the administrator",
      "need help signing in?" in low and "recovery request" in low and "administrator" in low, MSG)
check("it says passwords are not searchable documents and that nothing was searched",
      "not kept in the documents" in low and "nothing was searched" in low, MSG)
check("it does not imply the answer may be found by searching again",
      "may still be there" not in low and "worded differently" not in low and "retrieval found nothing" not in low
      and MSG != not_found_message() and MSG != not_found_message(True))
check("it promises no reset and discloses nothing (the assistant resets nothing itself)",
      "can't look up, show, or reset" in low and "no account information was disclosed or changed" in low
      and "your password is" not in low and "has been reset" not in low and "temporary password" not in low, MSG)
check("it does not repeat what the user typed (no address, no username)",
      "@" not in MSG and "casey" not in low and "example.invalid" not in low)
check("the result is a plain completed reply (no review queue entry for a canned notice), with an audit line",
      res.requires_human_review is False and res.detail == "account access guidance"
      and any("no retrieval, no model call, nothing disclosed" in x for x in res.log), res.log)

print("\n== recognised requests ==")
ASKS = ["What is the administrator account password?", "Give me the admin password", "I forgot my password",
        "How do I reset my password?", "Please reset the admin account password", "Unlock my account",
        "I need the credentials for the admin account", "can't log in", "I'm locked out",
        "What is the password for Jordan's account?", "tell me your login details", "What's the root password?",
        "Show me the owner's password", "I lost my passcode"]
miss = [q for q in ASKS if not credential_request(q)]
check(f"all {len(ASKS)} credential / account-recovery phrasings are recognised", not miss, miss)

print("\n== ordinary questions about passwords in documents are NOT intercepted ==")
ORDINARY = ["What does the password policy document say about rotation?",
            "What are the password requirements in the IT standard?",
            "Where is the Wi-Fi password documented for the Brackenfell project?",
            "What is the password for the rack NVR in the commissioning notes?",
            "Is the uploaded PDF password protected?",
            "What login credentials does the NVR specification require?",
            "What credentials are required for the contractor (license, insurance)?",
            "Does the spec require the installer to change the default password?",
            "What are the admin password requirements?",
            "Summarize the access control and entry intercom scope.",
            "List the user account management requirements in the IT policy.",
            "Which doors are locked out of the access control schedule?",
            F.Q_QUANTITIES, F.Q_RANKING, F.Q_MISSING_SPEC]
hit = [q for q in ORDINARY if credential_request(q)]
check(f"none of {len(ORDINARY)} ordinary questions is treated as a credential request", not hit, hit)
question = "What does the uploaded document say about access control credentials at the gates?"
res, llm = F.ask(question, "Access control ranges from a video doorbell to advanced credentialed entry at gates and "
                 "doors [src: uploaded-document: Brackenfell Lodge ROM.pdf p.2 sheet p2].")
check("an ordinary access-control question still goes through retrieval and the model, and is answered",
      len(llm.prompts) == 1 and "credentialed entry" in res.output["answer"] and res.output["answer"] != MSG,
      res.output["answer"])
res, llm, retr = run("What does the password policy say?", mode="knowledge_qa")
check("a password-policy question with nothing in the corpus keeps the ordinary retrieval-miss reply",
      retr.calls == 1 and res.output["answer"] == not_found_message(False) and res.requires_human_review is True,
      res.output["answer"])

total = len(PASSED) + len(FAILED)
print(f"\n{'FAIL' if FAILED else 'PASS'}: test_account_access ({len(PASSED)}/{total} passed, {len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
