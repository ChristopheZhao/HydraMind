#!/usr/bin/env bash
# This scenario requires typed proof that search.web and image.generate effects
# occurred. ToolExecution ledger rows are not sufficient quality authorization.

set -euo pipefail

cat >&2 <<'EOF'
MAS production blog scenario is blocked.

reason: required_tools_unsupported

The scenario intentionally does not invoke `hydramind goal` until HydraMind has
a typed required-effect verification contract. Do not remove required_tools from
goal_spec.json or infer success from prompt wording, trace text, or ToolExecution
ledger status; doing so would create an ungoverned authorization bypass.
EOF

exit 3
