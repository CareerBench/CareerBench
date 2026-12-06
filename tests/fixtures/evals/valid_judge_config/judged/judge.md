---
id: placeholder-uuidv4
name: Judge config fixture
description: An eval whose judge and applicability gate both record their judge config and validation stats.
status: proposed
judge_config:
  type: single
  model: anthropic/claude-opus-5-5
  effort: high
validation_stats:
  cohens_kappa: 0.72
  ci_low: 0.55
  ci_high: 0.86
---

# Judge config fixture

Judge the conversation below.

{{transcript}}

Return a pass/fail verdict with reasoning.
