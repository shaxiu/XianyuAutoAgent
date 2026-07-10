# Prompt Knowledge and Context Hotfix Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Migrate seller-provided business knowledge from the legacy prompts into deterministic V2 FAQ knowledge, eliminate generic fallbacks for viewing/order/refund conversations, and make ordinary seller replies take over a chat until the seller sends `1`.

**Architecture:** A focused `CommonFAQ` component loads structured entries from Markdown front matter and returns complete `ReplyDecision` values before the model is called. The existing policy layer handles broad after-sale and acknowledgement signals, while JSON schema repair covers malformed model output. The live message loop runs V2 chat handlers concurrently, moves model generation off the event loop, records buyer context before generation, and discards replies whenever a seller takes over.

**Tech Stack:** Python 3.9, dataclasses, PyYAML, asyncio, SQLite, unittest, existing Flask/OpenAI-compatible runtime.

---

## File structure

- Create `customer_service/common_faq.py`: parse and match structured common FAQ entries.
- Create `data/knowledge/common_faq.md`: seller-confirmed global facts and fixed responses extracted from legacy prompts.
- Create `tests/test_common_faq.py`: parser, validation, direct and contextual matching tests.
- Modify `customer_service/factory.py`: assemble the FAQ matcher and inject it into the orchestrator.
- Modify `customer_service/orchestrator.py`: commit deterministic FAQ decisions before evidence/model planning.
- Modify `customer_service/policy.py`: broaden after-sale and contextual acknowledgement signals.
- Modify `customer_service/llm_json.py`: repair parseable JSON that is missing required fields.
- Modify `customer_service/planner.py`: require the full `ReplyDecision` schema.
- Modify `main.py`: seller auto-takeover, `1` restore, outgoing echo guard, concurrent V2 message processing, and reply cancellation checks.
- Modify `scripts/replay_conversations.py`: exercise the same common FAQ path in offline golden replay.
- Modify `.env.example`, `README.md`, and `docs/agent_v2_operations.md`: document the new control behavior and knowledge source.
- Extend existing tests and golden fixtures with the two real regressions.

### Task 1: Structured common FAQ knowledge

**Files:**
- Create: `customer_service/common_faq.py`
- Create: `data/knowledge/common_faq.md`
- Create: `tests/test_common_faq.py`

- [ ] **Step 1: Write failing parser and matcher tests**

Cover Markdown front matter validation, direct `怎么看课`, contextual `用什么课`, device support, combined shipping/refund, and acknowledgement-after-checking. Assert each match returns the expected signal, stage, action, answer, and `faq:<id>` knowledge ID.

- [ ] **Step 2: Run the focused tests and verify RED**

Run:

```bash
python3 -m unittest tests.test_common_faq -v
```

Expected: import failure because `customer_service.common_faq` does not exist.

- [ ] **Step 3: Implement the minimal FAQ parser and matcher**

Implement immutable entry/match dataclasses, normalized text matching, `contains_any`, `exact_any`, `all_groups`, and optional `context_any`. Validate enum values through `ReplyDecision.from_dict` rather than duplicating enum rules.

- [ ] **Step 4: Populate seller-confirmed FAQ knowledge**

Extract factual and reusable responses from the original prompts. Include deep-player viewing, device limitations, login, trial, materials confirmation, shipping timing/status, combined shipping/refund, refund-only, after-sale login, bargaining, and contextual acknowledgement. Exclude contradictory global claims such as universal permanence or no Baidu Netdisk.

- [ ] **Step 5: Run focused tests and verify GREEN**

```bash
python3 -m unittest tests.test_common_faq -v
```

Expected: all FAQ tests pass.

### Task 2: Deterministic FAQ path and contextual policy

**Files:**
- Modify: `customer_service/factory.py`
- Modify: `customer_service/orchestrator.py`
- Modify: `customer_service/policy.py`
- Modify: `tests/test_customer_service_orchestrator.py`
- Modify: `tests/test_customer_service_policy.py`
- Modify: `tests/test_agent_v2_configuration.py`

- [ ] **Step 1: Write failing orchestrator and policy tests**

Assert that FAQ matches skip the evidence provider and planner, record zero model attempts, and retain the FAQ knowledge ID. Assert explicit refund/cancel/order language is after-sale even without a paid-order flag, and that a polite acknowledgement after a checking response closes rather than clarifies.

- [ ] **Step 2: Verify RED**

```bash
python3 -m unittest \
  tests.test_customer_service_policy \
  tests.test_customer_service_orchestrator \
  tests.test_agent_v2_configuration -v
```

Expected: failures for the missing FAQ dependency and missing after-sale/acknowledgement signals.

- [ ] **Step 3: Inject and execute FAQ decisions**

Add an optional `faq_matcher` dependency to `CustomerServiceOrchestrator`. Match before evidence/model planning, commit with zero model attempts, and preserve the generated FAQ knowledge ID in audit records. Build the matcher from `${COURSE_KNOWLEDGE_DIR}/common_faq.md` in the factory.

- [ ] **Step 4: Extend local signal detection**

Recognize explicit refund, return, cancellation, order, already-bought, and extra-material language as after-sale without relying solely on order state. Recognize longer polite acknowledgements without swallowing genuine questions or purchase intent.

- [ ] **Step 5: Verify GREEN**

Run the same focused command and expect all tests to pass.

### Task 3: Required-field JSON repair

**Files:**
- Modify: `customer_service/llm_json.py`
- Modify: `customer_service/planner.py`
- Modify: `tests/test_customer_service_llm_json.py`
- Modify: `tests/test_customer_service_planner.py`

- [ ] **Step 1: Write a failing missing-field repair test**

Return `{"answer":"..."}` from the first model call and a complete decision object from the repair call. Assert a single repair occurs and the complete object is returned. Add a planner assertion that all reply-decision fields are passed as required keys.

- [ ] **Step 2: Verify RED**

```bash
python3 -m unittest \
  tests.test_customer_service_llm_json \
  tests.test_customer_service_planner -v
```

- [ ] **Step 3: Implement schema-aware repair**

Add an optional `required_keys` argument to `complete_json`. Treat missing keys as a validation failure that enters the existing one-shot repair flow; include the missing field names in the repair instruction. Keep existing callers compatible when no schema is supplied.

- [ ] **Step 4: Make `ReplyPlanner` require all decision fields**

Require `signal`, `stage`, `action`, `answer`, `follow_up`, `state_updates`, `knowledge_ids`, `memory_ids`, and `confidence`.

- [ ] **Step 5: Verify GREEN**

Run the focused tests and expect all to pass.

### Task 4: Seller takeover, restore command, and reply cancellation

**Files:**
- Modify: `main.py`
- Modify: `.env.example`
- Modify: `tests/test_manual_learning_queue.py`
- Modify: `tests/test_main_message_dedup.py`
- Modify: `tests/test_manual_mode_persistence.py`

- [ ] **Step 1: Write failing seller-control tests**

Assert an ordinary seller reply enters persistent manual mode before being learned. Assert seller text exactly equal to `1` exits manual mode and is not learned. Assert a programmatic bot-message echo is ignored rather than treated as takeover.

- [ ] **Step 2: Write a failing in-flight cancellation test**

Use a fake bot that switches the chat into manual mode during generation. Assert the generated reply is neither sent nor written as an assistant context message, while the customer message remains stored.

- [ ] **Step 3: Verify RED**

```bash
python3 -m unittest \
  tests.test_manual_learning_queue \
  tests.test_main_message_dedup \
  tests.test_manual_mode_persistence -v
```

- [ ] **Step 4: Implement restore-only control and auto-takeover**

Read `RESTORE_AUTO_KEYWORDS` with default `1`. In the seller path, consume bot echoes first, restore on `1`, otherwise enter manual mode and capture the seller reply. Keep `1` out of context and learning data.

- [ ] **Step 5: Implement outgoing echo tracking**

Record programmatically sent text by chat/content with a short TTL inside `send_msg`; consume matching own-message events once. This prevents automatic replies from triggering seller takeover.

- [ ] **Step 6: Make V2 generation non-blocking and cancellable**

Run `bot.generate_reply` through `asyncio.to_thread`, persist the customer message before generation, check manual mode after generation and immediately before send, and only persist the assistant reply after successful send.

- [ ] **Step 7: Dispatch V2 message handlers as tracked tasks**

Allow the receive loop to process a seller event while a model request is in flight. Track tasks for cleanup on disconnect; retain sequential behavior for the legacy path. Serialize buyer work per chat with an `asyncio.Lock`, while seller control and takeover messages bypass that buyer lock so they can cancel an in-flight reply.

- [ ] **Step 8: Verify GREEN**

Run the focused tests and expect all to pass.

### Task 5: Real regression fixtures and documentation

**Files:**
- Modify: `tests/fixtures/golden_conversations.json`
- Modify: `tests/test_conversation_replay.py`
- Modify: `scripts/replay_conversations.py`
- Modify: `README.md`
- Modify: `docs/agent_v2_operations.md`

- [ ] **Step 1: Add the real viewing and refund conversations**

Add sanitized cases for `怎么看课`, contextual `用什么课`, combined shipping/refund, and acknowledgement after checking. Required text must prove the correct business response; forbidden text must include `具体想了解课程哪方面`.

- [ ] **Step 2: Update fixture-count expectations and verify RED**

```bash
python3 -m unittest tests.test_conversation_replay -v
```

- [ ] **Step 3: Update runbooks**

Document the FAQ source, precedence, seller auto-takeover, `1` restore behavior, and the fact that the main bot remains stopped until verification finishes.

Update the offline replay builder to load `data/knowledge/common_faq.md` and pass the matcher to `CustomerServiceOrchestrator`, so the new golden cases exercise production FAQ matching rather than a hard-coded test planner branch.

- [ ] **Step 4: Verify focused replay GREEN**

```bash
python3 -m unittest tests.test_conversation_replay -v
python3 scripts/replay_conversations.py \
  --fixture tests/fixtures/golden_conversations.json
```

### Task 6: Full verification, publish, and restart

**Files:**
- Verify all modified runtime and documentation files.

- [ ] **Step 1: Run the complete test suite and compile check**

```bash
python3 -m unittest discover -s tests
python3 -m compileall -q .
```

- [ ] **Step 2: Run live-database read-only replay and Docker checks**

```bash
python3 scripts/replay_conversations.py \
  --db /Users/camus/Desktop/XianyuAutoAgent/data/chat_history.db \
  --limit 50
docker compose config --quiet
docker compose build --quiet
```

- [ ] **Step 3: Verify repository boundaries**

Confirm `.env`, databases, message captures, and seller knowledge containing private operational data are not staged. Run `git diff --check` and inspect the complete staged diff.

- [ ] **Step 4: Commit and push only intended files**

```bash
git commit -m "fix: restore seller knowledge and contextual replies"
git push origin feature/agent-v2
```

- [ ] **Step 5: Restart and smoke-test the local bot**

Start `python3 main.py` from the V2 worktree only after all checks pass. Confirm V2 enabled, FAQ loaded, WebSocket connected, and no immediate exception. Leave the memory admin process running.
