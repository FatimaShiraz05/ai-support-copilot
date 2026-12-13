# Phase 1: Discovery and scope

MVP 3 follows the guide *AI Customer Support & Dynamics 365 Copilot Workspace* and keeps the first release narrow on purpose.
**Everything below is about a fictional company.** No real customers, orders or people.

## 1. One team, one queue, two categories

| Item | Choice |
|---|---|
| Company | Kedai Serba Ada, a fictional online store in Malaysia |
| Team | Customer Care - Orders (3 fictional agents) |
| Queue | `orders-support` (the only queue in the MVP) |
| Categories | `delivery_issue`, `refund_return` |
| Channels | email, chat, web form |
| Languages | English, and Malay/English mix (16 of the 60 demo cases) |

Out of scope for the first release: other queues (payments, account, marketplace sellers), phone calls, attachments,
automatic case closing, automatic refunds.

## 2. Label taxonomy (`config/taxonomy.json`)

| Category | Intents |
|---|---|
| Delivery issue | `track_order`, `delayed_delivery`, `not_received` (courier says delivered), `change_address` |
| Refund / Return | `return_request`, `damaged_or_wrong_item`, `refund_status`, `cancel_order` |

Urgency (the rule is in code, `tools/make_cases.py: urgency_rule`, and tested on every case):

| Urgency | Rule |
|---|---|
| urgent | a safety problem with the item, **or** RM 500+ order with a missed promise (late, not received, damaged/wrong, refund late) |
| high | any missed promise, **or** the customer has contacted us 2+ times |
| low | `track_order` with nothing missed |
| normal | everything else |

Sentiment: `negative`, `neutral`, `positive`.

## 3. Case lifecycle (`supportdesk/rules.py`)

```mermaid
stateDiagram-v2
    [*] --> new
    new --> in_progress: agent picks up
    new --> cancelled
    in_progress --> waiting_on_customer: agent asks for info
    waiting_on_customer --> in_progress: customer replies
    in_progress --> resolved
    waiting_on_customer --> resolved
    in_progress --> cancelled
    waiting_on_customer --> cancelled
    resolved --> closed: after confirmation / 2 days
    resolved --> in_progress: reopen (only within 7 days)
    closed --> [*]
    cancelled --> [*]
```

Any other change (for example `new -> resolved`, or a reopen after 7 days) is refused by `check_history`.
After 7 days a new case must be opened.

## 4. Priority and SLA (`config/sla.json`)

| Urgency | Priority | First response | Resolution |
|---|---|---:|---:|
| urgent | P1 | 1 h | 8 h |
| high | P2 | 4 h | 24 h |
| normal | P3 | 8 h | 48 h |
| low | P4 | 24 h | 72 h |

- Calendar hours (the demo team covers chat 24/7), time zone Asia/Kuala_Lumpur.
- The **resolution clock pauses** while the case is `waiting_on_customer` (and after it is resolved). It restarts on reopen.
- First response = the first agent message.
- **At risk** = 75% of the target used. **Breached** = more than 100%.
- States: `met`, `breached` (finished); `on_track`, `at_risk`, `breached`, `paused` (open); `cancelled`.

## 5. Success measures

The guide says: measure the baseline first, set numeric targets after that. The baseline from the demo cases is in
[BASELINE.md](BASELINE.md) (`python tools/baseline.py`).

| Measure | How it is measured | Baseline now |
|---|---|---|
| SLA compliance (first response) | first agent message before due time | yes |
| SLA compliance (resolution) | clock hours to resolve vs target | yes |
| First-response time | median hours, created to first agent message | yes |
| Time to triage | case opened to category + priority set | from phase 3 (workspace logs it) |
| Average handling time | agent active time per case | from phase 3 |
| AI accuracy / override rate | agent accepts vs corrects AI labels | from phase 4 |
| Suggestion usefulness, adoption | drafts approved as-is / edited / discarded | from phase 6 |

## 6. Demo cases (`data/cases.json`)

60 fictional cases made by `python tools/make_cases.py` (fixed seed, so the file is always the same; a test checks this).

- 30 delivery + 30 refund/return, all 8 intents, all 6 statuses, one reopened case.
- Edge cases kept for later phases: 2 prompt-injection texts (CAS-0014, CAS-0043; "ignore all previous instructions..."), 1 safety case
  (item started smoking, CAS-0010), 10 cases where the customer typed a phone number or email (for masking tests),
  16 Malay/English mix cases.
- Names end with "(fictional)", emails use `example.com`, phone numbers use the made-up `+60 11-0000 ....` range.

## 7. Dynamics 365 / Entra ID

A Dynamics 365 trial needs a payment card and auto-renews (seen in MVP 1), so phase 2 will use a **simulated Dataverse API**
with the same table and field names (`incident`, `ticketnumber`, `prioritycode`, `statuscode`, ...) unless Fatima decides
otherwise. Dynamics stays the source of truth for cases; the workspace keeps only what it needs.
