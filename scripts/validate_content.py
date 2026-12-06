"""PR-time validator for the eval-pipeline content repo.

This repo is "GitHub as the database" for three parallel content types that all
share the same folder-per-item shape (one folder per item, one main markdown
file with YAML frontmatter + a markdown body):

- evals/     judge.md   (+ optional applicability.md)  -- LLM-as-a-judge prompts
- personas/  persona.md                                -- synthetic student personas
- goals/     goal.md                                   -- conversation goals (originally
             derived from Coach activities; other systems may still call these "actions")

The validator is intentionally stricter than any runtime consumer: a consumer
can afford to skip a malformed item, but CI should fail the PR so the author
fixes it before merge.

Design notes for future editors:

- The frontmatter contract for each content type is declared data, not code:
  it lives in ``<type>/_schemas/content/frontmatter.schema.json`` and is loaded
  at runtime. Adding an allowed key is a content-only change, no edit here.
  applicability.md frontmatter is optional and has its own contract in
  ``evals/_schemas/content/applicability_frontmatter.schema.json``.
- Some rules cannot be expressed in JSON Schema and so live in this file:
  the ``id`` format/lifecycle rules (see ``canonicalize_item_id``),
  cross-file uniqueness of ``id`` and ``name`` within a content type,
  ``ci_low <= <score> <= ci_high`` in ``validation_stats`` (the score is
  ``cohens_kappa`` for judges, ``realism_score`` for personas), and a panel
  ``judge_config`` not repeating a model (see ``check_judge_frontmatter``).
  The panel size rule (3 or 5 judges) is in the schema, but is repeated here
  because the schema's error for it is unreadable.
- Labels follow the same declared-data idea as template variables: each content
  type's allowed dimensions and values live in ``<type>/_schemas/content/labels.yml``.
  Each item's labels live in one file per type (``evals/eval_labels.yml``,
  ``personas/persona_labels.yml``, ``goals/goal_labels.yml``), keyed by folder
  slug, rather than in frontmatter, so relabeling never changes an item's folder
  hash (its version). This file checks each entry against the vocabulary (see
  ``check_item_labels``) and flags entries whose folder no longer exists.
  An eval's ``confidence`` band names live in the vocabulary for consumers, but
  the value must not be stored in ``eval_labels.yml`` (consumers compute it from
  ``validation_stats``, or set ``not_applicable`` when ``research_grounding`` is
  set). A persona's ``realism`` is still stored and must match the band from
  ``validation_stats`` (see ``realism_band``).
- Research grounding: ``evals/_schemas/content/research_sources.yml`` names partner
  study packs. An eval with ``research_grounding: <source_id>`` must name a declared
  source and must not also set ``validation_stats`` (see ``check_research_grounding``).
- Frontmatter is split by hand (``split_frontmatter``) instead of with
  ``python-frontmatter`` on purpose. Authors here are mostly non-engineers, and
  the hand-written split gives them specific errors ("not closed with '---'",
  "must be a mapping"). ``python-frontmatter`` treats an unclosed fence as no
  frontmatter and silently drops YAML that isn't a mapping. This validator is
  meant to be stricter than any consumer, so silent leniency is the wrong default.
- Every problem is collected into a ``Report`` and printed at the end, so an
  author sees all mistakes in one pass instead of fixing them one rerun at a time.
- ``candidates/`` holds evals, personas and goals that haven't yet been human
  graded or statistically validated, with the same folder-per-item shape. They
  are candidates for future inclusion in the bench, so they get a lighter check (see ``validate_candidates``): no status, judge or template rules,
  only well-formed files, unique ids and names, and labels from the vocabulary.
  Candidate personas and goals reuse the bench vocabularies minus the derived
  dimension; candidate evals have their own theme vocabulary.

Usage:

    python scripts/validate_content.py [REPO_ROOT]

REPO_ROOT defaults to the current working directory. The process exits non-zero
if at least one problem is found.
"""

from __future__ import annotations

import ast
import json
import re
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

# Names of the two special (non-item) folders present in every content type.
SCHEMAS_DIR = "_schemas"
EXAMPLE_DIR = "_example"

# Inside _schemas/, contracts are grouped by what they govern: content/ holds the
# contracts CI checks about the authored files (frontmatter, template variables),
# output/ holds the JSON the runner/model emits at execution time (evals only).
CONTENT_SCHEMAS_DIR = "content"
OUTPUT_SCHEMAS_DIR = "output"

FRONTMATTER_SCHEMA_FILENAME = "frontmatter.schema.json"
APPLICABILITY_FRONTMATTER_SCHEMA_FILENAME = "applicability_frontmatter.schema.json"
TEMPLATE_VARIABLES_FILENAME = "template_variables.yml"
TOOL_SERVERS_FILENAME = "tool_servers.yml"
RESEARCH_SOURCES_FILENAME = "research_sources.yml"
OUTPUT_SCHEMA_FILENAME = "output.schema.json"
# A DAG eval: eval.yml declares the steps; each step names files in the eval folder.
EVAL_DAG_FILENAME = "eval.yml"
EVAL_DAG_SCHEMA_FILENAME = "eval_dag.schema.json"
DECISION_SCHEMA_FILENAME = "decision.schema.json"
DAG_EXAMPLE_DIR = "dag"  # evals/_example/dag/: the DAG template, next to the classic one
GOLDEN_TESTS_DIR = "tests"
LABELS_FILENAME = "labels.yml"
APPLICABILITY_FILENAME = "applicability.md"

# Only the evals content type owns the template variable vocabulary, and only
# evals and personas carry validation_stats.
EVALS_DIR = "evals"
PERSONAS_DIR = "personas"
GOALS_DIR = "goals"
CANDIDATES_DIR = "candidates"

FRONTMATTER_FENCE = "---"

# The literal id every item ships with while it is still proposed. It is swapped
# for a real UUID at publish time (see canonicalize_item_id).
PLACEHOLDER_ID = "placeholder-uuidv4"
PROPOSED = "proposed"
PUBLISHED = "published"

# Odd so a panel's majority never ties; mirrors the schema's panelJudge.judges rule.
ALLOWED_PANEL_SIZES = (3, 5)

# Confidence band names for the eval vocabulary (consumers compute the band from
# validation_stats; it is not stored in eval_labels.yml). Order is lowest to highest.
CONFIDENCE_DIMENSION = "confidence"
CONFIDENCE_ORDER = ("pending_validation", "directional", "moderate", "not_applicable", "strong")
JUDGE_SCORE_KEY = "cohens_kappa"

# The realism label is derived from a persona's validation_stats. realism_score is
# how often raters pick the synthetic conversation as the real one; at 0.5 they
# can't tell the two apart, so the band is the score's distance from 0.5. The label
# also says how it was measured: on the persona alone ("solo") or as part of a set of
# personas graded together ("batch").
REALISM_DIMENSION = "realism"
REALISM_SCORE_KEY = "realism_score"
REALISM_METHOD_KEY = "method"
REALISM_METHODS = ("batch", "solo")
REALISM_TARGET = 0.5
REALISM_HIGH_MAX_DISTANCE = 0.05
REALISM_MEDIUM_MAX_DISTANCE = 0.15
REALISM_PENDING = "pending_validation"
REALISM_ORDER = (REALISM_PENDING,) + tuple(
    f"{method}_validated_{band}" for method in REALISM_METHODS for band in ("low", "medium", "high")
)

# Label dimensions whose allowed values are the bands this file computes from
# validation_stats, keyed by content directory: (dimension name, allowed bands).
# The vocabulary must list exactly those bands.
DERIVED_DIMENSIONS = {
    EVALS_DIR: (CONFIDENCE_DIMENSION, CONFIDENCE_ORDER),
    PERSONAS_DIR: (REALISM_DIMENSION, REALISM_ORDER),
}
# Derived dimensions that must not appear in the labels assignment file.
# Consumers compute them from validation_stats instead.
UNSTORED_DERIVED_DIMENSIONS = {
    EVALS_DIR: CONFIDENCE_DIMENSION,
}

# Folder slugs and template-variable names are both snake_case.
SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)*$")
# Matches a mustache placeholder and captures the inner name, e.g. "{{transcript}}".
PLACEHOLDER_PATTERN = re.compile(r"\{\{(.*?)\}\}")


@dataclass(frozen=True)
class ContentType:
    """One of the three top-level content directories and how to validate it.

    ``requires_template_variables`` marks the evals type, whose prompt bodies use
    ``{{...}}`` placeholders and which owns an optional applicability.md gate.
    """

    directory: str
    main_filename: str
    # Lives directly in the content directory, outside every item folder, so
    # editing it never changes an item's folder hash.
    labels_filename: str
    requires_template_variables: bool


CONTENT_TYPES = (
    ContentType(
        directory=EVALS_DIR,
        main_filename="judge.md",
        labels_filename="eval_labels.yml",
        requires_template_variables=True,
    ),
    ContentType(
        directory=PERSONAS_DIR,
        main_filename="persona.md",
        labels_filename="persona_labels.yml",
        requires_template_variables=False,
    ),
    ContentType(
        directory=GOALS_DIR,
        main_filename="goal.md",
        labels_filename="goal_labels.yml",
        requires_template_variables=False,
    ),
)


@dataclass(frozen=True)
class CandidateType:
    """One of the three folders under ``candidates/``.

    ``kind`` names the bench content type it mirrors (``evals``, ``personas``,
    ``goals``), which is also the top-level key of its labels file.
    ``labels_required`` marks candidate evals, which need at least a theme.
    """

    kind: str
    main_filename: str
    labels_filename: str
    labels_required: bool

    @property
    def directory(self) -> str:
        return f"{CANDIDATES_DIR}/{self.kind}"


CANDIDATE_TYPES = (
    CandidateType(kind=EVALS_DIR, main_filename="eval.md", labels_filename="eval_labels.yml", labels_required=True),
    CandidateType(
        kind=PERSONAS_DIR, main_filename="persona.md", labels_filename="persona_labels.yml", labels_required=False
    ),
    CandidateType(kind=GOALS_DIR, main_filename="goal.md", labels_filename="goal_labels.yml", labels_required=False),
)

# Keys a vocabulary value may map to when it has a display name as well as a definition.
LABEL_VALUE_KEYS = ("label", "description")


@dataclass(frozen=True)
class LabelDimension:
    """One label dimension from labels.yml, e.g. ``skill_area``.

    ``multiple`` dimensions take a non-empty list of values; the others take one value.
    """

    name: str
    multiple: bool
    values: frozenset[str]


@dataclass(frozen=True)
class ItemLabels:
    """One content type's label vocabulary plus every item's assigned labels.

    ``assignments`` maps a folder slug to that item's raw labels entry; ``rel`` is
    the path of the labels file (e.g. evals/eval_labels.yml), used to point
    problems at the right entry.
    """

    directory: str
    vocabulary: dict[str, LabelDimension]
    assignments: dict[str, object]
    rel: str

    def entry_rel(self, slug: str) -> str:
        return f"{self.rel} ({slug})"


@dataclass
class Problem:
    """A single validation failure, tied to the file that caused it.

    ``code`` is a stable machine-readable identifier (used by the tests);
    ``message`` is the human-readable explanation.
    """

    path: str
    code: str
    message: str

    def render(self) -> str:
        return f"{self.path}: {self.message}"


@dataclass
class Report:
    """Accumulates every problem found during a run so they can be printed together."""

    problems: list[Problem] = field(default_factory=list)

    def add(self, path: str, code: str, message: str) -> None:
        self.problems.append(Problem(path=path, code=code, message=message))

    @property
    def ok(self) -> bool:
        return len(self.problems) == 0

    def has_problem(self, *, code: str, path_fragment: str | None = None) -> bool:
        """Whether a problem with ``code`` exists (optionally under a path substring)."""
        for problem in self.problems:
            if problem.code != code:
                continue
            if path_fragment is not None and path_fragment not in problem.path:
                continue
            return True
        return False


@dataclass
class UniquenessTracker:
    """Remembers the ids and names already claimed within one content type.

    Uniqueness is scoped per content type: an eval and a persona may coincidentally
    share a name, but two evals may not. Names are compared case-insensitively so
    "Resume quality" and "resume quality" are treated as the same name.
    """

    ids_seen: dict[str, str] = field(default_factory=dict)
    names_seen: dict[str, str] = field(default_factory=dict)


def relative_to_root(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def split_frontmatter(text: str, rel: str, report: Report) -> tuple[dict | None, str]:
    """Split a markdown file into its YAML frontmatter mapping and its body.

    Returns ``(frontmatter, body)``. ``frontmatter`` is ``None`` (and a problem is
    recorded) when the frontmatter block is absent, unterminated, invalid YAML, or
    not a mapping. ``body`` is the markdown after the closing fence, stripped.
    """
    stripped = text.lstrip("\ufeff")
    if not stripped.startswith(FRONTMATTER_FENCE):
        report.add(rel, "missing_frontmatter", "missing YAML frontmatter (file must start with '---')")
        return None, stripped.strip()

    lines = stripped.splitlines()
    closing_index = None
    for index in range(1, len(lines)):
        if lines[index].strip() == FRONTMATTER_FENCE:
            closing_index = index
            break
    if closing_index is None:
        report.add(rel, "unclosed_frontmatter", "frontmatter is not closed with '---'")
        return None, ""

    raw_frontmatter = "\n".join(lines[1:closing_index])
    body = "\n".join(lines[closing_index + 1 :]).strip()
    try:
        loaded = yaml.safe_load(raw_frontmatter) or {}
    except yaml.YAMLError as exc:
        report.add(rel, "invalid_frontmatter_yaml", f"invalid frontmatter YAML: {exc}")
        return None, body
    if not isinstance(loaded, dict):
        report.add(rel, "frontmatter_not_mapping", "frontmatter must be a mapping")
        return None, body
    return loaded, body


def load_json_schema(path: Path, rel: str, report: Report) -> Draft202012Validator | None:
    """Parse a JSON Schema file and confirm it is itself a valid schema.

    Returns a ready-to-use validator, or ``None`` (with a problem recorded) if the
    file is not valid JSON or not a valid JSON Schema.
    """
    raw = path.read_text(encoding="utf-8")
    try:
        schema = json.loads(raw)
    except json.JSONDecodeError as exc:
        report.add(rel, "invalid_schema_json", f"invalid JSON: {exc}")
        return None
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        report.add(rel, "invalid_schema", f"invalid JSON Schema: {exc.message}")
        return None
    return Draft202012Validator(schema)


def describe_schema_error_location(error) -> str:
    """Render where in the frontmatter a schema error occurred, e.g. 'status' or '(root)'."""
    if not error.absolute_path:
        return "(root)"
    parts = [str(part) for part in error.absolute_path]
    return ".".join(parts)


def load_template_variables(root: Path, report: Report) -> tuple[set[str], set[str]]:
    """Load the eval template-variable vocabulary.

    Returns ``(allowed_names, required_names)``. ``allowed_names`` is every variable
    a prompt body may reference via ``{{name}}``; ``required_names`` is the subset
    that every prompt body must reference at least once. The file itself is
    validated here so a malformed vocabulary fails CI.
    """
    path = root / EVALS_DIR / SCHEMAS_DIR / CONTENT_SCHEMAS_DIR / TEMPLATE_VARIABLES_FILENAME
    rel = relative_to_root(path, root)
    if not path.is_file():
        report.add(rel, "missing_template_variables", f"expected {TEMPLATE_VARIABLES_FILENAME}")
        return set(), set()

    text = path.read_text(encoding="utf-8")
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        report.add(rel, "invalid_template_variables_yaml", f"invalid YAML: {exc}")
        return set(), set()

    if not isinstance(loaded, dict):
        report.add(rel, "template_variables_not_mapping", "top-level YAML must be a mapping")
        return set(), set()

    variables = loaded.get("variables")
    if not isinstance(variables, dict):
        report.add(rel, "template_variables_missing_variables", "'variables' must be a mapping")
        return set(), set()

    allowed: set[str] = set()
    required: set[str] = set()
    for name, spec in variables.items():
        if not isinstance(name, str) or not SLUG_PATTERN.match(name):
            report.add(rel, "invalid_variable_name", f"variable name {name!r} must be snake_case")
            continue
        allowed.add(name)
        if validate_variable_spec(spec, name, rel, report):
            required.add(name)
    return allowed, required


def validate_variable_spec(spec: object, name: str, rel: str, report: Report) -> bool:
    """Validate one variable's spec (mapping with a description and a boolean 'required').

    Returns whether the variable is marked required. Records a problem for each
    malformed field.
    """
    if not isinstance(spec, dict):
        report.add(rel, "invalid_variable_spec", f"variable {name!r} must map to a mapping")
        return False

    description = spec.get("description")
    if not isinstance(description, str) or not description.strip():
        report.add(rel, "blank_variable_description", f"variable {name!r} needs a non-empty description")

    required = spec.get("required")
    if not isinstance(required, bool):
        report.add(rel, "invalid_variable_required", f"variable {name!r} 'required' must be a boolean")
        return False
    return required


def load_tool_servers(root: Path, report: Report) -> dict[str, frozenset[str]]:
    """Load the tool-server vocabulary: each server name mapped to the tools it offers.

    The file is optional: a repo whose evals call no tools need not ship it, and
    then no server is known. When present it is validated here so a malformed
    vocabulary fails CI. Malformed servers are left out of the result.
    """
    path = root / EVALS_DIR / SCHEMAS_DIR / CONTENT_SCHEMAS_DIR / TOOL_SERVERS_FILENAME
    if not path.is_file():
        return {}
    rel = relative_to_root(path, root)
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        report.add(rel, "invalid_tool_servers_yaml", f"invalid YAML: {exc}")
        return {}
    servers = loaded.get("servers") if isinstance(loaded, dict) else None
    if not isinstance(servers, dict):
        report.add(rel, "invalid_tool_servers", "top-level 'servers' must be a mapping")
        return {}

    known: dict[str, frozenset[str]] = {}
    for name, spec in servers.items():
        if not isinstance(name, str) or not SLUG_PATTERN.match(name):
            report.add(rel, "invalid_tool_servers", f"server name {name!r} must be snake_case")
            continue
        if not isinstance(spec, dict):
            report.add(rel, "invalid_tool_servers", f"server {name!r} must map to a mapping")
            continue
        description = spec.get("description")
        if not isinstance(description, str) or not description.strip():
            report.add(rel, "invalid_tool_servers", f"server {name!r} needs a non-empty description")
        default_url = spec.get("default_url")
        if default_url is not None and not (isinstance(default_url, str) and default_url.startswith("https://")):
            report.add(rel, "invalid_tool_servers", f"server {name!r}: default_url must be an https:// URL")
        tools = spec.get("tools")
        if not isinstance(tools, dict) or not tools:
            report.add(rel, "invalid_tool_servers", f"server {name!r} needs a non-empty 'tools' mapping")
            continue
        for tool, tool_description in tools.items():
            if not isinstance(tool_description, str) or not tool_description.strip():
                report.add(rel, "invalid_tool_servers", f"tool {name}.{tool} needs a non-empty description")
        known[name] = frozenset(str(tool) for tool in tools)
    return known


def check_tool_references(frontmatter: dict, tool_servers: dict[str, frozenset[str]], rel: str, report: Report) -> None:
    """Require every ``tools`` entry to name a declared server, once, and allow only tools it offers.

    Malformed entries (not a list, missing keys) are left to the frontmatter schema.
    """
    entries = frontmatter.get("tools")
    if not isinstance(entries, list):
        return
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("server"), str):
            continue
        server = entry["server"]
        if server in seen:
            report.add(rel, "duplicate_tool_server", f"server {server!r} is listed more than once under tools")
            continue
        seen.add(server)
        if server not in tool_servers:
            known_text = ", ".join(sorted(tool_servers)) or "(none)"
            report.add(
                rel,
                "unknown_tool_server",
                f"unknown tool server {server!r}; declare it in {TOOL_SERVERS_FILENAME} (known: {known_text})",
            )
            continue
        allow = entry.get("allow")
        if not isinstance(allow, list):
            continue
        for tool in allow:
            if isinstance(tool, str) and tool not in tool_servers[server]:
                offered = ", ".join(sorted(tool_servers[server]))
                report.add(rel, "unknown_tool", f"server {server!r} has no tool {tool!r}; it offers: {offered}")


def load_research_sources(root: Path, report: Report) -> frozenset[str]:
    """Load the research-source vocabulary: source ids that evals may name in ``research_grounding``.

    The file is optional: a repo with no research-grounded evals need not ship it.
    When present it is validated here so a malformed vocabulary fails CI. Malformed
    sources are left out of the result.
    """
    path = root / EVALS_DIR / SCHEMAS_DIR / CONTENT_SCHEMAS_DIR / RESEARCH_SOURCES_FILENAME
    if not path.is_file():
        return frozenset()
    rel = relative_to_root(path, root)
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        report.add(rel, "invalid_research_sources_yaml", f"invalid YAML: {exc}")
        return frozenset()
    sources = loaded.get("sources") if isinstance(loaded, dict) else None
    if not isinstance(sources, dict):
        report.add(rel, "invalid_research_sources", "top-level 'sources' must be a mapping")
        return frozenset()

    known: set[str] = set()
    for name, spec in sources.items():
        if not isinstance(name, str) or not SLUG_PATTERN.match(name):
            report.add(rel, "invalid_research_sources", f"source name {name!r} must be snake_case")
            continue
        if not isinstance(spec, dict):
            report.add(rel, "invalid_research_sources", f"source {name!r} must map to a mapping")
            continue
        heading = spec.get("heading")
        if not isinstance(heading, str) or not heading.strip():
            report.add(rel, "invalid_research_sources", f"source {name!r} needs a non-empty heading")
        note = spec.get("note")
        if not isinstance(note, str) or not note.strip():
            report.add(rel, "invalid_research_sources", f"source {name!r} needs a non-empty note")
        studies = spec.get("studies")
        if not isinstance(studies, list) or not studies:
            report.add(rel, "invalid_research_sources", f"source {name!r} needs a non-empty studies list")
            continue
        studies_ok = True
        for index, study in enumerate(studies):
            if not isinstance(study, dict):
                report.add(rel, "invalid_research_sources", f"source {name!r} study {index} must be a mapping")
                studies_ok = False
                continue
            title = study.get("title")
            if not isinstance(title, str) or not title.strip():
                report.add(rel, "invalid_research_sources", f"source {name!r} study {index} needs a non-empty title")
                studies_ok = False
            subtitle = study.get("subtitle")
            if subtitle is not None and not isinstance(subtitle, str):
                report.add(rel, "invalid_research_sources", f"source {name!r} study {index}: subtitle must be a string")
                studies_ok = False
            href = study.get("href")
            if not isinstance(href, str) or not href.startswith("https://"):
                report.add(
                    rel,
                    "invalid_research_sources",
                    f"source {name!r} study {index}: href must be an https:// URL",
                )
                studies_ok = False
        if studies_ok and isinstance(heading, str) and heading.strip() and isinstance(note, str) and note.strip():
            known.add(name)
    return frozenset(known)


def check_research_grounding(frontmatter: dict, research_sources: frozenset[str], rel: str, report: Report) -> None:
    """Require ``research_grounding`` to name a declared source, and not sit with ``validation_stats``.

    A missing or blank value is left to the schema. An unknown name fails here so the
    error names the known sources.
    """
    source = frontmatter.get("research_grounding")
    if source is None:
        return
    if not isinstance(source, str):
        return
    if "validation_stats" in frontmatter:
        report.add(
            rel,
            "research_grounding_with_validation_stats",
            "research_grounding and validation_stats can't both be set; "
            "research grounding replaces kappa validation",
        )
    if source not in research_sources:
        known_text = ", ".join(sorted(research_sources)) or "(none)"
        report.add(
            rel,
            "unknown_research_source",
            f"unknown research source {source!r}; declare it in {RESEARCH_SOURCES_FILENAME} "
            f"(known: {known_text})",
        )


def find_type_lists(schema: object, path: str = "") -> list[str]:
    """Locations that write a nullable field as ``type: [x, "null"]``; the format asks for ``anyOf``."""
    found = []
    if isinstance(schema, dict):
        if isinstance(schema.get("type"), list):
            found.append(path or "(root)")
        for key, value in schema.items():
            found += find_type_lists(value, f"{path}.{key}" if path else key)
    elif isinstance(schema, list):
        for index, value in enumerate(schema):
            found += find_type_lists(value, f"{path}[{index}]")
    return found


def check_no_prompt_tools(frontmatter: dict, rel: str, report: Report) -> None:
    """A judge.md or applicability.md prompt returns a verdict only; calling tools takes an llm step."""
    if "tools" in frontmatter:
        report.add(rel, "prompt_tools_need_steps", f"only llm steps in an {EVAL_DAG_FILENAME} can call tools; declare this eval as steps")


def check_no_output_schema(folder: Path, root: Path, report: Report) -> None:
    """A judge.md eval returns passed and reasoning; an output schema belongs to a step of an eval.yml."""
    schema_path = folder / OUTPUT_SCHEMA_FILENAME
    if schema_path.is_file():
        report.add(
            relative_to_root(schema_path, root),
            "output_schema_needs_steps",
            f"a judge.md eval returns passed and reasoning; for an output schema, declare the eval as steps in {EVAL_DAG_FILENAME}",
        )


def load_label_vocabulary(root: Path, content_type: ContentType, report: Report) -> dict[str, LabelDimension]:
    """Load one content type's label vocabulary from labels.yml, keyed by dimension name.

    The file itself is validated here so a malformed vocabulary fails CI. Malformed
    dimensions are left out of the result.
    """
    path = root / content_type.directory / SCHEMAS_DIR / CONTENT_SCHEMAS_DIR / LABELS_FILENAME
    vocabulary = read_label_vocabulary(path, root, report)

    derived = DERIVED_DIMENSIONS.get(content_type.directory)
    if derived is not None:
        rel = relative_to_root(path, root)
        dimension_name, bands = derived
        check_derived_vocabulary(vocabulary, dimension_name, bands, rel, report)
    return vocabulary


def read_label_vocabulary(path: Path, root: Path, report: Report) -> dict[str, LabelDimension]:
    """Parse and check one labels.yml vocabulary file, keyed by dimension name."""
    rel = relative_to_root(path, root)
    if not path.is_file():
        report.add(rel, "invalid_label_vocabulary", f"expected {LABELS_FILENAME}")
        return {}

    text = path.read_text(encoding="utf-8")
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        report.add(rel, "invalid_label_vocabulary", f"invalid YAML: {exc}")
        return {}

    if not isinstance(loaded, dict) or not isinstance(loaded.get("dimensions"), dict):
        report.add(rel, "invalid_label_vocabulary", "top-level YAML must have a 'dimensions' mapping")
        return {}

    vocabulary: dict[str, LabelDimension] = {}
    for name, spec in loaded["dimensions"].items():
        dimension = parse_label_dimension(name, spec, rel, report)
        if dimension is not None:
            vocabulary[dimension.name] = dimension
    return vocabulary


def parse_label_dimension(name: object, spec: object, rel: str, report: Report) -> LabelDimension | None:
    """Validate one dimension's spec (description, boolean 'multiple', described values)."""
    if not isinstance(name, str) or not SLUG_PATTERN.match(name):
        report.add(rel, "invalid_label_vocabulary", f"dimension name {name!r} must be snake_case")
        return None
    if not isinstance(spec, dict):
        report.add(rel, "invalid_label_vocabulary", f"dimension {name!r} must map to a mapping")
        return None

    description = spec.get("description")
    if not isinstance(description, str) or not description.strip():
        report.add(rel, "invalid_label_vocabulary", f"dimension {name!r} needs a non-empty description")

    multiple = spec.get("multiple")
    if not isinstance(multiple, bool):
        report.add(rel, "invalid_label_vocabulary", f"dimension {name!r} 'multiple' must be a boolean")
        return None

    raw_values = spec.get("values")
    if not isinstance(raw_values, dict) or len(raw_values) == 0:
        report.add(rel, "invalid_label_vocabulary", f"dimension {name!r} needs a non-empty 'values' mapping")
        return None

    values: set[str] = set()
    for value, value_spec in raw_values.items():
        if not isinstance(value, str) or not SLUG_PATTERN.match(value):
            report.add(rel, "invalid_label_vocabulary", f"value {value!r} in {name!r} must be snake_case")
            continue
        check_label_value_spec(value_spec, value, name, rel, report)
        values.add(value)
    return LabelDimension(name=name, multiple=multiple, values=frozenset(values))


def is_blank(text: object) -> bool:
    return not isinstance(text, str) or not text.strip()


def check_label_value_spec(value_spec: object, value: str, dimension: str, rel: str, report: Report) -> None:
    """A value maps to its description, or to a mapping with a display ``label`` and a ``description``.

    The mapping form is for values whose name people see differs from the slug,
    e.g. the candidate theme ``tradeoff`` shown as "Names costs, trade-offs and
    financial realities".
    """
    if not isinstance(value_spec, dict):
        if is_blank(value_spec):
            report.add(rel, "invalid_label_vocabulary", f"value {value!r} in {dimension!r} needs a description")
        return

    for key in LABEL_VALUE_KEYS:
        if is_blank(value_spec.get(key)):
            report.add(rel, "invalid_label_vocabulary", f"value {value!r} in {dimension!r} needs a non-empty {key!r}")
    for key in value_spec:
        if key not in LABEL_VALUE_KEYS:
            report.add(
                rel,
                "invalid_label_vocabulary",
                f"value {value!r} in {dimension!r} has unknown key {key!r}; allowed: label, description",
            )


def check_derived_vocabulary(
    vocabulary: dict[str, LabelDimension],
    dimension_name: str,
    bands: tuple[str, ...],
    rel: str,
    report: Report,
) -> None:
    """A derived dimension is computed here, so its values must be exactly the bands this file knows."""
    dimension = vocabulary.get(dimension_name)
    expected_values = ", ".join(bands)
    if dimension is None:
        report.add(
            rel,
            "invalid_label_vocabulary",
            f"missing the {dimension_name!r} dimension (values: {expected_values})",
        )
        return
    if dimension.multiple or dimension.values != frozenset(bands):
        report.add(
            rel,
            "invalid_label_vocabulary",
            f"{dimension_name!r} must be single-valued with exactly these values: {expected_values}",
        )


def load_label_assignments(root: Path, content_type: ContentType, report: Report) -> dict[str, object]:
    """Load a content type's labels file (e.g. ``evals/eval_labels.yml``) as folder slug -> labels entry.

    A missing file means no item has labels; published items then fail with
    ``missing_labels``. Each entry's contents are checked later, per item, by
    ``check_item_labels``.
    """
    path = root / content_type.directory / content_type.labels_filename
    return read_label_assignments(path, content_type.directory, root, report)


def read_label_assignments(path: Path, top_key: str, root: Path, report: Report) -> dict[str, object]:
    """Parse a labels file shaped ``{top_key: {slug: labels}}``; a missing file means no entries."""
    rel = relative_to_root(path, root)
    if not path.is_file():
        return {}

    text = path.read_text(encoding="utf-8")
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        report.add(rel, "invalid_labels_file", f"invalid YAML: {exc}")
        return {}

    if not isinstance(loaded, dict) or not isinstance(loaded.get(top_key), dict):
        report.add(rel, "invalid_labels_file", f"top-level YAML must have a {top_key!r} mapping of slug -> labels")
        return {}

    assignments: dict[str, object] = {}
    for slug, entry in loaded[top_key].items():
        if not isinstance(slug, str) or not SLUG_PATTERN.match(slug):
            report.add(rel, "invalid_labels_file", f"key {slug!r} must be a {top_key} folder slug (snake_case)")
            continue
        assignments[slug] = entry
    return assignments


def load_item_labels(root: Path, content_type: ContentType, report: Report) -> ItemLabels:
    vocabulary = load_label_vocabulary(root, content_type, report)
    assignments = load_label_assignments(root, content_type, report)
    labels_path = root / content_type.directory / content_type.labels_filename
    rel = relative_to_root(labels_path, root)
    return ItemLabels(directory=content_type.directory, vocabulary=vocabulary, assignments=assignments, rel=rel)


def check_stale_label_entries(item_labels: ItemLabels, item_slugs: set[str], report: Report) -> None:
    """Flag labels-file entries with no matching item folder, e.g. after a rename."""
    for slug in sorted(item_labels.assignments):
        if slug in item_slugs:
            continue
        report.add(
            item_labels.entry_rel(slug),
            "unknown_item_in_labels",
            f"no {item_labels.directory}/{slug}/ folder; renamed or removed? Rename or delete this entry",
        )


def validate_frontmatter_against_schema(
    frontmatter: dict,
    schema: Draft202012Validator | None,
    rel: str,
    report: Report,
) -> None:
    """Report every JSON Schema violation in an item's frontmatter (allowed keys, status enum, etc.)."""
    if schema is None:
        return
    errors = sorted(schema.iter_errors(frontmatter), key=lambda e: list(e.absolute_path))
    for error in errors:
        location = describe_schema_error_location(error)
        report.add(rel, "frontmatter_schema_error", f"{location}: {error.message}")


def canonicalize_item_id(raw_id: object, status: object, rel: str, report: Report) -> str | None:
    """Validate an item's id and return its canonical form for uniqueness tracking.

    The id is the item's permanent identity (results are stored against it), so the
    rules are stricter than "a non-empty string":

    - proposed items may keep the ``placeholder-uuidv4`` literal;
    - a published item must carry a real UUID (the placeholder is rejected);
    - anything that is neither the placeholder nor a valid UUID is rejected.

    Returns the canonical UUID string (lowercased/normalized so "AAAA..." and
    "aaaa..." collide), or ``None`` when the id is a placeholder or invalid and so
    should be excluded from uniqueness tracking. A missing/blank id is left to the
    frontmatter schema to report and is not re-reported here.
    """
    if not isinstance(raw_id, str) or not raw_id.strip():
        return None

    candidate = raw_id.strip()
    if candidate == PLACEHOLDER_ID:
        if status == PUBLISHED:
            report.add(
                rel,
                "published_requires_real_id",
                "published items need a real UUID id; run `uuidgen` and replace the placeholder",
            )
        return None

    try:
        parsed = uuid.UUID(candidate)
    except ValueError:
        report.add(
            rel,
            "invalid_id",
            f"'id' must be '{PLACEHOLDER_ID}' or a valid UUID (got {candidate!r})",
        )
        return None
    return str(parsed)


def find_placeholder_names(body: str) -> list[str]:
    """Return the inner names of every ``{{name}}`` placeholder in a prompt body."""
    raw_names = PLACEHOLDER_PATTERN.findall(body)
    return [name.strip() for name in raw_names]


def validate_template_placeholders(
    body: str,
    allowed_vars: set[str],
    required_vars: set[str],
    rel: str,
    report: Report,
) -> None:
    """Check a prompt body's ``{{...}}`` placeholders against the variable vocabulary.

    Two rules: every placeholder must be a known variable (catches typos like
    ``{{transcirpt}}``), and every required variable must appear at least once.
    """
    used_names = find_placeholder_names(body)
    allowed_text = ", ".join(sorted(allowed_vars)) if allowed_vars else "(none)"
    for name in used_names:
        if name not in allowed_vars:
            placeholder = "{{" + name + "}}"
            report.add(
                rel,
                "unknown_placeholder",
                f"unknown template variable {placeholder}; allowed: {allowed_text}",
            )

    for required_name in sorted(required_vars):
        if required_name not in used_names:
            placeholder = "{{" + required_name + "}}"
            report.add(
                rel,
                "missing_required_placeholder",
                f"body must reference {placeholder} at least once",
            )


def is_number(value: object) -> bool:
    # bool is a subclass of int, but YAML `true` is not a kappa.
    if isinstance(value, bool):
        return False
    return isinstance(value, (int, float))


def check_validation_stats_interval(frontmatter: dict, score_key: str, rel: str, report: Report) -> None:
    """Require ``ci_low <= <score_key> <= ci_high`` in ``validation_stats``.

    ``score_key`` is the point estimate the interval surrounds: ``cohens_kappa``
    for judges, ``realism_score`` for personas. JSON Schema can't compare two
    fields, so this lives here. A missing block or missing/non-numeric values are
    left to the frontmatter schema to report.
    """
    stats = frontmatter.get("validation_stats")
    if not isinstance(stats, dict):
        return

    score = stats.get(score_key)
    ci_low = stats.get("ci_low")
    ci_high = stats.get("ci_high")
    for value in (score, ci_low, ci_high):
        if not is_number(value):
            return

    if ci_low <= score <= ci_high:
        return
    report.add(
        rel,
        "invalid_validation_stats_interval",
        f"validation_stats must satisfy ci_low <= {score_key} <= ci_high "
        f"(got ci_low={ci_low}, {score_key}={score}, ci_high={ci_high})",
    )


def check_panel_judges(frontmatter: dict, rel: str, report: Report) -> None:
    """Require a panel ``judge_config`` to have 3 or 5 judges and no repeated model.

    Anything malformed (missing type, judges not a list, etc.) is left to the
    frontmatter schema to report.
    """
    config = frontmatter.get("judge_config")
    if not isinstance(config, dict):
        return
    if config.get("type") != "panel":
        return
    judges = config.get("judges")
    if not isinstance(judges, list):
        return

    # The schema rejects this too, but its anyOf error ("not valid under any of the
    # given schemas") doesn't tell an author what's wrong, so repeat it plainly.
    judge_count = len(judges)
    if judge_count not in ALLOWED_PANEL_SIZES:
        report.add(
            rel,
            "invalid_panel_size",
            f"a panel judge_config needs 3 or 5 judges so a majority always exists (got {judge_count})",
        )

    # Checked here rather than with the schema's uniqueItems, which compares whole
    # entries and so would miss the same model listed with two different efforts.
    seen_models: set[str] = set()
    repeated_models: set[str] = set()
    for judge in judges:
        if not isinstance(judge, dict):
            continue
        model = judge.get("model")
        if not isinstance(model, str):
            continue
        if model in seen_models:
            repeated_models.add(model)
        seen_models.add(model)

    for model in sorted(repeated_models):
        report.add(
            rel,
            "duplicate_panel_model",
            f"panel judges must be different models; {model!r} appears more than once",
        )


def check_judge_frontmatter(frontmatter: dict, rel: str, report: Report) -> None:
    """Run the judge_config / validation_stats rules that JSON Schema can't express (or can't explain)."""
    check_validation_stats_interval(frontmatter, JUDGE_SCORE_KEY, rel, report)
    check_panel_judges(frontmatter, rel, report)


def realism_band(stats: dict | None) -> str:
    """Map a persona's ``validation_stats`` block to a realism label, e.g. ``batch_validated_medium``.

    The label is ``<method>_validated_<band>``, with bands by the score's distance from
    0.5, boundaries inclusive. Missing or malformed stats count as ``pending_validation``;
    the frontmatter schema reports malformed values separately.
    """
    if not isinstance(stats, dict):
        return REALISM_PENDING
    score = stats.get(REALISM_SCORE_KEY)
    method = stats.get(REALISM_METHOD_KEY)
    if not is_number(score) or method not in REALISM_METHODS:
        return REALISM_PENDING

    # Rounded because float subtraction puts e.g. 0.55 - 0.5 just above 0.05,
    # which would drop a boundary score into the lower band.
    raw_distance = abs(score - REALISM_TARGET)
    distance = round(raw_distance, 9)
    if distance <= REALISM_HIGH_MAX_DISTANCE:
        band = "high"
    elif distance <= REALISM_MEDIUM_MAX_DISTANCE:
        band = "medium"
    else:
        band = "low"
    return f"{method}_validated_{band}"


def check_item_labels(
    slug: str,
    frontmatter: dict,
    item_labels: ItemLabels,
    main_rel: str,
    report: Report,
) -> dict | None:
    """Check an item's labels-file entry against the vocabulary.

    An entry is optional for proposed items but required once published; the missing-entry
    problem points at the item's main file, every other problem at the entry itself.
    Returns the entry so stored derived labels (e.g. ``realism``) can be checked against
    it, or ``None`` when there is no entry or it isn't a mapping.
    """
    if slug not in item_labels.assignments:
        if frontmatter.get("status") == PUBLISHED:
            report.add(
                main_rel,
                "missing_labels",
                f"published items need an entry in {item_labels.rel}; see {item_labels.directory}/README.md#labels",
            )
        return None

    entry_rel = item_labels.entry_rel(slug)
    labels = item_labels.assignments[slug]
    if not isinstance(labels, dict):
        report.add(entry_rel, "invalid_label_shape", "entry must be a mapping of label dimension -> value")
        return None

    unstored = UNSTORED_DERIVED_DIMENSIONS.get(item_labels.directory)
    unstored_dimensions = frozenset({unstored} if unstored else ())
    check_label_dimensions(
        labels,
        item_labels.vocabulary,
        entry_rel,
        report,
        unstored_dimensions=unstored_dimensions,
    )
    return labels


def check_derived_label(
    labels: dict,
    dimension_name: str,
    bands: tuple[str, ...],
    expected: str,
    slug: str,
    item_labels: ItemLabels,
    report: Report,
) -> None:
    """Require a stored derived label (``realism``) to equal the band from validation_stats.

    A missing or unknown value is already reported by ``check_label_dimensions``.
    """
    stated = labels.get(dimension_name)
    if stated not in bands:
        return
    if stated == expected:
        return
    directory = item_labels.directory
    report.add(
        item_labels.entry_rel(slug),
        f"{dimension_name}_mismatch",
        f"{dimension_name} must be {expected!r} to match the validation_stats in {directory}/{slug}/ "
        f"(got {stated!r}); see {directory}/README.md#labels",
    )


def check_persona_realism(
    slug: str,
    labels: dict,
    persona_frontmatter: dict,
    item_labels: ItemLabels,
    report: Report,
) -> None:
    expected = realism_band(persona_frontmatter.get("validation_stats"))
    check_derived_label(labels, REALISM_DIMENSION, REALISM_ORDER, expected, slug, item_labels, report)


def check_label_dimensions(
    labels: dict,
    vocabulary: dict[str, LabelDimension],
    rel: str,
    report: Report,
    *,
    require_every_dimension: bool = True,
    unstored_dimensions: frozenset[str] = frozenset(),
) -> None:
    """Reject unknown dimensions, check each value's shape, and (by default) require every dimension.

    ``unstored_dimensions`` are listed in the vocabulary for consumers but must not appear
    in the assignment file (e.g. eval ``confidence``). Candidate personas and goals pass
    ``require_every_dimension=False``: their labels are filled in a few at a time, so a
    partial entry is fine.
    """
    assignable = [name for name in vocabulary if name not in unstored_dimensions]
    known_text = ", ".join(sorted(assignable))
    for name in labels:
        if name in unstored_dimensions:
            report.add(
                rel,
                "derived_label_not_stored",
                f"{name!r} is computed from validation_stats; omit it from this file "
                f"(assignable labels: {known_text})",
            )
            continue
        if name not in vocabulary:
            report.add(rel, "unknown_label_dimension", f"unknown label {name!r}; allowed: {known_text}")

    for name, dimension in vocabulary.items():
        if name in unstored_dimensions:
            continue
        if name not in labels:
            if require_every_dimension:
                report.add(rel, "missing_label_dimension", f"missing label {name!r}")
            continue
        if dimension.multiple:
            check_label_list(labels[name], dimension, rel, report)
        else:
            check_single_label(labels[name], dimension, rel, report)


def check_single_label(value: object, dimension: LabelDimension, rel: str, report: Report) -> None:
    if not isinstance(value, str):
        report.add(
            rel,
            "invalid_label_shape",
            f"{dimension.name} takes a single value, not {type(value).__name__}",
        )
        return
    check_known_label_value(value, dimension, rel, report)


def check_label_list(value: object, dimension: LabelDimension, rel: str, report: Report) -> None:
    if not isinstance(value, list):
        message = f"{dimension.name} must be a list"
        if isinstance(value, str):
            message = f"{message}; write [{value}] for a single value"
        report.add(rel, "invalid_label_shape", message)
        return
    if len(value) == 0:
        report.add(rel, "invalid_label_shape", f"{dimension.name} needs at least one value")
        return

    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            report.add(rel, "invalid_label_shape", f"{dimension.name} values must be strings (got {item!r})")
            continue
        if item in seen:
            report.add(rel, "duplicate_label_value", f"{dimension.name} lists {item!r} more than once")
            continue
        seen.add(item)
        check_known_label_value(item, dimension, rel, report)


def check_known_label_value(value: str, dimension: LabelDimension, rel: str, report: Report) -> None:
    if value in dimension.values:
        return
    allowed_text = ", ".join(sorted(dimension.values))
    report.add(
        rel,
        "unknown_label_value",
        f"{dimension.name} has unknown value {value!r}; allowed: {allowed_text}",
    )


def validate_applicability_file(
    folder: Path,
    root: Path,
    applicability_schema: Draft202012Validator | None,
    allowed_vars: set[str],
    required_vars: set[str],
    report: Report,
) -> dict | None:
    """Validate an eval's optional applicability.md N/A-gate prompt.

    Absent is fine (the eval is then always applicable). When present it needs a
    non-empty body that uses the same placeholder vocabulary as judge.md.
    Frontmatter is optional; when present it may only hold the applicability
    judge's ``judge_config`` and ``validation_stats``.

    Returns the applicability frontmatter (``None`` when there is no
    applicability.md; an empty mapping when the file has no or unreadable
    frontmatter).
    """
    path = folder / APPLICABILITY_FILENAME
    if not path.is_file():
        return None

    rel = relative_to_root(path, root)
    text = path.read_text(encoding="utf-8")
    stripped = text.lstrip("\ufeff")
    body = stripped.strip()
    applicability_frontmatter: dict = {}
    if stripped.startswith(FRONTMATTER_FENCE):
        frontmatter, body = split_frontmatter(text, rel, report)
        if frontmatter is not None:
            validate_frontmatter_against_schema(frontmatter, applicability_schema, rel, report)
            check_judge_frontmatter(frontmatter, rel, report)
            check_no_prompt_tools(frontmatter, rel, report)
            applicability_frontmatter = frontmatter

    if not body:
        report.add(rel, "empty_applicability_body", "applicability.md body is empty")
    else:
        validate_template_placeholders(body, allowed_vars, required_vars, rel, report)
    return applicability_frontmatter


def load_content_schema(
    content_root: Path,
    filename: str,
    root: Path,
    report: Report,
) -> Draft202012Validator | None:
    """Load a JSON Schema from ``<type>/_schemas/content/``, or record a problem if it is missing/invalid."""
    path = content_root / SCHEMAS_DIR / CONTENT_SCHEMAS_DIR / filename
    rel = relative_to_root(path, root)
    if not path.is_file():
        report.add(rel, "missing_frontmatter_schema", f"expected {filename}")
        return None
    return load_json_schema(path, rel, report)


def register_unique_value(
    key: str,
    display: str,
    rel: str,
    seen: dict[str, str],
    *,
    code: str,
    label: str,
    report: Report,
) -> None:
    """Record ``key`` in ``seen``; report a duplicate if another file already claimed it.

    ``key`` is the normalized comparison key, ``display`` is what to show the author,
    and ``seen`` maps key -> the first file that used it.
    """
    if key in seen:
        report.add(rel, code, f"duplicate {label} {display!r}; already used in {seen[key]}")
        return
    seen[key] = rel


def check_id_uniqueness(frontmatter: dict, rel: str, tracker: UniquenessTracker, report: Report) -> None:
    canonical_id = canonicalize_item_id(frontmatter.get("id"), frontmatter.get("status"), rel, report)
    if canonical_id is None:
        return
    register_unique_value(
        canonical_id,
        canonical_id,
        rel,
        tracker.ids_seen,
        code="duplicate_id",
        label="id",
        report=report,
    )


def check_name_uniqueness(frontmatter: dict, rel: str, tracker: UniquenessTracker, report: Report) -> None:
    name = frontmatter.get("name")
    # A missing or blank name is already reported by the frontmatter schema.
    if not isinstance(name, str) or not name.strip():
        return
    display_name = name.strip()
    comparison_key = display_name.casefold()
    register_unique_value(
        comparison_key,
        display_name,
        rel,
        tracker.names_seen,
        code="duplicate_name",
        label="name",
        report=report,
    )


def validate_item_folder(
    folder: Path,
    root: Path,
    content_type: ContentType,
    frontmatter_schema: Draft202012Validator | None,
    applicability_schema: Draft202012Validator | None,
    allowed_vars: set[str],
    required_vars: set[str],
    tool_servers: dict[str, frozenset[str]],
    research_sources: frozenset[str],
    item_labels: ItemLabels,
    tracker: UniquenessTracker,
    report: Report,
    dag_context: "DagContext | None" = None,
) -> None:
    """Validate a single item folder (slug, main file, frontmatter, id/name uniqueness, body, labels).
    For evals this also runs the template-placeholder and judge_config /
    validation_stats checks and validates the optional applicability.md.
    For personas it checks validation_stats and the stored realism label.
    """
    slug = folder.name
    folder_rel = relative_to_root(folder, root)
    if slug != EXAMPLE_DIR and not SLUG_PATTERN.match(slug):
        report.add(
            folder_rel,
            "invalid_slug",
            f"folder slug {slug!r} must be snake_case (lowercase, digits, underscores)",
        )

    main_path = folder / content_type.main_filename
    if content_type.directory == EVALS_DIR and (folder / EVAL_DAG_FILENAME).is_file():
        if main_path.is_file():
            report.add(
                folder_rel,
                "dag_main_file_conflict",
                f"an eval has either {content_type.main_filename} or {EVAL_DAG_FILENAME}, not both",
            )
            return
        validate_dag_folder(
            folder, root, dag_context, tool_servers, research_sources, item_labels, tracker, report
        )
        return
    if not main_path.is_file():
        report.add(folder_rel, "missing_main_file", f"missing required {content_type.main_filename}")
        return

    rel = relative_to_root(main_path, root)
    text = main_path.read_text(encoding="utf-8")
    frontmatter, body = split_frontmatter(text, rel, report)

    if frontmatter is not None:
        validate_frontmatter_against_schema(frontmatter, frontmatter_schema, rel, report)
        check_id_uniqueness(frontmatter, rel, tracker, report)
        check_name_uniqueness(frontmatter, rel, tracker, report)
        if content_type.requires_template_variables:
            check_judge_frontmatter(frontmatter, rel, report)
            check_research_grounding(frontmatter, research_sources, rel, report)
            check_no_prompt_tools(frontmatter, rel, report)
        if content_type.directory == PERSONAS_DIR:
            check_validation_stats_interval(frontmatter, REALISM_SCORE_KEY, rel, report)

    if not body:
        report.add(rel, "empty_body", f"{content_type.main_filename} body is empty")
    elif content_type.requires_template_variables:
        validate_template_placeholders(body, allowed_vars, required_vars, rel, report)

    if content_type.requires_template_variables:
        validate_applicability_file(
            folder, root, applicability_schema, allowed_vars, required_vars, report
        )
        check_no_output_schema(folder, root, report)
        dag_template = folder / DAG_EXAMPLE_DIR
        if slug == EXAMPLE_DIR and (dag_template / EVAL_DAG_FILENAME).is_file():
            validate_dag_folder(
                dag_template, root, dag_context, tool_servers, research_sources, item_labels, tracker, report
            )

    if frontmatter is None:
        return
    labels = check_item_labels(slug, frontmatter, item_labels, rel, report)
    if labels is None:
        return
    if content_type.directory == PERSONAS_DIR:
        check_persona_realism(slug, labels, frontmatter, item_labels, report)


def validate_content_type(
    root: Path,
    content_type: ContentType,
    allowed_vars: set[str],
    required_vars: set[str],
    tool_servers: dict[str, frozenset[str]],
    research_sources: frozenset[str],
    report: Report,
) -> dict[str, LabelDimension]:
    """Validate every item folder under one content directory.

    Iterates the content directory, skipping ``_schemas/`` and validating every
    other folder (including ``_example/``, which must exist) as an item. ``id`` and
    ``name`` uniqueness are tracked across the whole content type. It then flags
    labels-file entries that match no folder.

    Returns the content type's label vocabulary, so candidates can reuse it without
    reporting its problems a second time.
    """
    content_root = root / content_type.directory
    if not content_root.is_dir():
        report.add(
            content_type.directory,
            "missing_content_directory",
            f"expected {content_type.directory}/ directory",
        )
        return {}

    frontmatter_schema = load_content_schema(content_root, FRONTMATTER_SCHEMA_FILENAME, root, report)
    applicability_schema = None
    if content_type.requires_template_variables:
        applicability_schema = load_content_schema(
            content_root, APPLICABILITY_FRONTMATTER_SCHEMA_FILENAME, root, report
        )
    item_labels = load_item_labels(root, content_type, report)
    tracker = UniquenessTracker()
    item_slugs: set[str] = set()
    dag_context = None
    if content_type.directory == EVALS_DIR:
        dag_context = DagContext(
            eval_schema=load_content_schema(content_root, EVAL_DAG_SCHEMA_FILENAME, root, report),
            decision_schema=load_content_schema(content_root, DECISION_SCHEMA_FILENAME, root, report),
        )

    for folder in sorted(content_root.iterdir()):
        if not folder.is_dir():
            continue
        if folder.name == SCHEMAS_DIR:
            continue
        item_slugs.add(folder.name)
        validate_item_folder(
            folder,
            root,
            content_type,
            frontmatter_schema,
            applicability_schema,
            allowed_vars,
            required_vars,
            tool_servers,
            research_sources,
            item_labels,
            tracker,
            report,
            dag_context,
        )

    if EXAMPLE_DIR not in item_slugs:
        report.add(content_type.directory, "missing_example", f"expected {EXAMPLE_DIR}/ template folder")
    check_stale_label_entries(item_labels, item_slugs, report)
    return item_labels.vocabulary


def candidate_vocabulary(
    root: Path,
    candidate_type: CandidateType,
    bench_vocabularies: dict[str, dict[str, LabelDimension]],
    report: Report,
) -> dict[str, LabelDimension]:
    """Candidate evals have their own theme vocabulary; personas and goals reuse the bench's.

    The bench vocabulary loses its derived dimension (``realism``, ``confidence``),
    since candidates have no validation_stats to derive it from.
    """
    if candidate_type.kind == EVALS_DIR:
        path = root / candidate_type.directory / SCHEMAS_DIR / CONTENT_SCHEMAS_DIR / LABELS_FILENAME
        return read_label_vocabulary(path, root, report)

    bench_vocabulary = bench_vocabularies.get(candidate_type.kind, {})
    vocabulary = dict(bench_vocabulary)
    derived = DERIVED_DIMENSIONS.get(candidate_type.kind)
    if derived is not None:
        dimension_name, _bands = derived
        vocabulary.pop(dimension_name, None)
    return vocabulary


def check_candidate_id(raw_id: object, rel: str, tracker: UniquenessTracker, report: Report) -> None:
    """A candidate's id must be a real UUID (there's no placeholder stage) and unique within its type.

    A missing or blank id is left to the frontmatter schema to report.
    """
    if is_blank(raw_id):
        return
    candidate = raw_id.strip()
    try:
        parsed = uuid.UUID(candidate)
    except ValueError:
        report.add(rel, "invalid_id", f"'id' must be a valid UUID (got {candidate!r}); run `uuidgen`")
        return
    canonical_id = str(parsed)
    register_unique_value(
        canonical_id, canonical_id, rel, tracker.ids_seen, code="duplicate_id", label="id", report=report
    )


def check_candidate_labels(
    slug: str,
    candidate_type: CandidateType,
    item_labels: ItemLabels,
    main_rel: str,
    report: Report,
) -> None:
    """Candidate evals need a themes entry; persona and goal entries are optional and may be partial."""
    if slug not in item_labels.assignments:
        if candidate_type.labels_required and slug != EXAMPLE_DIR:
            report.add(
                main_rel,
                "missing_labels",
                f"candidate evals need an entry in {item_labels.rel}; see candidates/README.md",
            )
        return

    entry_rel = item_labels.entry_rel(slug)
    labels = item_labels.assignments[slug]
    if not isinstance(labels, dict):
        report.add(entry_rel, "invalid_label_shape", "entry must be a mapping of label dimension -> value")
        return
    check_label_dimensions(
        labels,
        item_labels.vocabulary,
        entry_rel,
        report,
        require_every_dimension=candidate_type.labels_required,
    )


def validate_candidate_folder(
    folder: Path,
    root: Path,
    candidate_type: CandidateType,
    frontmatter_schema: Draft202012Validator | None,
    item_labels: ItemLabels,
    tracker: UniquenessTracker,
    report: Report,
) -> None:
    slug = folder.name
    folder_rel = relative_to_root(folder, root)
    if slug != EXAMPLE_DIR and not SLUG_PATTERN.match(slug):
        report.add(
            folder_rel,
            "invalid_slug",
            f"folder slug {slug!r} must be snake_case (lowercase, digits, underscores)",
        )

    main_path = folder / candidate_type.main_filename
    if not main_path.is_file():
        report.add(folder_rel, "missing_main_file", f"missing required {candidate_type.main_filename}")
        return

    rel = relative_to_root(main_path, root)
    text = main_path.read_text(encoding="utf-8")
    frontmatter, body = split_frontmatter(text, rel, report)
    if not body:
        report.add(rel, "empty_body", f"{candidate_type.main_filename} body is empty")
    if frontmatter is None:
        return

    validate_frontmatter_against_schema(frontmatter, frontmatter_schema, rel, report)
    check_candidate_id(frontmatter.get("id"), rel, tracker, report)
    check_name_uniqueness(frontmatter, rel, tracker, report)
    check_candidate_labels(slug, candidate_type, item_labels, rel, report)


def validate_candidate_type(
    root: Path,
    candidate_type: CandidateType,
    bench_vocabularies: dict[str, dict[str, LabelDimension]],
    report: Report,
) -> None:
    content_root = root / candidate_type.directory
    if not content_root.is_dir():
        report.add(
            candidate_type.directory,
            "missing_content_directory",
            f"expected {candidate_type.directory}/ directory",
        )
        return

    frontmatter_schema = load_content_schema(content_root, FRONTMATTER_SCHEMA_FILENAME, root, report)
    labels_path = content_root / candidate_type.labels_filename
    item_labels = ItemLabels(
        directory=candidate_type.directory,
        vocabulary=candidate_vocabulary(root, candidate_type, bench_vocabularies, report),
        assignments=read_label_assignments(labels_path, candidate_type.kind, root, report),
        rel=relative_to_root(labels_path, root),
    )
    tracker = UniquenessTracker()
    item_slugs: set[str] = set()

    for folder in sorted(content_root.iterdir()):
        if not folder.is_dir():
            continue
        if folder.name == SCHEMAS_DIR:
            continue
        item_slugs.add(folder.name)
        validate_candidate_folder(folder, root, candidate_type, frontmatter_schema, item_labels, tracker, report)

    if EXAMPLE_DIR not in item_slugs:
        report.add(candidate_type.directory, "missing_example", f"expected {EXAMPLE_DIR}/ template folder")
    check_stale_label_entries(item_labels, item_slugs, report)


def validate_candidates(
    root: Path,
    bench_vocabularies: dict[str, dict[str, LabelDimension]],
    report: Report,
) -> None:
    """Check every candidate under ``candidates/``: well-formed files, unique ids and names, known labels.

    Candidates haven't been human graded or statistically validated yet, so none of
    the bench's status, judge, template-variable or derived-label rules apply.
    """
    for candidate_type in CANDIDATE_TYPES:
        validate_candidate_type(root, candidate_type, bench_vocabularies, report)


def validate_output_schema_files(root: Path, report: Report) -> None:
    """check_schema every ``*.schema.json`` under ``_schemas/output/`` (judge, applicability).

    Frontmatter schemas live under ``_schemas/content/`` and are validated when
    they are loaded for their content type; this covers the runtime output-contract
    schemas so a broken one fails CI. Content types with no runtime output (personas,
    goals) simply have no output/ folder and are skipped.
    """
    for content_type in CONTENT_TYPES:
        output_root = root / content_type.directory / SCHEMAS_DIR / OUTPUT_SCHEMAS_DIR
        if not output_root.is_dir():
            continue
        for schema_path in sorted(output_root.glob("*.schema.json")):
            rel = relative_to_root(schema_path, root)
            load_json_schema(schema_path, rel, report)


def run(root: Path) -> Report:
    """Validate the whole repo and return the accumulated report."""
    report = Report()
    allowed_vars, required_vars = load_template_variables(root, report)
    tool_servers = load_tool_servers(root, report)
    research_sources = load_research_sources(root, report)
    validate_output_schema_files(root, report)
    bench_vocabularies: dict[str, dict[str, LabelDimension]] = {}
    for content_type in CONTENT_TYPES:
        vocabulary = validate_content_type(
            root, content_type, allowed_vars, required_vars, tool_servers, research_sources, report
        )
        bench_vocabularies[content_type.directory] = vocabulary
    validate_candidates(root, bench_vocabularies, report)
    return report


# ── DAG evals ─────────────────────────────────────────────────────────────────
#
# An eval whose folder holds eval.yml instead of judge.md is a DAG of typed steps:
# llm (a prompt), decision (typed questions to a decision model), python (a pure
# function in the eval folder) and tool (one MCP tool the Runner calls with arguments
# from earlier steps). eval.yml says how the steps connect and what each
# receives; every step names an output schema. These checks cover what the Runner
# needs to load and run the eval, and run each python step's golden cases.

STEP_TYPES = ("llm", "decision", "python", "tool")
REF_STEP_PATTERN = re.compile(r"^steps\.([a-z0-9_]+)\.(output|tool_results)(?:\.(.+))?$")
TEMPLATE_PATTERN = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_.]*)\s*\}\}")
PROMPT_TRANSCRIPT = "transcript"
PROMPT_INPUT_PREFIX = "input."
STEP_FUNCTION_TIMEOUT_NOTE = "golden cases run in-process; keep functions pure and fast"


@dataclass(frozen=True)
class DagContext:
    """The schemas DAG evals are checked against, loaded once per evals/ directory."""

    eval_schema: Draft202012Validator | None
    decision_schema: Draft202012Validator | None


def load_yaml_mapping(path: Path, rel: str, report: Report, *, code: str) -> dict | None:
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        report.add(rel, code, f"invalid YAML: {exc}")
        return None
    if not isinstance(loaded, dict):
        report.add(rel, code, "the file must be a mapping")
        return None
    return loaded


def collect_condition_refs(condition: object) -> list[str]:
    if not isinstance(condition, dict):
        return []
    refs: list[str] = []
    if isinstance(condition.get("ref"), str):
        refs.append(condition["ref"])
    for key in ("all", "any"):
        for inner in condition.get(key) or []:
            refs.extend(collect_condition_refs(inner))
    return refs


def step_ancestors(steps: dict, rel: str, report: Report) -> dict[str, set[str]] | None:
    """Each step's ancestors via ``needs``; reports unknown needs and cycles (``None`` on a cycle)."""
    for step_id, step in steps.items():
        for need in step.get("needs") or []:
            if need == step_id:
                report.add(rel, "step_cycle", f"step {step_id!r} needs itself")
            elif need not in steps:
                report.add(rel, "unknown_step_needs", f"step {step_id!r} needs {need!r}, which is not a step")

    ancestors: dict[str, set[str]] = {}
    visiting: set[str] = set()

    def visit(step_id: str) -> set[str] | None:
        if step_id in ancestors:
            return ancestors[step_id]
        if step_id in visiting:
            return None
        visiting.add(step_id)
        found: set[str] = set()
        for need in steps[step_id].get("needs") or []:
            if need == step_id or need not in steps:
                continue
            inner = visit(need)
            if inner is None:
                return None
            found |= {need} | inner
        visiting.discard(step_id)
        ancestors[step_id] = found
        return found

    for step_id in steps:
        if visit(step_id) is None:
            report.add(rel, "step_cycle", f"the steps' needs form a cycle through {step_id!r}")
            return None
    return ancestors


def check_step_reference(
    ref: str, step_id: str | None, steps: dict, allowed: set[str] | None, rel: str, report: Report
) -> None:
    """A reference must name an existing step that is an ancestor (``allowed``), and a tool it may call."""
    if ref == PROMPT_TRANSCRIPT:
        return
    match = REF_STEP_PATTERN.match(ref)
    if match is None:
        return  # the eval.yml schema reports malformed references
    target, kind, rest = match.groups()
    where = f"step {step_id!r}" if step_id else "verdict"
    if target not in steps:
        report.add(rel, "unknown_step_reference", f"{where} references {ref!r}: there is no step {target!r}")
        return
    if allowed is not None and target not in allowed:
        report.add(
            rel,
            "reference_not_ancestor",
            f"{where} references {ref!r}, but {target!r} is not among its needs (directly or indirectly)",
        )
    if kind == "tool_results":
        tool = (rest or "").split(".")[0]
        if tool not in step_tools(steps[target]):
            report.add(
                rel,
                "unknown_tool_result",
                f"{where} references {ref!r}, but step {target!r} is not an llm step allowed to call {tool!r} or a tool step that calls it",
            )


def step_tools(step: dict) -> set[str]:
    """The tools a step calls: those an llm step allows, or a tool step's one tool."""
    if step.get("type") == "tool":
        return {step.get("tool")}
    if step.get("type") != "llm":
        return set()
    tools = set()
    for entry in step.get("tools") or []:
        if isinstance(entry, dict):
            tools.update(entry.get("allow") or [])
    return tools


def is_step_reference(value: object) -> bool:
    """Whether a tool step argument is a reference the Runner resolves (the Runner's rule), not a template or literal."""
    if not isinstance(value, str):
        return False
    return value == PROMPT_TRANSCRIPT or value.startswith("steps.")


def check_tool_step(
    step_id: str,
    step: dict,
    steps: dict,
    allowed: set[str] | None,
    tool_servers: dict[str, frozenset[str]],
    rel: str,
    report: Report,
) -> None:
    """A tool step's server and tool are declared, its references point at ancestors, its templates read its item."""
    check_tool_references({"tools": [{"server": step["server"], "allow": [step["tool"]]}]}, tool_servers, rel, report)

    for_each = step.get("for_each")
    loop_name = None
    if for_each:
        loop_name = for_each["as"]
        check_step_reference(for_each["in"], step_id, steps, allowed, rel, report)

    for name, value in (step.get("arguments") or {}).items():
        if is_step_reference(value):
            if value != PROMPT_TRANSCRIPT and REF_STEP_PATTERN.match(value) is None:
                report.add(rel, "invalid_tool_argument", f"step {step_id!r}: argument {name!r} is {value!r}, which is not a valid reference")
                continue
            check_step_reference(value, step_id, steps, allowed, rel, report)
            continue
        if not isinstance(value, str):
            continue
        for placeholder in TEMPLATE_PATTERN.findall(value):
            head = placeholder.split(".")[0]
            if loop_name is None:
                report.add(rel, "invalid_tool_argument", f"step {step_id!r}: argument {name!r} uses {{{{{placeholder}}}}}, but templates need for_each")
            elif head != loop_name:
                report.add(
                    rel,
                    "invalid_tool_argument",
                    f"step {step_id!r}: argument {name!r} uses {{{{{placeholder}}}}}; templates read the for_each item {loop_name!r}",
                )


def check_step_file(folder: Path, root: Path, relative: str, rel: str, step_id: str, report: Report) -> Path | None:
    path = folder / relative
    if not path.is_file():
        report.add(rel, "missing_step_file", f"step {step_id!r} names {relative}, which does not exist")
        return None
    return path


def check_prompt(path: Path, root: Path, inputs: set[str], report: Report) -> None:
    rel = relative_to_root(path, root)
    body = path.read_text(encoding="utf-8").strip()
    if not body:
        report.add(rel, "empty_prompt", "the prompt is empty")
        return
    for name in TEMPLATE_PATTERN.findall(body):
        if name == PROMPT_TRANSCRIPT:
            continue
        if name.startswith(PROMPT_INPUT_PREFIX) and name[len(PROMPT_INPUT_PREFIX):].split(".")[0] in inputs:
            continue
        declared = ", ".join(sorted(inputs)) or "(none)"
        report.add(
            rel,
            "unknown_prompt_placeholder",
            f"{{{{{name}}}}} is neither {{{{transcript}}}} nor {{{{input.<name>}}}} for a declared input ({declared})",
        )


def check_decision(path: Path, root: Path, schema: Draft202012Validator | None, inputs: set[str], report: Report) -> None:
    rel = relative_to_root(path, root)
    try:
        decision = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        report.add(rel, "invalid_decision", f"invalid JSON: {exc}")
        return
    if schema is not None:
        errors = sorted(schema.iter_errors(decision), key=lambda e: list(e.absolute_path))
        for error in errors:
            report.add(rel, "invalid_decision", f"{describe_schema_error_location(error)}: {error.message}")
        if errors:
            return
    if "input_schema" in decision:
        try:
            Draft202012Validator.check_schema(decision["input_schema"])
        except SchemaError as exc:
            report.add(rel, "invalid_decision", f"input_schema: {exc.message}")

    def input_root(path_text: str) -> str:
        return path_text.split(".")[1] if path_text.startswith("input.") else ""

    def check_template(text: str, local: set[str]) -> None:
        for name in TEMPLATE_PATTERN.findall(text):
            head = name.split(".")[0]
            if head in local or (head == "input" and name.split(".")[1:2] and name.split(".")[1] in inputs):
                continue
            report.add(rel, "unknown_decision_placeholder", f"{{{{{name}}}}} is not an input or a loop variable")

    def check_question(question: dict, local: set[str]) -> None:
        check_template(question.get("instructions", ""), local)
        criteria = question.get("criteria")
        if isinstance(criteria, dict) and "from" in criteria:
            if input_root(criteria["from"]) not in inputs:
                report.add(rel, "unknown_decision_input", f"criteria.from {criteria['from']!r} is not a declared input")
            inner = local | {criteria.get("as", "")}
            check_template(criteria.get("key", ""), inner)
            check_template(criteria.get("label", ""), inner)
        elif isinstance(criteria, dict):
            for label in criteria.values():
                check_template(label, local)
        elif isinstance(criteria, list):
            for label in criteria:
                check_template(label, local)
        for label in (question.get("extra_criteria") or {}).values():
            check_template(label, local)

    state_ref = decision["state"]["ref"]
    if state_ref != PROMPT_TRANSCRIPT and input_root(state_ref) not in inputs:
        report.add(rel, "unknown_decision_input", f"state {state_ref!r} is not the transcript or a declared input")
    for qid, question in decision["questions"].items():
        if qid == "for_each":
            if input_root(question["in"]) not in inputs:
                report.add(rel, "unknown_decision_input", f"for_each.in {question['in']!r} is not a declared input")
            loop = {question["as"]}
            check_template(question["id"], loop)
            check_question(question["question"], loop)
        else:
            check_question(question, set())


def check_python_step(path: Path, root: Path, function: str, report: Report) -> bool:
    """The function file parses, defines ``function`` and imports only the standard library."""
    rel = relative_to_root(path, root)
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
    except SyntaxError as exc:
        report.add(rel, "python_syntax_error", f"line {exc.lineno}: {exc.msg}")
        return False
    ok = True
    if not any(isinstance(node, ast.FunctionDef) and node.name == function for node in tree.body):
        report.add(rel, "missing_step_function", f"no top-level function {function!r}")
        ok = False
    for node in ast.walk(tree):
        modules = [alias.name for alias in node.names] if isinstance(node, ast.Import) else []
        if isinstance(node, ast.ImportFrom):
            modules = [node.module or ""] if node.level == 0 else ["."]
        for module in modules:
            if module.split(".")[0] not in sys.stdlib_module_names:
                report.add(rel, "non_stdlib_import", f"imports {module!r}: python steps may import the standard library only")
                ok = False
    return ok


def load_step_function(path: Path, function: str):
    """Compile and run the file in a fresh namespace and return ``function`` (the Runner does the same)."""
    namespace: dict = {"__name__": f"eval_step_{path.stem}"}
    exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), namespace)
    return namespace[function]


def run_golden_tests(folder: Path, root: Path, python_steps: dict[str, tuple[Path, str]], steps: dict, report: Report) -> None:
    """tests/<step>.yml: ``cases: [{name, input, expected}]``; ``expected`` keys must match the output."""
    tests_dir = folder / GOLDEN_TESTS_DIR
    if not tests_dir.is_dir():
        return
    for test_path in sorted(tests_dir.glob("*.yml")):
        rel = relative_to_root(test_path, root)
        step_id = test_path.stem
        if step_id not in python_steps:
            kind = steps.get(step_id, {}).get("type")
            report.add(rel, "golden_tests_unknown_step", f"golden cases are for python steps; {step_id!r} is {'a ' + kind + ' step' if kind else 'not a step'}")
            continue
        loaded = load_yaml_mapping(test_path, rel, report, code="invalid_golden_tests")
        cases = loaded.get("cases") if loaded else None
        if loaded is not None and (not isinstance(cases, list) or not cases):
            report.add(rel, "invalid_golden_tests", "'cases' must be a non-empty list of {name, input, expected}")
            continue
        if not cases:
            continue
        path, function = python_steps[step_id]
        try:
            func = load_step_function(path, function)
        except Exception as exc:  # noqa: BLE001 - any import-time failure is the author's to fix
            report.add(rel, "golden_test_failed", f"{path.name} failed to load: {exc!r}")
            continue
        for index, case in enumerate(cases):
            if not isinstance(case, dict) or not isinstance(case.get("input"), dict) or not isinstance(case.get("expected"), dict):
                report.add(rel, "invalid_golden_tests", f"case {index}: needs an 'input' mapping and an 'expected' mapping")
                continue
            name = case.get("name") or f"case {index}"
            try:
                output = func(case["input"])
            except Exception as exc:  # noqa: BLE001
                report.add(rel, "golden_test_failed", f"{name}: raised {exc!r}")
                continue
            if not isinstance(output, dict):
                report.add(rel, "golden_test_failed", f"{name}: returned {type(output).__name__}, not a dict")
                continue
            for key, expected in case["expected"].items():
                if output.get(key) != expected:
                    report.add(rel, "golden_test_failed", f"{name}: {key} is {output.get(key)!r}, expected {expected!r}")


def validate_dag_folder(
    folder: Path,
    root: Path,
    dag_context: DagContext | None,
    tool_servers: dict[str, frozenset[str]],
    research_sources: frozenset[str],
    item_labels: ItemLabels,
    tracker: UniquenessTracker,
    report: Report,
) -> None:
    """Validate a DAG eval: eval.yml, the files its steps name, the step graph and the golden cases."""
    path = folder / EVAL_DAG_FILENAME
    rel = relative_to_root(path, root)
    spec = load_yaml_mapping(path, rel, report, code="invalid_eval_yaml")
    if spec is None:
        return
    schema = dag_context.eval_schema if dag_context else None
    if schema is not None:
        errors = sorted(schema.iter_errors(spec), key=lambda e: list(e.absolute_path))
        for error in errors:
            report.add(rel, "eval_schema_error", f"{describe_schema_error_location(error)}: {error.message}")
        if errors:
            return
    check_id_uniqueness(spec, rel, tracker, report)
    check_name_uniqueness(spec, rel, tracker, report)
    check_judge_frontmatter(spec, rel, report)
    check_research_grounding(spec, research_sources, rel, report)

    steps: dict = spec["steps"]
    ancestors = step_ancestors(steps, rel, report)
    python_steps: dict[str, tuple[Path, str]] = {}
    for step_id, step in steps.items():
        inputs = set((step.get("input") or {}).keys())
        allowed = ancestors.get(step_id, set()) if ancestors is not None else None
        for ref in list((step.get("input") or {}).values()) + collect_condition_refs(step.get("when")):
            check_step_reference(ref, step_id, steps, allowed, rel, report)
        if step.get("tools"):
            check_tool_references({"tools": step["tools"]}, tool_servers, rel, report)

        kind = step["type"]
        if kind == "llm":
            prompt = check_step_file(folder, root, step["prompt"], rel, step_id, report)
            if prompt is not None:
                check_prompt(prompt, root, inputs, report)
        elif kind == "decision":
            decision = check_step_file(folder, root, step["decision"], rel, step_id, report)
            if decision is not None:
                check_decision(decision, root, dag_context.decision_schema if dag_context else None, inputs, report)
        elif kind == "python":
            relative, function = step["function"].rsplit(":", 1)
            source = check_step_file(folder, root, relative, rel, step_id, report)
            if source is not None and check_python_step(source, root, function, report):
                python_steps[step_id] = (source, function)
        elif kind == "tool":
            check_tool_step(step_id, step, steps, allowed, tool_servers, rel, report)

        output = check_step_file(folder, root, step["output"], rel, step_id, report)
        if output is not None:
            output_rel = relative_to_root(output, root)
            validator = load_json_schema(output, output_rel, report)
            if validator is not None and kind == "llm":
                for where in find_type_lists(validator.schema):
                    report.add(output_rel, "nullable_type_list", f"{where}: write a nullable field as anyOf [{{type: ...}}, {{type: null}}], not a type list")

    verdict = spec["verdict"]
    reasoning = verdict.get("reasoning")
    verdict_refs = [verdict.get("applicable"), verdict.get("passed")] + (reasoning if isinstance(reasoning, list) else [reasoning])
    for ref in verdict_refs:
        if isinstance(ref, str):
            check_step_reference(ref, None, steps, None, rel, report)

    run_golden_tests(folder, root, python_steps, steps, report)

    if folder.parent.name == EXAMPLE_DIR:
        return  # the template has no labels entry of its own
    check_item_labels(folder.name, spec, item_labels, rel, report)


def main(argv: list[str]) -> int:
    root = Path(argv[1]).resolve() if len(argv) > 1 else Path.cwd()
    report = run(root)

    if report.ok:
        print(f"Content validation passed for {root}.")
        return 0

    print(f"Content validation found {len(report.problems)} problem(s) in {root}:\n")
    for problem in sorted(report.problems, key=lambda p: (p.path, p.message)):
        print(f"  - {problem.render()}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
