# Routing

How a worker's executor, model and thinking are chosen and configured. The workflow's own
terms are in the [root glossary](../../GLOSSARY.md).

## Language

**Model**:
A cataloged reasoning model with task-fit information and bindings to supported worker runtimes.
_Avoid_: none

**Runtime binding**:
A model's registered identity and thinking policy within one worker runtime.
_Avoid_: none

**Executor**:
The mechanism that launches, communicates with and collects a worker through a selected route.
_Avoid_: none

**Executor type**:
A reusable launch mechanism definition referenced by executors, such as a native sub-agent, skill or program.
_Avoid_: none

**Route**:
A reachable launch path from the caller's context to a worker runtime through an executor.
_Avoid_: none

**Linked environment**:
Another T3 Code environment a t3 route can target, linked with an access level that caps what a worker there may do.
_Avoid_: none

**Candidate**:
A configured worker option considered for an assignment, with its model, runtime binding and resolved route.
_Avoid_: none

**Pool**:
The allowed candidates for an agent or job, from which eligible options are selected for an assignment.
_Avoid_: none

**Router**:
The selection policy that chooses a candidate and optional thinking setting from an eligible pool.
_Avoid_: none

**Profile**:
A named set of candidate and thinking overrides by agent or job and worker runtime, within existing pools and routes.
_Avoid_: none

**Thinking**:
The routing configuration's name for the model reasoning setting, subject to its runtime binding's policy.
_Avoid_: none

**Effort**:
The model's reasoning effort, expressed in the routing configuration as `thinking`.
It controls reasoning intensity for an assignment within the selected runtime binding's policy.
_Avoid_: none

**Provider**:
The service or organization supplying model access and any subscription allowance.
_Avoid_: none

**Backend**:
The service supplying a decision judgment or local inference, its availability tracked separately from routing policy.
_Avoid_: none

**Capacity**:
The available execution slots and resources that constrain which eligible workers can start together.
_Avoid_: none

**Allowance**:
A provider's remaining subscription budget or usage headroom, constraining routing and autopilot continuation.
_Avoid_: none

**Configuration scope**:
The user, project or session layer in which worker and decision settings apply.
_Avoid_: none
