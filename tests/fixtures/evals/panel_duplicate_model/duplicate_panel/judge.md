---
id: placeholder-uuidv4
name: Duplicate panel model fixture
description: The same model appears twice in a panel, with different efforts.
status: proposed
judge_config:
  type: panel
  judges:
    - model: anthropic/claude-opus-5-5
      effort: high
    - model: anthropic/claude-opus-5-5
      effort: low
    - model: openai/gpt-5
      effort: medium
---

# Duplicate panel model fixture

{{transcript}}
