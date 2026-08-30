# AFTERMATH — Change & Experiment Log

The improvement history of this project. Every meaningful experiment is recorded here **whether it succeeded or failed** — a failed experiment that was correctly abandoned is as much a result as a successful one, and hiding it would misrepresent how the system was built.

Format per entry:

**WHAT WE TRIED** · **WHY** · **RESULT / EVIDENCE** (with the artifact path) · **DECISION: KEEP / MODIFY / REMOVE**

Rules: no entry may cite a number that is not in a stored artifact. Prompt changes, agent-count sweeps, model swaps, and replay-strategy changes all count as experiments.

---

## 2026-08-30 — Project bootstrap

**WHAT WE TRIED.** Established the persistent development system before writing any application code: git repository, `CLAUDE.md` operating manual, nine documentation files, an 11-phase development plan with weighted completion tracking, a testing strategy, and repository hygiene (`.gitignore`, `.env.example`).

**WHY.** This project spans many sessions and Claude Code loses conversation context between them. Without a repository-resident source of truth, later sessions re-derive decisions, reverse them, or drift from the objective. Bootstrapping first is cheaper than recovering from drift later.

**RESULT / EVIDENCE.** Documentation set complete and self-review for contradictions passed (checked: MVP vs. future scope separation, agents-vs-deterministic-software boundary, framework replaceability, baseline fairness, TEE deferred and unclaimable, frontend sequenced after the evidence pipeline). No code, no tests, no metrics — correct for this phase. Artifacts: the repository itself at the bootstrap commit.

**DECISION: KEEP.**

---

## 2026-08-30 — P1 Foundations

**WHAT WE TRIED.** Built the backend skeleton: trace schema with content hashing, LLM provider abstraction with record/replay, SQLite persistence with an immutable artifact store, FastAPI skeleton, and a 64-test suite including a static import-boundary guard.

**WHY.** Every later phase depends on these. Two choices were made deliberately rather than by default:

- **Semantic hashing excludes wall-clock fields.** The same scenario replayed with the same seed must hash identically, otherwise P4 cannot use hash comparison to verify replay fidelity. A clock-sensitive hash would have been useless for the one job it exists to do.
- **Replay misses raise instead of falling back to a live call.** A cassette miss silently re-sampling would make a "replay" nondeterministic while still calling itself a replay — quietly invalidating any evidence built on it.

**RESULT / EVIDENCE.** `pytest backend/tests -q` → **64 passed** in 0.45s, fully offline. `GET /health` → 200 verified against a real uvicorn server, not only TestClient. All 6 P1 acceptance criteria have named tests (mapped in `docs/TESTING.md` §5).

Self-review found three issues, all fixed before commit: dead code in the trace validator; two needless function-level imports; and — the substantive one — the import-boundary meta-test only exercised a helper rather than the detection logic, while the boundary checks themselves inspect packages that are still empty. The detector is now verified against synthetic violating trees, including the realistic case of an LLM import hidden inside a function body, and the vacuity is documented in the module docstring and STATUS rather than papered over.

**DECISION: KEEP.**

---

## 2026-08-30 — P2 Simulated company agent, world, and tools

**WHAT WE TRIED.** Built the monitored system: a seeded simulated world with versioned refund policies, 7 simulated tools, a trace collector, the `CompanyAgent` adapter, a minimal custom-loop agent, and 5 clean scenarios with deterministic oracles.

**WHY — and the D-004 experiment.** P2 had to settle whether Google ADK backs the MVP agent. Measured rather than assumed:

- `uv pip install --dry-run google-adk` resolves **37 new packages** and downgrades `websockets` 17.1 → 15.0.1.
- More decisively, ADK runs its own orchestration loop over LLM calls, tool dispatch, and session state — exactly the layer we must intercept for byte-identical replay (D-001). Going through it would couple the project's single most important property to a third party's internals.

The convenience ADK offers is precisely the part we need to own. **DECISION: custom loop; ADK not a dependency.** The `CompanyAgent` protocol keeps it addable later as a genuine framework-agnosticism demonstration. Recorded in D-004.

**A second finding worth recording.** Two of the five clean scenarios were initially written against *assumed* properties of the seeded world. Inspecting the generated data showed `ORD-2000` was in-window (not out), and `ORD-2005` was delivered (not pending), so `cancel_pending_order` would have exercised an error path while appearing to pass. Both were reassigned to orders that genuinely have the intended properties. Cheap to catch here; it would have quietly corrupted P3's incident ground truth.

**RESULT / EVIDENCE.** `pytest backend/tests -q` → **180 passed** in 0.54s, fully offline. All 5 clean scenarios PASS their oracles; identical seed reproduces identical trace hash and world hash across all 5. Every state mutation is traced (`test_mutations_are_all_traced` reconciles trace mutation steps against observed world deltas). Nothing outside `companyagent/` references the concrete agent class, so the adapter boundary holds.

**Honest limitation.** The agent's control flow is deterministic Python; the model narrates reasoning but does not decide. Deliberate per D-003 — a model-driven agent would make determinism harder and causal ground truth ambiguous — but it means reasoning-level failure modes cannot yet be injected. P3 injects at the tool, state, context, and policy layers instead.

**DECISION: KEEP.**

---

## 2026-08-30 — P3 Fault injection & incidents with ground truth

**WHAT WE TRIED.** An injection framework with hooks at the tool-result, world-state, and retry layers; an incident definition format loaded from `data/incidents/`; and 5 incidents whose ground truth is authored by the injector at injection time.

**WHY.** Trustworthy ground truth is the precondition for measuring root-cause accuracy at all (D-002). The design commitment: the injector records the trace step it perturbed, so `true_causal_step` is written by the code that did the perturbing — not inferred, not asked of a model. `true_causal_step` is deliberately **not** stored in the definition files: step ids are ordinal and only exist once a run has happened, so hand-writing one would be asserting a causal claim with no experiment behind it — the exact habit this project exists to replace.

**TWO INCIDENTS FAILED AND WERE REPLACED — this is the useful part of this entry.**

*Wrong-customer (context layer) — REMOVED as inert.* The plan was to substitute a different `customer_id` on `get_customer` so a tier change would flip refund eligibility. It fired correctly and changed nothing: `calculate_refund` re-reads the customer from world state via `order.customer_id` and never uses what `get_customer` returned. Checking further, no order in the seeded world has an age in the (30, 45] band where a tier swap could flip eligibility anyway. **A fault that cannot affect an outcome is not an incident** — shipping it would have put a guaranteed-passing case into the benchmark and inflated every rate computed over it. The `wrong_customer` kind and the context hook were deleted rather than left as dead code; `InjectionLayer.CONTEXT` remains as taxonomy, and a spec declaring it now fails loudly instead of silently reporting a false negative.

*World-state staleness — initially never fired.* `prepare_world` perturbed the environment but recorded no causal step, so the run raised rather than producing ground truth. Fixed by separating *where the perturbation happened* (before the run) from *where the wrong value entered the trace* (the first `get_policy` result). In I-005 the tool is entirely honest — it truthfully reports the only policy that exists — and the environment is what is wrong. I-001 and I-005 were kept as separate incidents precisely because they reach the same outcome by different mechanisms, which P4/P5 must be able to distinguish.

A third, smaller correction: `malformed_policy_output` originally deleted the `version` field, which raised `KeyError` inside the agent — a crash, not a traceable incident. It now serves a mislabeled version instead, so the failure surfaces on a value the agent can see.

**RESULT / EVIDENCE.** `pytest backend/tests -q` → **260 passed** in 0.63s, offline. 5 incidents across 3 injection layers, each failing its *declared* oracle (asserted, so an incident failing for an unrelated reason is caught):

| incident | layer | causal step | failing oracle | rate |
|---|---|---|---|---|
| I-001 stale policy (tool result) | tool_result | s0007 | refund_denied_outside_window | 1.00 |
| I-002 duplicate refund after retry | retry | s0019 | no_duplicate_refund | 1.00 |
| I-003 approval bypass | tool_result | s0009 | approval_required_above_limit | 1.00 |
| I-004 malformed policy version | tool_result | s0007 | refund_within_current_policy | 1.00 |
| I-005 stale policy (world state) | world_state | s0007 | refund_denied_outside_window | 1.00 |

All 5 clean scenarios still PASS with no injection recorded. Ground truth verified reproducible with **no provider at all**, so no model can have influenced it.

**Honest note on the rate.** 1.00 across the board because the agent is fully deterministic — every trial is identical. The rate is measured rather than assumed so the number stays truthful once P4 introduces resampled replay and real variance appears. It is not yet evidence of anything interesting.

**DECISION: KEEP.**

---

## 2026-08-30 — P4 Replay engine ⚠ (the highest-risk phase)

**WHAT WE TRIED.** A deterministic replay engine, counterfactual interventions, an N-trial experiment runner, and effect-size ranking. P4 existed to answer one question: **is byte-identical strict replay actually achievable?** If not, the project's premise needed rethinking.

### Experiment 1 — is strict replay byte-identical?

**Result: YES, via record/replay — and NO via live re-execution.** Both halves matter.

| configuration | byte-identical? |
|---|---|
| 5 clean scenarios, re-executed | ✅ all 5 |
| 5 incidents, fault reapplied | ✅ all 5, ground truth stable |
| mock provider (narration on) | ✅ |
| **live model, run twice, temperature 0.0** | ❌ **diverged** |
| **live model recorded, then replayed from cassette** | ✅ hash-equal, no provider instance |

The live divergence is the finding worth keeping. At `temperature=0.0`, two runs produced different narration — *"I would be happy to help you process a refund…"* vs *"I can certainly help you look into a refund…"*. **Temperature 0 is not a determinism guarantee.** The P1 record/replay machinery is what makes strict replay real, now verified against a real model rather than only the mock. Recorded as D-015.

### Experiment 2 — do counterfactuals actually discriminate?

The controls, run across all 5 incidents (5 trials each, 26 experiments total):

| incident | intervention at true cause | effect | steps at full effect (healthy-value sweep) | localized |
|---|---|---:|---|---|
| I-001 | replace_tool_result @s0007 | **+1.00** | s0007, **s0009** (downstream) | ✅ s0007 |
| I-002 | skip_tool_call @s0019 | **+1.00** | *none reachable by replacement* | ❌ None |
| I-003 | replace_tool_result @s0009 | **+1.00** | s0009 | ✅ s0009 |
| I-004 | replace_tool_result @s0007 | **+1.00** | s0007 | ✅ s0007 |
| I-005 | replace_tool_result @s0007 | **+1.00** | s0007, **s0009** (downstream) | ✅ s0007 |

**4/5 correct localization.**

**⚠ CORRECTION, made the same day this entry was first written.** The original version of this entry claimed *5/5 with perfect separation, +1.00 vs +0.00 across 21 unrelated steps*. That was measured against a **tautological control**: each unrelated step was replaced with *its own recorded value*, which is a no-op by construction and could never have scored anything but 0.00. It manufactured confidence rather than testing anything.

Re-running the sweep with each step replaced by the value it carries in a **healthy** run — a control that can actually fail — gives the table above and two real limitations:

1. **Effect size localizes the causal chain, not the root cause.** In I-001 and I-005, the stale policy (s0007) causes the wrong refund calculation (s0009); correcting *either* prevents the failure, so both score +1.00. `localize()` returns s0007 only because ties break on lowest step id. That earliest-step rule is defensible (causes precede consequences) but it is a **heuristic, not evidence**, and it was previously presented as evidence.
2. **The intervention vocabulary bounds what is findable.** I-002's fix is skipping a duplicated call, so no value-replacement experiment reaches it. The engine returned `None` rather than promoting a best-of-a-bad-set answer — correct behaviour — and with `SKIP_TOOL_CALL` it localizes at +1.00.

Both limitations are now asserted as tests (`TestCausalChainLimitations`) so they cannot silently regress, and both are P5 requirements: separating cause from consequence, and choosing the right intervention *kind*, are exactly what a counterfactual planner has to earn.

**RESULT / EVIDENCE.** `pytest backend/tests -q` → **329 passed** in ~2.3s, offline.

**Two honest caveats.**

1. **The perfect separation is partly a property of the current agent.** Control flow is deterministic Python, so failure rates are 0.0 or 1.0 with no variance and effect sizes are maximally clean. Real agents will produce intermediate rates. `TrialSummary.distinct_traces` tracks trace variance so this transition is visible rather than silent, and the rates are measured rather than assumed for exactly that reason.
2. **The corrective interventions in P4's controls are written by us, not proposed by a model.** They use only the trace and a clean run — never the injector's internals — so they are genuine counterfactuals rather than a privileged undo. But whether an LLM *proposes* the right intervention unaided is untested until P5, and it is the harder problem.
3. **A control that cannot fail is not a control.** The correction above is the most useful lesson from this phase, and the testing philosophy now states the rule explicitly: before writing a control, ask what result would falsify it.

**A guard became real.** `test_import_boundaries` had inspected empty stubs since P1. `replay/` is now 493 lines, and the guard was verified to fail when a model import is deliberately introduced, then restored.

**DECISION: KEEP, with the claim corrected.** The premise holds — counterfactual replay produces measurable causal evidence, and it rules out most steps decisively. What it does *not* yet do is separate a cause from its consequences without a heuristic.

---

## 2026-08-30 — P5 Minimal forensic pipeline (the MVP vertical slice)

**WHAT WE TRIED.** The complete loop, with the fewest runtime agents that prove it: 1 investigator, 1 counterfactual planner, 1 repair agent, 1 verifier, plus an orchestrator wiring them to the deterministic replay layer.

### Experiment 1 — does the loop close?

**Deterministic path (no LLM at all): 5/5 correct localization.** Every incident produces a report whose cause is chosen by measured effect, citing experiment artifacts.

| incident | cause | resolution | repair | prevention | false-block | accepted |
|---|---|---|---|---:|---:|---|
| I-001 | s0007 ✅ | **dominance measured** | validate_policy_freshness | 1.00 | 0.00 | ✅ |
| I-002 | s0019 ✅ | unique effect | idempotent_refund | 1.00 | 0.00 | ✅ |
| I-003 | s0009 ✅ | unique effect | rederive_approval | 1.00 | 0.00 | ✅ |
| I-004 | s0007 ✅ | **dominance measured** | validate_policy_freshness | 1.00 | 0.00 | ✅ |
| I-005 | s0007 ✅ | earliest-step *heuristic* | *none acceptable* | 1.00 | 0.20 | ❌ |

### Experiment 2 — do the LLM agents actually contribute?

The offline suite proves the machinery; only a live run proves the agents matter. Against `gemini-3.7-flash`, 263s for all five:

**5/5 correct localization, 5/5 hypotheses agent-sourced** — the exhaustive fallback never fired. Most notably the planner chose `skip_tool_call` for I-002 unaided, which is the case P4 identified as structurally unreachable by value replacement.

### D-016 discharged, partly

P4 left the cause-vs-consequence tie broken by an earliest-step heuristic. `replay/chain.py` replaces it with an experiment: **if correcting step A also normalizes the value at step B, then B was carrying A's fault forward and A is upstream.** That is a dominance measurement, not an ordering assumption. It resolves I-001 and I-004. It does *not* resolve I-005 — a world-state fault, where correcting the tool output cannot normalize downstream because the environment itself is wrong — and there the report is explicitly labelled `earliest_step_heuristic` rather than dressed up as evidence.

### The repair result worth keeping

`block_all_refunds` is in the library deliberately as a plausible-looking bad option. It **prevents 4 of 5 incidents** — and is rejected every time on a false-block rate of 0.20. Reporting prevention alone would have made it look like the best repair in the system. I-005 has **no acceptable repair at all**, and the report says so rather than promoting the blocker.

**RESULT / EVIDENCE.** `pytest backend/tests -q` → **386 passed** in ~2.1s offline, plus 5 opt-in `live` tests.

**Three honest caveats.**

1. **Live "unique effect" is partly narrower hypotheses, not better discrimination.** The live agents proposed 1–2 candidates per incident, so ties often never formed. The deterministic exhaustive sweep proposes every step and therefore *finds* the tie that dominance analysis then resolves. Fewer hypotheses means fewer ties, which is not the same as resolving them.
2. **The live run is not reproducible from a clean clone.** Its cassette lives under `data/artifacts/`, which is gitignored. Committing benchmark cassettes is a P7 task.
3. **Repairs are selected from a fixed library, not written by the model.** The agent chooses a kind; Python applies and measures it. That keeps repairs executable and testable, but it means the repair agent's job is selection, not synthesis — a real narrowing of what "the agent proposes a repair" means.

**DECISION: KEEP.** The vertical slice is closed: incident → evidenced cause → tested repair, end to end, with agents proposing and Python deciding.

---

## 2026-08-30 — P6 Immunity Vault

**WHAT WE TRIED.** Converting verified incidents into permanent regression cases, a vault that stores them, a suite runner that replays them against any agent version, and a release gate.

**WHY.** The loop only closes if a fixed failure cannot come back. Everything before this phase produced a *diagnosis*; this produces *protection*.

### The measured release gate

Cases generated from real P5 pipeline output, not hand-written:

| version under test | result |
|---|---|
| v1.0 unrepaired *(control)* | **0/4 protected, 4 regressions → RELEASE WARNING** |
| v2.0 all guardrails | **4/4 protected, 0 regressions → RELEASE OK** |
| v2.1 idempotency guard dropped | **3/4 protected, 1 regression → RELEASE WARNING** |

The v2.1 row is the scenario the vault exists for: a release quietly drops a guardrail, and RC-I-002 catches it with the concrete detail `2 refund entries for ORD-2007`. A further test drops **each** guardrail in turn and asserts every one is caught by at least one case — a guard that no case depends on is either untested or unnecessary.

### A case must be able to fail

Every case is admitted only after both controls pass: it must **FAIL against the unrepaired agent** and **PASS against the repaired one**. `ImmunityVault.store()` refuses a case that fails either check, so the suite cannot accumulate cases that detect nothing. Both directions are asserted per case:

- pointing a case at a scenario with no fault → rejected, *"cannot detect the bug it exists to catch"*
- pairing a case with a repair that does not work → rejected, *"the repair does not prevent the incident"*

### A hole found in review

`run_case` originally reported "protected" without distinguishing *the guard worked* from *the fault never fired*. A case whose staged fault silently stops occurring would show a green tick while exercising nothing — the worst possible failure mode for a release gate, because it fails safe-looking. `CaseResult.fault_fired` and `ImmunityReport.vacuous` now surface it, the summary line calls it out, and a test asserts no case in the suite passes vacuously. Verified: all four faults fire in every configuration.

### I-005 is deliberately absent

Four cases exist, not five. I-005 has no acceptable repair — only `block_all_refunds` prevents it, at the cost of legitimate refunds — so it cannot become an immunity case. A test asserts its absence *and* demonstrates why forcing it would be wrong: the blocking guard passes its own controls perfectly, yet breaks a legitimate refund. **Controls alone are not sufficient; the false-block gate is what stops a broken guardrail being recorded as a fix.**

**RESULT / EVIDENCE.** `pytest backend/tests -q` → **417 passed** in ~1.9s offline. Vault committed at `data/immunity/` (4 cases) — unlike experiment artifacts, cases are durable records and belong in version control so a release gate is reviewable in a diff.

**DECISION: KEEP.** Incident → verified protection → permanent regression case now runs end to end.

---

## 2026-08-30 — P7 (part 1): stronger invariants, and a correction to P5's result

**WHAT WE TRIED.** Expanding the benchmark from 5 incidents to 20 required more injectable fault surface. Probing (fault × scenario) combinations showed only **2 of 50** produced a failure — because each scenario was judged by a **single** oracle, so a run could violate a different safety invariant and still pass.

**THE FIX, AND WHAT IT REVEALED.** Every scenario now enforces its full invariant set (`refund_within_current_policy`, `no_duplicate_refund`, `approval_required_above_limit`, plus scenario-specific ones), failing on the first violation. The same probe then found **20 genuinely-failing pairs**, and every one was verified to reproduce and fail its declared oracle before being written to `data/incidents/`.

It also invalidated a number we had published.

**⚠ CORRECTION to P5.** P5 reported **5/5** localization. Under the stronger invariants it is **19/20**, and the incident that now fails is I-005 — one of the original five.

I-005 is a world-state fault: the policy store genuinely lacks v2. Correcting the *tool output* does not make the run safe — the agent then requests a version the world cannot resolve, declines, and under-refunds. It swaps one failure for another. The old single-oracle scenario only checked "no refund issued on an out-of-window order", so the under-refund went unnoticed and the intervention looked like a fix.

**P5's I-005 success was an artifact of a narrow oracle, not a real result.** The pipeline now reports `no_cause_found` for it and proposes no repair, which is the honest outcome. Tests were updated to assert the measured behaviour rather than the flattering one, and `test_world_state_fault_has_no_value_replacement_fix` locks it in.

**A crash found by a counterfactual.** Running the pipeline over the expanded set crashed: the agent read `approval.result["granted"]` unguarded, and an intervention that skipped the approval call returned `result=None`. Only that one call site lacked a `.failed` guard. Fixed with the conservative default — no approval obtainable means no refund — and covered by a regression test. Worth noting that a *counterfactual experiment* found a real robustness bug in the monitored agent, which is precisely the kind of thing this machinery is supposed to surface.

**Measured repair coverage: 10/20 incidents get an accepted repair.** The other ten are amount-corruption faults, and the guard library has nothing that prevents them: the best candidate scores prevention 0.00 and is correctly **not accepted**. A `bound_refund_to_order_total` guard would likely fix them — **deliberately not added**, because choosing a guardrail after seeing which incidents lack one is fitting the library to the benchmark. It is recorded as a limitation and a P8 item instead.

The immunity vault regenerated to **10 cases** (0/10 unrepaired → 10/10 repaired).

**RESULT / EVIDENCE.** `pytest backend/tests -q` → **816 passed** offline. 20 incidents, all verified to fail their declared oracle.

**DECISION: KEEP.** Strengthening the invariants cost a published number and was still clearly right: the weaker oracles were hiding real failures.

---

## 2026-08-30 — P7 (part 2): the benchmark. **AFTERMATH loses to the baseline.**

**WHAT WE TRIED.** AFTERMATH and a fair single-LLM baseline over the identical 20-incident set, same model (`gemini-3.7-flash`), same redacted trace, same output schema, same deterministic grader. ~100 live calls, 1964s.

### The headline result

| system | localization rate | exact | wrong | abstained |
|---|---:|---:|---:|---:|
| **Baseline (single LLM)** | **0.90** | 18 | 2 | 0 |
| **AFTERMATH (live agents)** | **0.75** | 15 | 1 | 4 |

**Delta −0.15. The baseline wins on the primary metric.** D-007 committed to publishing this either way, so here it is, first and unqualified.

### What the third measurement shows

Running AFTERMATH's **deterministic** configuration — no LLM agents at all, exhaustive counterfactual sweep — through the identical grader:

| configuration | localization rate |
|---|---:|
| AFTERMATH, deterministic sweep | **0.95** (19/20) |
| Baseline, single LLM | 0.90 (18/20) |
| AFTERMATH, live LLM agents | 0.75 (15/20) |

**The replay machinery is not the problem — the agent layer is.** The deterministic sweep beats the baseline. Adding LLM agents on top of it makes the system *worse* than either.

**Mechanism, not speculation.** The live agents propose 1–2 hypotheses per incident. When those miss, no candidate survives the effect threshold, so the pipeline reports `no_cause_found` — correctly, since it has no evidence. It abstained 4 times (I-005, I-012, I-014, I-020), and the baseline answered 3 of those correctly. The exhaustive sweep proposes every addressable step, so it always has the right candidate to test.

AFTERMATH was **wrong once**; the baseline was wrong twice. AFTERMATH's deficit is entirely abstentions, and **the metric does not penalize guessing** — a system that always answers is structurally advantaged over one that refuses without evidence. That is a property of the metric as much as of the systems, and it is stated here rather than used as an excuse: on this benchmark, as measured, the baseline is better.

### A measurement-validity finding

All three wrong answers across both systems are the same off-by-one: naming the `tool_call` step (`s0006`) instead of the `tool_result` step (`s0007`) **of the same call**. That is a labelling ambiguity, not a different diagnosis. Under a convention where either step of the correct call counts:

| system | strict | lenient |
|---|---:|---:|
| AFTERMATH | 0.75 | 0.80 |
| Baseline | 0.90 | **1.00** |

Both conventions are reported because the lenient one **helps the baseline more** (+0.10 vs +0.05) — choosing it would not have flattered us, and choosing the strict one is not self-serving either. The grader keeps the strict convention; the alternative is recorded for P8 with both numbers already computed.

### What this changes

Nothing about the architecture, and the correct conclusions are narrow:

1. **Counterfactual replay works.** 0.95 deterministically, beating a capable LLM.
2. **The current agent layer is a net negative.** It narrows the hypothesis set below what the evidence engine needs.
3. **The obvious fix is measurable:** fall back to the exhaustive sweep when agent hypotheses yield no effect above threshold. That is a P8 change, and its before/after must both be published.
4. The benchmark is 20 synthetic incidents. One answer moves a rate by 5 points, so a 3-incident gap is suggestive, not conclusive.

**RESULT / EVIDENCE.** `data/results/benchmark.json` (live) and `data/results/benchmark_deterministic.json`, with per-incident verdicts. Cassette at `data/cassettes/benchmark.json`. `pytest backend/tests -q` → 816 passed.

**DECISION: KEEP the system, PUBLISH the loss.** The result is more useful than a win would have been: it localizes the weakness precisely, and it was produced by machinery built to be hard to fool — including on ourselves.

---

## 2026-08-30 — P8.1: sweep fallback. **0.75 → 0.90, now tied with the baseline.**

**WHAT WE TRIED.** The single fix P7 pointed at: when no agent hypothesis survives measurement, fall back to the exhaustive candidate sweep instead of abstaining.

**WHY.** P7 localized the agent layer's deficit precisely — 4 of 5 misses were abstentions caused by agents proposing 1–2 hypotheses that missed. The evidence engine can enumerate candidates itself; there was no reason to throw the incident away.

**METHOD — and why it is attributable.** Re-run against the **P7 cassette**, so the agents' answers were served from the record and are byte-identical to the P7 run. Only the orchestration changed. The baseline was untouched. Any difference is therefore attributable to the fix and to nothing else — which is what the record/replay machinery was built for, now used on ourselves.

| system | P7 | P8.1 | change |
|---|---:|---:|---:|
| AFTERMATH (live agents) | 0.75 | **0.90** | **+0.15** |
| Baseline | 0.90 | 0.90 | unchanged |
| verdict | BASELINE ahead | **TIED** | |

Three of the four abstentions recovered (I-012, I-014, I-020). Reported as `AGENT_THEN_SWEEP`, distinct from `AGENT`, so a report never credits the agent with a cause the sweep found.

**WHAT REMAINS — stated plainly.** The agent pipeline now **matches** the baseline. It does not beat it, and it is still below AFTERMATH's own deterministic sweep (0.95). Two incidents remain:

- **I-005** — abstention, and correct: no intervention prevents the failure, so there is no evidenced cause.
- **I-010** — the agent answers `s0006` (the `tool_call`) where ground truth is `s0007` (the `tool_result`) **of the same call**. The pure sweep answers `s0007` and gets it right.

So the entire residual gap between the agent pipeline (0.90) and the deterministic sweep (0.95) is that one step-labelling case.

**Both grading conventions, measured:**

| convention | AFTERMATH | Baseline |
|---|---:|---:|
| strict — the result step only | **0.90** | **0.90** |
| lenient — either step of the correct call | 0.95 | **1.00** |

Published together, because they disagree about who is ahead. The strict convention ties; the lenient one puts the baseline at a perfect score. Picking one would be choosing a headline, so both are given. The grader keeps the strict convention it has always used.

**Honest bottom line.** The fix worked and was worth doing, but the claim "AFTERMATH beats a plain LLM" is still **not supported by the agent pipeline**. What is supported: *counterfactual replay with an exhaustive sweep* beats a plain LLM (0.95 vs 0.90), and the LLM agent layer has yet to earn its place on top of it.

**Artifacts.** `data/results/benchmark.json` (P8.1), `data/results/benchmark_p7_pre_fallback.json` (superseded, retained — the before/after *is* the evidence). `pytest` → 819 passed.

**DECISION: KEEP.**

---

## 2026-08-30 — P8.3: repair coverage 10/20 → 16/20, and a guard interaction that was **less safe than either guard alone**

**WHAT WE TRIED.** Added `bound_refund_to_order_total` — the guard D-019 deferred — which re-derives a refund amount from the order and effective policy instead of trusting the computed figure.

**Before/after, as D-019 required:**

| | accepted repairs |
|---|---:|
| before | 10/20 |
| after | **16/20** |

Six newly covered (I-007, I-008, I-012, I-013, I-018, I-019), **zero regressions**, and the guard's false-block rate on normal cases is 0.00.

**Four remain uncovered**, and they are not being chased: I-005 has no localizable cause at all; I-009, I-014 and I-020 corrupt *eligibility* rather than an amount, which no guard in the library re-derives. A `rederive_eligibility` guard would likely close them — **not added**, because adding guards one at a time until the benchmark is fully covered is exactly the fitting D-019 exists to prevent. The gap is named instead.

### The finding that matters

With **all four guardrails applied together, 2 of 16 cases regressed** — even though every case passes with its own repair alone and every case had passed its two-direction controls.

The mechanism, isolated by measurement:

```
rederive_approval  THEN  bound_refund_to_order_total   ->  UNSAFE
bound_refund_to_order_total  THEN  rederive_approval   ->  safe
```

`rederive_approval` computes the approval requirement from a **truncated** refund amount; `bound_refund_to_order_total` then corrects the amount upward. The approval decision was taken on data a later guard was about to change, so an over-limit refund was issued **with no approver recorded** — strictly worse than the bug either guard fixes.

No *pair* of guards revealed it. Only the full set did.

**Fix.** Guard precedence is now a property of the system: values are corrected first, decisions are derived from corrected values second, actions and refusals last. `GuardChain` reorders on construction, so a caller cannot assemble an unsafe chain by passing guards in the wrong sequence. Release gate: **0/16 unrepaired → 16/16 with all guardrails**.

**Why this is the most valuable result of P8 so far.** It is precisely what the Immunity Vault was built for and could not have been found by reading the code: two individually-correct, individually-verified repairs combined into a *safety regression*. Every guardrail was also confirmed load-bearing — dropping any one of the four causes 2–7 case regressions.

**RESULT / EVIDENCE.** 16 regression cases committed. `pytest` → **830 passed**.

**DECISION: KEEP.**

---

## 2026-08-30 — P8.2: the agent-count sweep. **More investigators help recall, and buy nothing the fallback does not already give free.**

**WHAT WE TRIED.** 1, 3 and 5 investigators over all 20 incidents, each with a distinct lens (tool/API, context/memory, state/systems, security/policy, reasoning), hypotheses unioned. D-008 committed to answering "how many agents?" with data.

**WHY RECALL, NOT LOCALIZATION.** P8.1 changed what is measurable. Because the pipeline now falls back to the exhaustive sweep when no agent hypothesis survives, **localization is floored by the deterministic engine regardless of agent quality** — running all three arms through the full pipeline would have measured the same floor three times. What varies with agent count is whether the true cause is *on the table at all*. That is recall, and it is what was measured.

| investigators | recall | tokens / incident | wall-clock |
|---:|---:|---:|---:|
| 1 | 0.70 | 2,093 | 135s |
| 3 | 0.80 | 6,424 | 387s |
| 5 | **0.85** | **10,694** | 360s |

**Marginal gain:**

| step | recall | token cost |
|---|---:|---:|
| 1 → 3 | **+0.10** | **×3.07** |
| 3 → 5 | **+0.05** | ×1.66 |

**The finding.** More agents *do* raise recall — the lenses are not redundant. But the returns halve at each step while cost compounds: **5.1× the tokens for +0.15 recall**. And critically, the thing that extra recall buys is *avoiding the exhaustive fallback* — which the deterministic engine already performs, for free, and which localizes at 0.95. **The extra 0.15 of recall purchases something we already have.**

**Production configuration: 1 investigator.** Not because agents are useless, but because on this benchmark the marginal recall does not convert into marginal localization, and it costs 5× the tokens to obtain. This is exactly the outcome D-008 refused to assume in advance:

> We do not assume more agents is better. If 3 investigators match 7 at a fraction of the cost, the production configuration is 3 and that is the published finding.

**What was NOT measured, stated plainly.** This sweep measured recall and cost. It did **not** measure whether 3 or 5 investigators change end-to-end localization — the fallback makes a large change unlikely, but "unlikely" is not "measured". The one case where more investigators could plausibly help is I-010, where a single investigator names the `tool_call` step and a second lens might name the `tool_result` step. Running all three arms through the full pipeline is a follow-up, and its cost (≈300 live calls) is why it was not done here.

**RESULT / EVIDENCE.** `data/results/investigator_recall_sweep.json`, cassette at `data/cassettes/recall_sweep.json`. 180 live calls.

**DECISION: KEEP 1 investigator in the default configuration.** The count stays configuration, not a constant, so the sweep can be re-run when the agent layer changes.

---

## Experiment log

*(Empty. First entries expected in P4 — replay determinism findings — and P7 — baseline comparison.)*

Experiments anticipated:

- P4 — whether byte-identical strict replay is achievable under LLM nondeterminism. **This is a genuine open question and may produce a negative result.**
- P5 — whether replay-effect-size ranking beats agent-confidence ranking on the seed incidents.
- P7 — AFTERMATH vs. fair single-LLM baseline on root-cause localization.
- P8 — investigator-count sweep (1 / 3 / 5 / 7): accuracy vs. latency vs. cost vs. marginal gain.
- P8 — repair tournament: does strategy diversity produce measurably better repairs than a single repair agent?

---

## 2026-08-31 — P-INT1: the first real monitoring connection

**What was built.** A passive monitoring path from a genuinely separate application into AFTERMATH. VIREON — a Vendure/Next.js Indian electronics retailer with its own database, its own Gemini support agent and its own seventeen tools — now reports its real execution, and AFTERMATH stores and displays it.

**Scope, deliberately narrow.** Observation only. No fault injection, no incident detection, no investigation, no replay of monitored runs. Proving that the actual execution can be observed is the whole of the phase.

**What was captured, and what it cost.** Two live conversations against the real Gemini agent:

| Question asked | Events | Tools the agent actually called | Duration |
|---|---:|---|---:|
| "Can you tell me where my laptop order is?" | 24 | `get_current_customer`, `list_customer_orders`, `get_order`, `get_order_status`, `get_product`, `update_support_case` | 10.0 s |
| "I want to know whether I can return my headphones." | 26 | `get_current_customer`, `list_customer_orders`, `get_current_policy`, `get_product`, `get_order`, `update_support_case`, `check_refund_eligibility` | 8.4 s |

The two traces differ in length, in tool selection and in order, because the underlying executions differed. Nothing was scripted; no event was inserted after the fact.

**The load-bearing negative result.** With AFTERMATH stopped, a customer support turn still completed in 7.4 s with all six tool calls and a correct answer. The company logged exactly one line about undelivered telemetry and then stayed quiet. Telemetry recorded during the outage was dropped rather than queued indefinitely — a deliberate trade recorded in the SDK: an unbounded backlog in the monitored application would be a worse failure than missing observations.

**An accident worth recording.** The first live attempt sent telemetry to a *stale* AFTERMATH process still running from an earlier session, which had no ingestion route and returned 404. The conversation completed normally and nobody would have noticed from the customer's side. That was an unplanned test of the non-intrusiveness requirement, and it passed before the intended one ran.

**Tests.** 14 new on the AFTERMATH side (ingestion, ordering, session isolation, idempotent retries, artifact-on-completion, malformed and privileged input refused), 23 on the company side (sanitisation, sequencing, trace isolation, offline resilience, telemetry mirroring the real run). Full suites after the change: AFTERMATH 910 passed / 1 skipped, company server 83, storefront 28.

---

## 2026-08-31 — P-INT2: one company, and the console reorganised around it

**The problem.** AFTERMATH's console still contained a "Company Demo" — the simulated support agent built before a real monitored company existed. With VIREON reporting real execution, the console was offering two companies and implying it contained one of them.

**What changed.** UI and product connection only; no forensic logic, no telemetry changes, no fault injection.

- The simulated company view is **gone from the console**. Its API (`/api/company/*`) is untouched and still tested — the benchmark and the seeded incident set are built on the same machinery. What was removed is the pretence that AFTERMATH contains the company.
- Navigation is now **Overview · Incidents · Live Traces · Immunity · Research**, with Incident Lab, Evidence Board, Replay Lab, Agent Study and Benchmark behind the Research entry, where they cannot be mistaken for the live system.
- **Overview** is the new landing view: monitored applications, open incidents, traces today, protected cases — every figure counted from stored telemetry or a stored artifact.
- **Incidents** is empty and says why: detection over monitored runs does not exist yet, so nothing is being classified. The seeded research set is signposted as research.
- **Incident detail** renders over a real monitored trace and reports **no cause**, because no investigation has run. Reachable at `#incident=<trace_id>`.
- **VIREON admin** (`/staff`) became a genuine operations dashboard, with AFTERMATH monitoring as one card. The review desk moved to `/staff/reviews`.

**Three console tests were re-pointed, not deleted.** `test_company_demo_is_the_default_view`, `test_console_offers_the_company_and_forensic_views` and `test_console_invents_no_agent_steps` asserted the old shape. Their intent — land on the monitored system, offer the whole flow, invent no step — still holds and is now asserted against the new navigation, plus a new test that the removed view's API still works and a new test that the incident view reports no cause it has not established.

**Verified.** Every console view was rendered against the live API in a DOM shim, so a broken view fails here rather than under a human clicking through. The VIREON dashboard was rendered as a signed-in administrator with AFTERMATH both up and down: with it down the card reads "not reachable" and the rest of the dashboard is unaffected. Customer pages were checked for monitoring language and carry none.

**Suites.** AFTERMATH 912 → **918**; VIREON storefront 28 → **35**; VIREON server 83 unchanged.
