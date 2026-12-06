## What does this PR do?

<!-- One or two sentences. -->

## Read this first

We **don't accept PRs that add or change evals, personas or goals** (including anything under
`evals/`, `personas/`, `goals/` or `candidates/`). Every change has to be revalidated against
human graders and released as a new benchmark version. If you found a problem or have an idea,
use the [issue forms](https://github.com/CareerBench/CareerBench/issues/new/choose). PRs that
change that content will be closed. See CONTRIBUTING.md.

PRs for typos, documentation and tooling (`scripts/`, `tests/`) are welcome.

## Linked issue

Closes #

## Checklist

- [ ] This PR doesn't add or change an eval, persona or goal
- [ ] Content checks pass locally (`uv run python scripts/validate_content.py .` and `uv run pytest`)
- [ ] Commits are signed off (`git commit -s`) per the DCO
- [ ] If I used AI tools, I've reviewed and understand every line of this change
