---
id: placeholder-uuidv4
name: Vote and panel fixture
description: A majority-vote judge with a panel applicability gate.
status: proposed
judge_config:
  type: majority_vote
  model: anthropic/claude-opus-5-5
  effort: high
  votes: 3
validation_stats:
  cohens_kappa: 0.74
  ci_low: 0.58
  ci_high: 0.87
---

# Vote and panel fixture

Judge the conversation below.

{{transcript}}
