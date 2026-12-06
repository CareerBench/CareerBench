"""Tests for DAG evals: eval.yml, the files its steps name, the step graph and golden cases.

Each test starts from the valid fixture tests/fixtures/evals/valid_dag/ and breaks one thing in
the throwaway copy, so it trips exactly the rule it targets.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from test_validate_content import REPO_ROOT, assert_problem, build_repo
from validate_content import run

CASE = "dag_case"


def dag_repo(tmp_path: Path) -> tuple[Path, Path]:
    root = build_repo(tmp_path, evals="valid_dag")
    return root, root / "evals" / CASE


def edit_spec(folder: Path, change) -> None:
    path = folder / "eval.yml"
    spec = yaml.safe_load(path.read_text())
    change(spec)
    path.write_text(yaml.safe_dump(spec, sort_keys=False))


def test_valid_dag_passes(tmp_path):
    root, _ = dag_repo(tmp_path)
    report = run(root)
    assert report.ok, [p.render() for p in report.problems]


def test_a_labelled_dag_eval_passes(tmp_path):
    """An eval.yml with an entry in eval_labels.yml gets the same label checks as a judge.md eval."""
    root, _folder = dag_repo(tmp_path)
    (root / "evals" / "eval_labels.yml").write_text(
        "evals:\n  dag_case:\n    content_category: [resume, job_search]\n    skill_area: domain_guidance\n"
    )
    report = run(root)
    assert report.ok, [p.render() for p in report.problems]


def test_eval_yml_and_judge_md_together(tmp_path):
    root, folder = dag_repo(tmp_path)
    (folder / "judge.md").write_text("---\nid: placeholder-uuidv4\n---\nbody {{transcript}}\n")
    assert_problem(run(root), "dag_main_file_conflict", CASE)


def test_spec_is_checked_against_the_schema(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["score"].pop("output"))
    assert_problem(run(root), "eval_schema_error", f"{CASE}/eval.yml")


def test_a_python_step_may_not_name_a_prompt(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["score"].update(prompt="prompts/extract.md"))
    assert_problem(run(root), "eval_schema_error", f"{CASE}/eval.yml")


def test_unknown_needs(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["score"].update(needs=["classify", "missing"]))
    assert_problem(run(root), "unknown_step_needs", f"{CASE}/eval.yml")


def test_cycle(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["extract"].update(needs=["score"]))
    assert_problem(run(root), "step_cycle", f"{CASE}/eval.yml")


def test_a_reference_must_be_an_ancestor(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["classify"]["input"].update(extra="steps.score.output.rule"))
    assert_problem(run(root), "reference_not_ancestor", f"{CASE}/eval.yml")


def test_verdict_references_an_unknown_step(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["verdict"].update(passed="steps.decide.output.passed"))
    assert_problem(run(root), "unknown_step_reference", f"{CASE}/eval.yml")


def test_tool_results_need_an_llm_step_allowed_to_call_the_tool(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["score"]["input"].update(lookups="steps.extract.tool_results.eval_recommended_pathways"))
    assert_problem(run(root), "unknown_tool_result", f"{CASE}/eval.yml")


def test_step_tools_use_the_vocabulary(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["extract"]["tools"][0].update(allow=["delete_occupation"]))
    assert_problem(run(root), "unknown_tool", f"{CASE}/eval.yml")


def test_step_tools_name_a_declared_server(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["extract"]["tools"][0].update(server="job_board"))
    assert_problem(run(root), "unknown_tool_server", f"{CASE}/eval.yml")


def test_step_tools_name_a_server_once(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["extract"]["tools"].append(dict(s["steps"]["extract"]["tools"][0])))
    assert_problem(run(root), "duplicate_tool_server", f"{CASE}/eval.yml")


def test_step_tools_without_the_vocabulary_file(tmp_path):
    root, _ = dag_repo(tmp_path)
    (root / "evals" / "_schemas" / "content" / "tool_servers.yml").unlink()
    assert_problem(run(root), "unknown_tool_server", f"{CASE}/eval.yml")


def test_a_tool_step_calls_a_declared_tool(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["pathways"].update(tool="delete_occupation"))
    assert_problem(run(root), "unknown_tool", f"{CASE}/eval.yml")


def test_a_tool_step_names_a_declared_server(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["lookups"].update(server="job_board"))
    assert_problem(run(root), "unknown_tool_server", f"{CASE}/eval.yml")


def test_a_tool_step_takes_arguments_not_a_prompt(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["pathways"].update(prompt="prompts/extract.md"))
    assert_problem(run(root), "eval_schema_error", f"{CASE}/eval.yml")


def test_a_tool_step_needs_an_output_schema(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["pathways"].pop("output"))
    assert_problem(run(root), "eval_schema_error", f"{CASE}/eval.yml")


def test_a_tool_step_argument_must_reference_an_ancestor(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["pathways"]["arguments"].update(current_occupation_codes="steps.classify.output.answers"))
    assert_problem(run(root), "reference_not_ancestor", f"{CASE}/eval.yml")


def test_a_tool_step_argument_that_looks_like_a_reference_must_be_one(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["pathways"]["arguments"].update(current_occupation_codes="steps.extract"))
    assert_problem(run(root), "invalid_tool_argument", f"{CASE}/eval.yml")


def test_a_for_each_list_must_reference_an_ancestor(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["lookups"]["for_each"].update({"in": "steps.score.output.rule"}))
    assert_problem(run(root), "reference_not_ancestor", f"{CASE}/eval.yml")


def test_a_template_reads_the_for_each_item(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["lookups"]["arguments"].update(query="{{other.text}}"))
    assert_problem(run(root), "invalid_tool_argument", f"{CASE}/eval.yml")


def test_templates_need_for_each(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["pathways"]["arguments"].update(query="{{item.text}}"))
    assert_problem(run(root), "invalid_tool_argument", f"{CASE}/eval.yml")


def test_tool_results_of_a_tool_step_name_its_tool(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["score"]["input"].update(pathways="steps.pathways.tool_results.lookup_occupation"))
    assert_problem(run(root), "unknown_tool_result", f"{CASE}/eval.yml")


def test_missing_step_file(tmp_path):
    root, folder = dag_repo(tmp_path)
    (folder / "decisions" / "classify.json").unlink()
    assert_problem(run(root), "missing_step_file", f"{CASE}/eval.yml")


def test_prompt_placeholders_must_be_declared(tmp_path):
    root, folder = dag_repo(tmp_path)
    (folder / "prompts" / "extract.md").write_text("Items: {{input.items}}\n\n{{transcript}}\n")
    assert_problem(run(root), "unknown_prompt_placeholder", "prompts/extract.md")


def test_decision_file_is_checked_against_its_schema(tmp_path):
    root, folder = dag_repo(tmp_path)
    path = folder / "decisions" / "classify.json"
    decision = json.loads(path.read_text())
    decision["questions"]["for_each"]["question"]["type"] = "yes_no"
    path.write_text(json.dumps(decision))
    assert_problem(run(root), "invalid_decision", "decisions/classify.json")


def test_a_choice_question_needs_criteria(tmp_path):
    root, folder = dag_repo(tmp_path)
    path = folder / "decisions" / "classify.json"
    decision = json.loads(path.read_text())
    decision["questions"]["for_each"]["question"]["type"] = "choice"
    path.write_text(json.dumps(decision))
    assert_problem(run(root), "invalid_decision", "decisions/classify.json")


def test_decision_loops_over_a_declared_input(tmp_path):
    root, folder = dag_repo(tmp_path)
    path = folder / "decisions" / "classify.json"
    decision = json.loads(path.read_text())
    decision["questions"]["for_each"]["in"] = "input.things"
    path.write_text(json.dumps(decision))
    assert_problem(run(root), "unknown_decision_input", "decisions/classify.json")


def test_decision_placeholders_must_be_known(tmp_path):
    root, folder = dag_repo(tmp_path)
    path = folder / "decisions" / "classify.json"
    decision = json.loads(path.read_text())
    decision["questions"]["for_each"]["question"]["instructions"] = "Item {{thing.text}} is relevant."
    path.write_text(json.dumps(decision))
    assert_problem(run(root), "unknown_decision_placeholder", "decisions/classify.json")


def test_python_steps_import_the_standard_library_only(tmp_path):
    root, folder = dag_repo(tmp_path)
    path = folder / "functions" / "score.py"
    path.write_text("import requests\n" + path.read_text())
    assert_problem(run(root), "non_stdlib_import", "functions/score.py")


def test_python_step_function_must_exist(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s["steps"]["score"].update(function="functions/score.py:grade"))
    assert_problem(run(root), "missing_step_function", "functions/score.py")


def test_python_syntax_error(tmp_path):
    root, folder = dag_repo(tmp_path)
    (folder / "functions" / "score.py").write_text("def score(input:\n")
    assert_problem(run(root), "python_syntax_error", "functions/score.py")


def test_llm_output_schemas_may_not_use_type_lists(tmp_path):
    root, folder = dag_repo(tmp_path)
    path = folder / "output_schemas" / "extract.json"
    path.write_text(json.dumps({"type": "object", "properties": {"note": {"type": ["string", "null"]}}}))
    assert_problem(run(root), "nullable_type_list", "output_schemas/extract.json")


def test_output_schema_must_be_a_valid_schema(tmp_path):
    root, folder = dag_repo(tmp_path)
    (folder / "output_schemas" / "score.json").write_text(json.dumps({"type": "nonsense"}))
    assert_problem(run(root), "invalid_schema", "output_schemas/score.json")


def test_golden_case_failure(tmp_path):
    root, folder = dag_repo(tmp_path)
    path = folder / "tests" / "score.yml"
    path.write_text(yaml.safe_dump({"cases": [{"name": "wrong", "input": {"answers": {}}, "expected": {"passed": True}}]}))
    assert_problem(run(root), "golden_test_failed", "tests/score.yml")


def test_golden_cases_only_for_python_steps(tmp_path):
    root, folder = dag_repo(tmp_path)
    (folder / "tests" / "classify.yml").write_text(yaml.safe_dump({"cases": [{"input": {}, "expected": {}}]}))
    assert_problem(run(root), "golden_tests_unknown_step", "tests/classify.yml")


def test_published_dag_needs_labels(tmp_path):
    root, folder = dag_repo(tmp_path)
    edit_spec(folder, lambda s: s.update(status="published", id="0b6a4f4e-3f4e-4d2a-9a51-5d6f7b7e8a90"))
    assert_problem(run(root), "missing_labels", f"{CASE}/eval.yml")


def test_eval_dag_schema_copies_the_judge_contract():
    """eval.yml takes judge_config and validation_stats exactly as judge.md's frontmatter does."""
    schemas_dir = REPO_ROOT / "evals" / "_schemas" / "content"
    judge = json.loads((schemas_dir / "frontmatter.schema.json").read_text())
    dag = json.loads((schemas_dir / "eval_dag.schema.json").read_text())
    for key in ("id", "name", "description", "status", "judge_config", "validation_stats"):
        assert judge["properties"][key] == dag["properties"][key], key
    for key, value in judge["$defs"].items():
        assert dag["$defs"][key] == value, key
    assert judge["dependentRequired"] == dag["dependentRequired"]
