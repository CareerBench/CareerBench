"""Tests for the content validator.

Each test assembles a throwaway repo under tmp_path: the real `_schemas/` and
`_example/` folders for all three content types, plus a named fixture case from
tests/fixtures/<content_type>/<case>/ overlaid onto that content type. Because the
base repo is valid, an overlaid fixture case trips exactly the one rule it targets.
One test points the validator at the actual checked-in content so the shipped
files stay valid.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import yaml

from validate_content import CANDIDATE_TYPES, CONTENT_TYPES, main, realism_band, run

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES_ROOT = Path(__file__).resolve().parent / "fixtures"


def build_repo(
    tmp_path: Path,
    *,
    evals: str | None = None,
    personas: str | None = None,
    goals: str | None = None,
    candidates: str | None = None,
) -> Path:
    """Assemble a repo root: real _schemas + _example for each type, plus named fixture cases.

    A ``candidates`` case is laid over the whole ``candidates/`` folder, so it holds
    ``evals/``, ``personas/`` and ``goals/`` subfolders as needed.
    """
    for content_type in CONTENT_TYPES:
        source = REPO_ROOT / content_type.directory
        shutil.copytree(source / "_schemas", tmp_path / content_type.directory / "_schemas")
        shutil.copytree(source / "_example", tmp_path / content_type.directory / "_example")
    for candidate_type in CANDIDATE_TYPES:
        source = REPO_ROOT / candidate_type.directory
        shutil.copytree(source / "_schemas", tmp_path / candidate_type.directory / "_schemas")
        shutil.copytree(source / "_example", tmp_path / candidate_type.directory / "_example")

    overlay(tmp_path, "evals", evals)
    overlay(tmp_path, "personas", personas)
    overlay(tmp_path, "goals", goals)
    overlay(tmp_path, "candidates", candidates)
    return tmp_path


def overlay(tmp_path: Path, directory: str, case: str | None) -> None:
    if case is None:
        return
    source = FIXTURES_ROOT / directory / case
    shutil.copytree(source, tmp_path / directory, dirs_exist_ok=True)


def assert_problem(report, code: str, path_fragment: str) -> None:
    rendered = [p.render() for p in report.problems]
    assert report.has_problem(code=code, path_fragment=path_fragment), rendered


def test_real_repo_passes():
    report = run(REPO_ROOT)
    assert report.ok, [p.render() for p in report.problems]


def test_valid_minimal_repo_passes(tmp_path):
    root = build_repo(tmp_path)
    report = run(root)
    assert report.ok, [p.render() for p in report.problems]


def test_valid_eval_case_passes(tmp_path):
    root = build_repo(tmp_path, evals="valid")
    report = run(root)
    assert report.ok, [p.render() for p in report.problems]


def test_bad_slug(tmp_path):
    root = build_repo(tmp_path, evals="bad_slug")
    report = run(root)
    assert_problem(report, "invalid_slug", "BadSlug")


def test_missing_judge_file(tmp_path):
    root = build_repo(tmp_path, evals="missing_judge")
    report = run(root)
    assert_problem(report, "missing_main_file", "no_judge")


def test_missing_frontmatter(tmp_path):
    root = build_repo(tmp_path, evals="missing_frontmatter")
    report = run(root)
    assert_problem(report, "missing_frontmatter", "judge.md")


def test_unknown_frontmatter_key(tmp_path):
    root = build_repo(tmp_path, evals="unknown_key")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "judge.md")


def test_blank_name(tmp_path):
    root = build_repo(tmp_path, evals="blank_name")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "judge.md")


def test_bad_status(tmp_path):
    root = build_repo(tmp_path, evals="bad_status")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "judge.md")


def test_bad_id(tmp_path):
    root = build_repo(tmp_path, evals="bad_id")
    report = run(root)
    assert_problem(report, "invalid_id", "judge.md")


def test_published_requires_real_id(tmp_path):
    root = build_repo(tmp_path, evals="published_placeholder")
    report = run(root)
    assert_problem(report, "published_requires_real_id", "judge.md")


def test_duplicate_id(tmp_path):
    root = build_repo(tmp_path, evals="duplicate_id")
    report = run(root)
    assert_problem(report, "duplicate_id", "two")


def test_duplicate_name_case_insensitive(tmp_path):
    root = build_repo(tmp_path, evals="duplicate_name")
    report = run(root)
    assert_problem(report, "duplicate_name", "two")


def test_empty_body(tmp_path):
    root = build_repo(tmp_path, evals="empty_body")
    report = run(root)
    assert_problem(report, "empty_body", "judge.md")


def test_missing_transcript_placeholder(tmp_path):
    root = build_repo(tmp_path, evals="missing_placeholder")
    report = run(root)
    assert_problem(report, "missing_required_placeholder", "judge.md")


def test_unknown_placeholder(tmp_path):
    root = build_repo(tmp_path, evals="unknown_placeholder")
    report = run(root)
    assert_problem(report, "unknown_placeholder", "judge.md")


def test_empty_applicability_body(tmp_path):
    root = build_repo(tmp_path, evals="empty_applicability")
    report = run(root)
    assert_problem(report, "empty_applicability_body", "applicability.md")


def test_valid_judge_config_passes(tmp_path):
    root = build_repo(tmp_path, evals="valid_judge_config")
    report = run(root)
    assert report.ok, [p.render() for p in report.problems]


def test_judge_config_missing_effort(tmp_path):
    root = build_repo(tmp_path, evals="judge_config_missing_effort")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "missing_effort/judge.md")


def test_judge_config_model_needs_provider(tmp_path):
    root = build_repo(tmp_path, evals="judge_config_bad_model")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "bad_model/judge.md")


def test_validation_stats_out_of_range(tmp_path):
    root = build_repo(tmp_path, evals="validation_stats_out_of_range")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "out_of_range/judge.md")


def test_validation_stats_requires_judge_config(tmp_path):
    root = build_repo(tmp_path, evals="validation_stats_without_judge_config")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "stats_only/judge.md")


def test_validation_stats_bad_interval(tmp_path):
    root = build_repo(tmp_path, evals="validation_stats_bad_interval")
    report = run(root)
    assert_problem(report, "invalid_validation_stats_interval", "bad_interval/judge.md")


def test_applicability_validation_stats_bad_interval(tmp_path):
    root = build_repo(tmp_path, evals="applicability_bad_interval")
    report = run(root)
    assert_problem(report, "invalid_validation_stats_interval", "app_bad_interval/applicability.md")


def test_applicability_frontmatter_unknown_key(tmp_path):
    root = build_repo(tmp_path, evals="applicability_unknown_key")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "app_unknown_key/applicability.md")


def test_valid_majority_vote_and_panel_pass(tmp_path):
    root = build_repo(tmp_path, evals="valid_vote_and_panel")
    report = run(root)
    assert report.ok, [p.render() for p in report.problems]


def test_judge_config_missing_type(tmp_path):
    root = build_repo(tmp_path, evals="judge_config_missing_type")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "missing_type/judge.md")


def test_judge_config_unknown_type(tmp_path):
    root = build_repo(tmp_path, evals="judge_config_unknown_type")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "unknown_type/judge.md")


def test_single_judge_rejects_votes(tmp_path):
    root = build_repo(tmp_path, evals="single_with_votes")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "single_votes/judge.md")


def test_majority_vote_needs_odd_votes(tmp_path):
    root = build_repo(tmp_path, evals="majority_vote_bad_votes")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "bad_votes/judge.md")


def test_panel_too_small(tmp_path):
    root = build_repo(tmp_path, evals="panel_too_small")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "small_panel/judge.md")
    assert_problem(report, "invalid_panel_size", "small_panel/judge.md")


def test_panel_even_size(tmp_path):
    # The schema alone must reject 4 judges (other tools may read only the schema),
    # and the script adds a readable explanation on top.
    root = build_repo(tmp_path, evals="panel_even_size")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "even_panel/judge.md")
    assert_problem(report, "invalid_panel_size", "even_panel/judge.md")


def test_panel_duplicate_model(tmp_path):
    root = build_repo(tmp_path, evals="panel_duplicate_model")
    report = run(root)
    assert_problem(report, "duplicate_panel_model", "duplicate_panel/judge.md")


def test_valid_labels_pass(tmp_path):
    root = build_repo(tmp_path, evals="valid_labels")
    report = run(root)
    assert report.ok, [p.render() for p in report.problems]


def test_published_eval_requires_labels(tmp_path):
    root = build_repo(tmp_path, evals="labels_missing")
    report = run(root)
    assert_problem(report, "missing_labels", "no_labels/judge.md")


def test_unknown_label_dimension(tmp_path):
    root = build_repo(tmp_path, evals="labels_unknown_dimension")
    report = run(root)
    assert_problem(report, "unknown_label_dimension", "eval_labels.yml (unknown_dimension)")


def test_unknown_label_value(tmp_path):
    root = build_repo(tmp_path, evals="labels_unknown_value")
    report = run(root)
    assert_problem(report, "unknown_label_value", "eval_labels.yml (unknown_value)")


def test_missing_label_dimension(tmp_path):
    root = build_repo(tmp_path, evals="labels_missing_dimension")
    report = run(root)
    assert_problem(report, "missing_label_dimension", "eval_labels.yml (missing_dimension)")


def test_single_label_rejects_list(tmp_path):
    root = build_repo(tmp_path, evals="labels_list_for_single")
    report = run(root)
    assert_problem(report, "invalid_label_shape", "eval_labels.yml (list_for_single)")


def test_list_label_rejects_string(tmp_path):
    root = build_repo(tmp_path, evals="labels_string_for_list")
    report = run(root)
    assert_problem(report, "invalid_label_shape", "eval_labels.yml (string_for_list)")


def test_list_label_rejects_empty_list(tmp_path):
    root = build_repo(tmp_path, evals="labels_empty_list")
    report = run(root)
    assert_problem(report, "invalid_label_shape", "eval_labels.yml (empty_list)")


def test_list_label_rejects_duplicate_value(tmp_path):
    root = build_repo(tmp_path, evals="labels_duplicate_value")
    report = run(root)
    assert_problem(report, "duplicate_label_value", "eval_labels.yml (duplicate_value)")


def test_confidence_must_not_be_stored_in_eval_labels(tmp_path):
    root = build_repo(tmp_path, evals="confidence_mismatch")
    report = run(root)
    assert_problem(report, "derived_label_not_stored", "eval_labels.yml (stats_mismatch)")
    messages = [p.message for p in report.problems if p.code == "derived_label_not_stored"]
    assert "confidence" in messages[0]


def test_stale_label_entry(tmp_path):
    root = build_repo(tmp_path, evals="labels_stale_key")
    report = run(root)
    assert_problem(report, "unknown_item_in_labels", "eval_labels.yml (renamed_away)")


def test_labels_rejected_in_frontmatter(tmp_path):
    root = build_repo(tmp_path, evals="labels_in_frontmatter")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "in_frontmatter/judge.md")


def test_eval_labels_file_needs_slug_mapping(tmp_path):
    root = build_repo(tmp_path, evals="eval_labels_bad_shape")
    report = run(root)
    assert_problem(report, "invalid_labels_file", "eval_labels.yml")


def test_label_entry_must_be_mapping(tmp_path):
    root = build_repo(tmp_path, evals="labels_entry_not_mapping")
    report = run(root)
    assert_problem(report, "invalid_label_shape", "eval_labels.yml (entry_not_mapping)")


def test_real_repo_labels_every_published_item():
    report = run(REPO_ROOT)
    label_codes = ("missing_labels", "unknown_item_in_labels", "invalid_labels_file")
    label_problems = [p.render() for p in report.problems if p.code in label_codes]
    assert label_problems == []

    for content_type in CONTENT_TYPES:
        labels_path = REPO_ROOT / content_type.directory / content_type.labels_filename
        assert labels_path.is_file(), labels_path


def test_label_vocabulary_must_keep_confidence_bands(tmp_path):
    root = build_repo(tmp_path)
    labels_path = root / "evals" / "_schemas" / "content" / "labels.yml"
    text = labels_path.read_text()
    labels_path.write_text(text.replace("      pending_validation:", "      not_validated:"))
    report = run(root)
    assert_problem(report, "invalid_label_vocabulary", "labels.yml")


def test_judge_config_schemas_match():
    """judge.md and applicability.md copy the same judge_config/validation_stats contract."""
    schemas_dir = REPO_ROOT / "evals" / "_schemas" / "content"
    judge_schema = json.loads((schemas_dir / "frontmatter.schema.json").read_text())
    applicability_schema = json.loads((schemas_dir / "applicability_frontmatter.schema.json").read_text())

    for key in ("judge_config", "validation_stats"):
        assert judge_schema["properties"][key] == applicability_schema["properties"][key], key
    assert judge_schema["$defs"] == applicability_schema["$defs"]
    assert judge_schema["dependentRequired"] == applicability_schema["dependentRequired"]


def test_judge_tools_need_steps(tmp_path):
    root = build_repo(tmp_path, evals="valid")
    judge = root / "evals" / "valid_case" / "judge.md"
    judge.write_text(judge.read_text().replace("status: proposed\n", "status: proposed\ntools:\n  - server: career_pathways\n    allow: [lookup_occupation]\n"))
    assert_problem(run(root), "prompt_tools_need_steps", "valid_case/judge.md")


def test_gate_tools_need_steps(tmp_path):
    root = build_repo(tmp_path, evals="valid")
    (root / "evals" / "valid_case" / "applicability.md").write_text(
        "---\ntools:\n  - server: career_pathways\n    allow: [lookup_occupation]\n---\nDoes it apply?\n\n{{transcript}}\n"
    )
    assert_problem(run(root), "prompt_tools_need_steps", "valid_case/applicability.md")


def test_an_output_schema_needs_steps(tmp_path):
    root = build_repo(tmp_path, evals="valid")
    (root / "evals" / "valid_case" / "output.schema.json").write_text('{"type": "object"}')
    assert_problem(run(root), "output_schema_needs_steps", "valid_case/output.schema.json")


def test_tool_servers_vocabulary_needs_tools(tmp_path):
    root = build_repo(tmp_path)
    (root / "evals" / "_schemas" / "content" / "tool_servers.yml").write_text(
        "servers:\n  empty_server:\n    description: Offers nothing.\n    tools: {}\n"
    )
    report = run(root)
    assert_problem(report, "invalid_tool_servers", "tool_servers.yml")


def test_tool_servers_default_url_must_be_https(tmp_path):
    root = build_repo(tmp_path)
    (root / "evals" / "_schemas" / "content" / "tool_servers.yml").write_text(
        "servers:\n  plain_http:\n    description: Insecure.\n"
        "    default_url: http://mcp.example.org/\n    tools:\n      lookup: Looks things up.\n"
    )
    report = run(root)
    assert_problem(report, "invalid_tool_servers", "tool_servers.yml")


def test_research_sources_need_studies(tmp_path):
    root = build_repo(tmp_path)
    (root / "evals" / "_schemas" / "content" / "research_sources.yml").write_text(
        "sources:\n  empty_source:\n    heading: Empty\n    note: No studies.\n    studies: []\n"
    )
    report = run(root)
    assert_problem(report, "invalid_research_sources", "research_sources.yml")


def test_research_sources_href_must_be_https(tmp_path):
    root = build_repo(tmp_path)
    (root / "evals" / "_schemas" / "content" / "research_sources.yml").write_text(
        "sources:\n  plain_http:\n    heading: Insecure\n    note: Bad link.\n"
        "    studies:\n      - title: A study\n        href: http://example.org/study\n"
    )
    report = run(root)
    assert_problem(report, "invalid_research_sources", "research_sources.yml")


def test_unknown_research_grounding(tmp_path):
    root = build_repo(tmp_path, evals="valid")
    judge = root / "evals" / "valid_case" / "judge.md"
    text = judge.read_text(encoding="utf-8")
    text = text.replace("status: proposed\n", "status: proposed\nresearch_grounding: made_up_source\n")
    judge.write_text(text, encoding="utf-8")
    report = run(root)
    assert_problem(report, "unknown_research_source", "valid_case/judge.md")


def test_research_grounding_rejects_validation_stats(tmp_path):
    root = build_repo(tmp_path, evals="valid")
    (root / "evals" / "_schemas" / "content" / "research_sources.yml").write_text(
        "sources:\n  partner:\n    heading: Studies\n    note: Partner research.\n"
        "    studies:\n      - title: A study\n        href: https://example.org/study\n"
    )
    judge = root / "evals" / "valid_case" / "judge.md"
    text = judge.read_text(encoding="utf-8")
    text = text.replace(
        "status: proposed\n",
        "status: proposed\nresearch_grounding: partner\n"
        "judge_config:\n  type: single\n  model: anthropic/claude-opus-5-5\n"
        "validation_stats:\n  cohens_kappa: 0.8\n  ci_low: 0.5\n  ci_high: 1.0\n",
    )
    judge.write_text(text, encoding="utf-8")
    report = run(root)
    assert_problem(report, "research_grounding_with_validation_stats", "valid_case/judge.md")


def test_valid_persona_case_passes(tmp_path):
    root = build_repo(tmp_path, personas="valid")
    report = run(root)
    assert report.ok, [p.render() for p in report.problems]


def test_persona_missing_main_file(tmp_path):
    root = build_repo(tmp_path, personas="missing_persona")
    report = run(root)
    assert_problem(report, "missing_main_file", "no_persona")


def test_valid_persona_labels_pass(tmp_path):
    root = build_repo(tmp_path, personas="valid_labels")
    report = run(root)
    assert report.ok, [p.render() for p in report.problems]


def test_published_persona_requires_labels(tmp_path):
    root = build_repo(tmp_path, personas="labels_missing")
    report = run(root)
    assert_problem(report, "missing_labels", "no_labels/persona.md")


def test_persona_unknown_label_value(tmp_path):
    root = build_repo(tmp_path, personas="labels_unknown_value")
    report = run(root)
    assert_problem(report, "unknown_label_value", "persona_labels.yml (unknown_value)")


def test_persona_stale_label_entry(tmp_path):
    root = build_repo(tmp_path, personas="labels_stale_key")
    report = run(root)
    assert_problem(report, "unknown_item_in_labels", "persona_labels.yml (renamed_away)")


def test_persona_labels_rejected_in_frontmatter(tmp_path):
    root = build_repo(tmp_path, personas="labels_in_frontmatter")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "in_frontmatter/persona.md")


def test_valid_persona_realism_passes(tmp_path):
    root = build_repo(tmp_path, personas="valid_realism")
    report = run(root)
    assert report.ok, [p.render() for p in report.problems]


def test_realism_must_match_validation_stats(tmp_path):
    root = build_repo(tmp_path, personas="realism_mismatch")
    report = run(root)
    assert_problem(report, "realism_mismatch", "persona_labels.yml (realism_off)")
    messages = [p.message for p in report.problems if p.code == "realism_mismatch"]
    assert "'solo_validated_low'" in messages[0]


def test_valid_batch_realism_passes(tmp_path):
    root = build_repo(tmp_path, personas="valid_batch_realism")
    report = run(root)
    assert report.ok, [p.render() for p in report.problems]


def test_batch_realism_requires_batch_name(tmp_path):
    root = build_repo(tmp_path, personas="realism_batch_without_name")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "unnamed_batch/persona.md")


def test_realism_stats_bad_interval(tmp_path):
    root = build_repo(tmp_path, personas="realism_bad_interval")
    report = run(root)
    assert_problem(report, "invalid_validation_stats_interval", "bad_interval/persona.md")


def test_realism_stats_require_persona_config(tmp_path):
    root = build_repo(tmp_path, personas="realism_stats_without_config")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "stats_only/persona.md")


@pytest.mark.parametrize(
    ("stats", "expected"),
    [
        (None, "pending_validation"),
        ({"method": "solo", "ci_low": 0.4, "ci_high": 0.6}, "pending_validation"),
        ({"realism_score": 0.5, "ci_low": 0.4, "ci_high": 0.6}, "pending_validation"),
        ({"method": "solo", "realism_score": 0.5, "ci_low": 0.4, "ci_high": 0.6}, "solo_validated_high"),
        ({"method": "solo", "realism_score": 0.45, "ci_low": 0.4, "ci_high": 0.5}, "solo_validated_high"),
        ({"method": "solo", "realism_score": 0.55, "ci_low": 0.5, "ci_high": 0.6}, "solo_validated_high"),
        ({"method": "solo", "realism_score": 0.4499, "ci_low": 0.4, "ci_high": 0.5}, "solo_validated_medium"),
        ({"method": "solo", "realism_score": 0.35, "ci_low": 0.3, "ci_high": 0.4}, "solo_validated_medium"),
        ({"method": "solo", "realism_score": 0.65, "ci_low": 0.6, "ci_high": 0.7}, "solo_validated_medium"),
        ({"method": "solo", "realism_score": 0.3499, "ci_low": 0.3, "ci_high": 0.4}, "solo_validated_low"),
        ({"method": "solo", "realism_score": 0.0, "ci_low": 0.0, "ci_high": 0.1}, "solo_validated_low"),
        ({"method": "solo", "realism_score": 1.0, "ci_low": 0.9, "ci_high": 1.0}, "solo_validated_low"),
        ({"method": "batch", "realism_score": 0.52, "ci_low": 0.43, "ci_high": 0.6}, "batch_validated_high"),
        ({"method": "batch", "realism_score": 0.552, "ci_low": 0.49, "ci_high": 0.61}, "batch_validated_medium"),
        ({"method": "batch", "realism_score": 0.2, "ci_low": 0.1, "ci_high": 0.3}, "batch_validated_low"),
    ],
)
def test_realism_band_boundaries(stats, expected):
    assert realism_band(stats) == expected


def test_persona_label_vocabulary_must_keep_realism_bands(tmp_path):
    root = build_repo(tmp_path)
    labels_path = root / "personas" / "_schemas" / "content" / "labels.yml"
    text = labels_path.read_text()
    labels_path.write_text(text.replace("      pending_validation:", "      not_validated:"))
    report = run(root)
    assert_problem(report, "invalid_label_vocabulary", "personas/_schemas/content/labels.yml")


def load_content_categories(directory: str) -> dict:
    labels_path = REPO_ROOT / directory / "_schemas" / "content" / "labels.yml"
    vocabulary = yaml.safe_load(labels_path.read_text())
    return vocabulary["dimensions"]["content_category"]


@pytest.mark.parametrize("directory", ["goals"])
def test_content_category_matches_evals(directory):
    """Goals reuse the eval content_category values so goals can be matched to evals.

    Only the values must match; each type describes the dimension in its own words.
    """
    categories = load_content_categories(directory)
    eval_categories = load_content_categories("evals")
    assert categories["values"] == eval_categories["values"]
    assert categories["multiple"] == eval_categories["multiple"]


def test_persona_config_schema_matches_judge_config():
    """persona_config copies the eval schema's model and effort definitions."""
    eval_schema_path = REPO_ROOT / "evals" / "_schemas" / "content" / "frontmatter.schema.json"
    persona_schema_path = REPO_ROOT / "personas" / "_schemas" / "content" / "frontmatter.schema.json"
    eval_defs = json.loads(eval_schema_path.read_text())["$defs"]
    persona_defs = json.loads(persona_schema_path.read_text())["$defs"]

    for key in ("model", "effort"):
        assert persona_defs[key] == eval_defs[key], key


def test_valid_goal_case_passes(tmp_path):
    root = build_repo(tmp_path, goals="valid")
    report = run(root)
    assert report.ok, [p.render() for p in report.problems]


def test_goal_duplicate_id(tmp_path):
    root = build_repo(tmp_path, goals="duplicate_id")
    report = run(root)
    assert_problem(report, "duplicate_id", "two")


def test_valid_goal_labels_pass(tmp_path):
    root = build_repo(tmp_path, goals="valid_labels")
    report = run(root)
    assert report.ok, [p.render() for p in report.problems]


def test_published_goal_requires_labels(tmp_path):
    root = build_repo(tmp_path, goals="labels_missing")
    report = run(root)
    assert_problem(report, "missing_labels", "no_labels/goal.md")


def test_goal_unknown_label_value(tmp_path):
    root = build_repo(tmp_path, goals="labels_unknown_value")
    report = run(root)
    assert_problem(report, "unknown_label_value", "goal_labels.yml (unknown_value)")


def test_goal_stale_label_entry(tmp_path):
    root = build_repo(tmp_path, goals="labels_stale_key")
    report = run(root)
    assert_problem(report, "unknown_item_in_labels", "goal_labels.yml (renamed_away)")


def test_goal_labels_rejected_in_frontmatter(tmp_path):
    root = build_repo(tmp_path, goals="labels_in_frontmatter")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "in_frontmatter/goal.md")


# ── Candidates ─────────────────────────────────────────────────────────────────


def write_theme_vocabulary(root: Path, values: dict) -> None:
    path = root / "candidates" / "evals" / "_schemas" / "content" / "labels.yml"
    vocabulary = {"dimensions": {"theme": {"description": "Themes.", "multiple": True, "values": values}}}
    path.write_text(yaml.safe_dump(vocabulary), encoding="utf-8")


def test_valid_candidates_pass(tmp_path):
    root = build_repo(tmp_path, candidates="valid")
    report = run(root)
    assert report.ok, [p.render() for p in report.problems]


def test_candidate_unknown_theme(tmp_path):
    root = build_repo(tmp_path, candidates="unknown_theme")
    report = run(root)
    assert_problem(report, "unknown_label_value", "candidates/evals/eval_labels.yml (made_up_theme)")


def test_candidate_empty_theme_list(tmp_path):
    root = build_repo(tmp_path, candidates="empty_theme_list")
    report = run(root)
    assert_problem(report, "invalid_label_shape", "candidates/evals/eval_labels.yml (no_themes)")


def test_candidate_eval_requires_themes(tmp_path):
    root = build_repo(tmp_path, candidates="missing_themes")
    report = run(root)
    assert_problem(report, "missing_labels", "candidates/evals/unthemed/eval.md")


def test_candidate_rejects_judge_config(tmp_path):
    root = build_repo(tmp_path, candidates="forbidden_key")
    report = run(root)
    assert_problem(report, "frontmatter_schema_error", "candidates/evals/has_judge_config/eval.md")


def test_candidate_needs_a_real_uuid(tmp_path):
    root = build_repo(tmp_path, candidates="bad_id")
    report = run(root)
    assert_problem(report, "invalid_id", "candidates/evals/placeholder_id/eval.md")


def test_candidate_persona_cannot_carry_realism(tmp_path):
    root = build_repo(tmp_path, candidates="persona_realism")
    report = run(root)
    assert_problem(report, "unknown_label_dimension", "candidates/personas/persona_labels.yml (with_realism)")


def test_candidate_empty_body(tmp_path):
    root = build_repo(tmp_path, candidates="empty_body")
    report = run(root)
    assert_problem(report, "empty_body", "candidates/personas/no_body/persona.md")


def test_candidate_stale_label_entry(tmp_path):
    root = build_repo(tmp_path, candidates="stale_label_entry")
    report = run(root)
    assert_problem(report, "unknown_item_in_labels", "candidates/personas/persona_labels.yml (renamed_away)")


def test_candidate_duplicate_name(tmp_path):
    root = build_repo(tmp_path, candidates="duplicate_name")
    report = run(root)
    assert_problem(report, "duplicate_name", "candidates/goals/two/goal.md")


def test_candidate_duplicate_id(tmp_path):
    root = build_repo(tmp_path, candidates="duplicate_id")
    report = run(root)
    assert_problem(report, "duplicate_id", "candidates/goals/second/goal.md")


def test_missing_candidates_directory(tmp_path):
    root = build_repo(tmp_path)
    shutil.rmtree(root / "candidates" / "goals")
    report = run(root)
    assert_problem(report, "missing_content_directory", "candidates/goals")


def test_theme_value_may_be_a_plain_description(tmp_path):
    root = build_repo(tmp_path, candidates="valid")
    write_theme_vocabulary(root, {"local": "Grounds advice in location.", "clarify": "Asks clarifying questions."})
    report = run(root)
    assert report.ok, [p.render() for p in report.problems]


def test_theme_value_mapping_needs_a_label(tmp_path):
    root = build_repo(tmp_path)
    write_theme_vocabulary(root, {"clarify": {"description": "Asks clarifying questions."}})
    report = run(root)
    assert_problem(report, "invalid_label_vocabulary", "candidates/evals/_schemas/content/labels.yml")


def test_theme_value_mapping_rejects_unknown_keys(tmp_path):
    root = build_repo(tmp_path)
    write_theme_vocabulary(root, {"clarify": {"label": "Clarify", "description": "Asks.", "color": "red"}})
    report = run(root)
    assert_problem(report, "invalid_label_vocabulary", "candidates/evals/_schemas/content/labels.yml")


def test_main_exit_code_on_valid(tmp_path, capsys):
    root = build_repo(tmp_path)
    exit_code = main(["validate_content.py", str(root)])
    output = capsys.readouterr().out
    assert exit_code == 0
    assert "Content validation passed" in output
