# Autonomous Step-DAG Workflows

DeskRelay extends linear Task Chains with a persistent Step-DAG workflow engine (`src/deskrelay/services/workflows.py`). Linear `Chain` objects remain supported and expose `Chain.to_workflow_definition()`.

## Capabilities

- Step types: `command`, `ai_continuation`, `power_action`, `checkpoint_verify`
- Sequential and parallel execution via `depends_on`
- Conditional rules: `on_success`, `on_failure`, `always`, `file_exists`, `checkpoint_changed`
- Per-step `timeout_sec` and `max_retries`
- Workflow-level `max_restarts`, `expires_at`, pause/resume, and cancellation
- Cycle/recursion rejection using Kahn's topological sort (max 64 steps)
- Redacted execution reports stored in SQLite

## Example 1 — Development

1. `code` (`ai_continuation`): AI completes code changes and saves checkpoint.
2. `build` (`command`, `depends_on: ["code"]`): Builds the project.
3. `reboot` (`power_action`, `action: "restart"`, `depends_on: ["build"]`): Authorized restart.
4. `test` (`command`, `depends_on: ["reboot"]`): Runs automated tests.
5. `report` (`ai_continuation`, `depends_on: ["test"]`, `condition: "always"`): Analyzes results, applies permitted fixes, saves final report.

## Example 2 — Download and Installation

1. `download` (`command`): Downloads artifact with exit-code verification.
2. `verify` (`command`, `depends_on: ["download"]`): Verifies checksum/signature.
3. `install` (`command`, `depends_on: ["verify"]`): Runs approved installer.
4. `reboot` (`power_action`, `action: "restart"`, `depends_on: ["install"]`).
5. `check` (`ai_continuation`, `depends_on: ["reboot"]`): Verifies installation and notifies user.

## Example 3 — Machine Learning

1. `train` (`command`): Trains model and saves checkpoint.
2. `checkpoint_check` (`checkpoint_verify`, `depends_on: ["train"]`): Verifies checkpoint integrity.
3. `resume_train` (`command`, `depends_on: ["checkpoint_check"]`): Continues after authorized restart.
4. `evaluate` (`command`, `depends_on: ["resume_train"]`): Evaluates model and saves results.
5. `notify` (`power_action`, `action: "notify"` or authorized `"shutdown"`, `depends_on: ["evaluate"]`).
