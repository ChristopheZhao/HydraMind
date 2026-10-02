# CHK-P001-WP4A-RELOCATE — Protocol-semantics relocation

<!-- checkpoint-gatekeeper:spec
{"plan_id":"PLAN-20260809-001","checkpoint":"CHK-P001-WP4A-RELOCATE","profile":"default","allow_auto_fix":false,"max_auto_fix_rounds":0,"validation_commands":["see gate.json attempts[0]"],"auto_fix_commands":[],"user_confirmation_triggers":["NEEDS_USER_CONFIRMATION","SCOPE_CHANGE_REQUIRED"]}
-->

| Item | Result | Evidence |
|---|---|---|
| One pure module in mas; kernel deleted | PASS | mas/protocol_semantics.py, coordination_decision.py; kernel absent |
| Control/Orchestration call once, no arithmetic | PASS | grep 0; invariant (b) |
| Derived consumption + reply edge (D1) | PASS | `_consumed`, `_derived_reply_target` |
| `context_refs` on the fact (D4); no re-parse | PASS | one new field |
| G-01 closed at first admission | PASS | probe test |
| Behavior preserved | PASS | RED 32/32; 1536 passed; id delta exactly −30/+21 |
| Stop-rules S1–S4 | PASS | no new types beyond field/enums; −247 lines |
| Structural invariants machine-guarded | PASS | 20 ids |
| Scope respected | PASS | out-of-scope dirs 0 diff |
| Independent review artifact | PASS | CHK-P001-WP4A-RELOCATE-independent.md |

Final checkpoint verdict: `pass`. Next scope: WP4b hub lift.
