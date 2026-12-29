# Implementation Discipline

Use when planning, implementing, refactoring, or reviewing code. 
The goal is that the implementer and the next maintainer quickly understand where the program begins, what data it accepts, what it changes, and when the work is verified.

"Turbo Pascal discipline" means explicitness and orderliness, not copying Pascal syntax or imposing a single style on every language. 
Respect idioms, tools, and conventions of the existing project.

## Before Changing

- First determine what the program does now: entry point, call chain, data contracts, responsible modules, and existing conventions.
- Separate current behavior, historical or compatibility constraints, and the intended future outcome. Do not turn assumptions into requirements without proof.
- Define the minimal compatible change, its side effects, and the verification appropriate to the task and project rules.
- Preserve existing work and authorizations. Merely asking or reviewing does not authorize a change.

## During Implementation

### Clear entry point and lifecycle

- For any process, command, job, or request, it must be clear where execution begins and how it normally ends.
- Place initialization, error handling, and resource cleanup at understandable points. Avoid hidden startup, hidden network calls, or writes at module import.
- Use existing managers and dependency boundaries; do not create parallel entry points or multiple owners of the same state without need.

### Explicit data contracts

- At public and intermodule boundaries, state expected inputs and outputs with appropriate types, schemas, or other verifiable contracts.
- At external boundaries, validate untrusted data. Type hints in a dynamic language are not an executable check.
- For important state and values, prefer a dedicated type, enum, or constrained set over an ambiguous dict, arbitrary text, or hidden conventions.
- Declare local variables only when they add clarity. Add a type only where it improves understanding, the contract, or error detection.

### Bounded responsibilities and readable flow

- A function should represent a recognizable step with a clear purpose. A module and class should combine related responsibilities.
- Split long or branched procedures along business or technical boundaries, not mechanically by line count. Pay special attention to procedures that mix validation, decision-making, multiple writes, and response formatting.
- When splitting, preserve important boundaries: transactions, idempotency, order of effects, error handling, and resource lifecycle.
- Make state changes visible: who writes, what changes, and under what condition. Do not hide bugs behind broad exceptions or silent default values.
- Do not introduce abstractions, classes, new layers, or development tools simply because they exist. Use them only when they improve the contract, safety, or maintainability.

## After Change or During Review

- After each significant action, review the actual result against the expected result before proceeding.
- Verify affected behavior using methods allowed by the task and project. Clearly separate completed reviews, tests, and unverified assumptions.
- In reviews, report first concrete risks: file and line, context, consequence, and the feasible next step. Separate observed fact from conclusion.
- In handover, state what changed, why, how it was verified, and what remains open. Do not declare success without appropriate proof.

Prefer small, visible changes. Break larger refactors into steps that preserve behavior and allow incremental review; do not impose a universal line-count rule or mandatory program form.