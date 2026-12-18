"""Builds two HS V44 flows for the Cancellation Transaction Type.

Architecture (per HS team guidance):

    1. **Core subflow** (`dropdown_core.json`): standard IDP pipeline
       (classification -> identification -> transcription) followed by our
       custom supervision task that captures cancellation intents. Roles default
       to ['supporting', 'idp_core'] so it can be assigned as the IDP Core
       implementation inside the wrapper.

    2. **Wrapper flow** (`dropdown_wrapper.json`): top-level entry point.
       Roles=['idp'] so HS shows the flow page with the Live toggle. Contains
       SubmissionBootstrap -> IDPCoreBlock -> SubmissionComplete. The
       IDPCoreBlock delegates to whichever subflow has role 'idp_core' that
       the user picks in HS Studio (our `dropdown_core` flow).

Import order in HS:
    1. Import `dropdown_core.json`
    2. Import `dropdown_wrapper.json`
    3. Open the wrapper -> set its IDP Core block to point to `dropdown_core`
    4. Attach Layout Release on the wrapper
    5. Toggle wrapper to Live

Run:  python build_flow.py
Output: dropdown_core.json, dropdown_wrapper.json
After that Run : refactor_export.py
"""
from __future__ import annotations

import json
import sys
import copy
from datetime import datetime
from pathlib import Path
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile

from flows_sdk.flows import Flow
from flows_sdk.utils import workflow_input
from flows_sdk.blocks import PythonBlock, Routing
from flows_sdk.implementations.idp_v41 import idp_blocks as ib
from flows_sdk.implementations.idp_v41 import idp_values as iv
from flows_sdk.implementations.idp_v44.idp_blocks import ManualClassificationBlock
from flows_sdk.implementations.idp_v44 import idp_blocks as v44_blocks
from code_blocks.build_salesforce_payload_block import build_salesforce_payload_block

# Stable UUIDs so rebuilds don't churn the file (and so HS treats re-imports
# as new versions of the same flow rather than creating new flows).

CORE_FLOW_UUID = UUID("b87e2988-f94c-4642-b298-16fed14109d5")
WRAPPER_FLOW_UUID = UUID("2271e1ef-82d9-4bb6-8b60-8e7f9cf3bb4c")

# Transaction Type per-slot dropdown. `const` is the value persisted by
# Supervision (and sent to Salesforce); `title` is the label shown to the
# keyer. Consts stay CamelCase (no spaces) per client contract.

CANCELLATION_SUB_TYPE_SCHEMA_ONEOF = [
    {"const": "None", "title": "-- None --"},
    {"const": "Flat_Cancellation", "title": "Flat Cancellation"},
    {"const": "Mid_Term_Cancellation", "title": "Mid-Term Cancellation"},
]

TRANSACTION_TYPE_ONE_SCHEMA_ONEOF = [
    {"const": "None", "title": "-- None --"},
    {"const": "Cancellation", "title": "Cancellation"},
    {"const": "Endorsement", "title": "Endorsement"},
    {"const": "Exception", "title": "Exception"},
]
TRANSACTION_TYPE_TWO_SCHEMA_ONEOF = [
    {"const": "None", "title": "-- None --"},
    {"const": "Cancellation", "title": "Cancellation"},
    {"const": "Endorsement", "title": "Endorsement"},
    {"const": "Exception", "title": "Exception"},
]

CORE_FLOW_IDENTIFIER = "CANCELLATION_CUSTOM_CORE_V44"
WRAPPER_FLOW_IDENTIFIER = "DROPDOWN_TRANSACTION_TYPE_WRAPPER"
SAAS_PYTHON_BLOCK_VERSION = PythonBlock.SupportedPythonBlockPythonVersion.PYTHON_3_14
SAAS_PYTHON_BLOCK_IDENTIFIER = "PYTHON_3_14_CODE"

# --------------------------------------------------------------------------- #
# Dynamic supervision template builder (runs as a PythonBlock at flow time)
# --------------------------------------------------------------------------- #

def _build_dynamic_template(
    submission,
    hs_base_url=None,
    transaction_type_one_oneof=None,
    transaction_type_two_oneof=None,
    cancellation_sub_type=None,
):
    """Build a minimal custom-supervision template: only the per-slot transaction
    decision dropdowns. A banner row at the top renders a link back to the
    Hyperscience submission detail page so reviewers can open the source
    submission (and all attached documents) in a new tab.

    The submission and field-name inputs are accepted for backward-
    compatibility with the PythonBlock input contract but are unused.
    """

    # Resolve submission id and full link URL (defensive against missing keys).
    sub_id = None
    if isinstance(submission, dict):
        sub_id = submission.get("id") or submission.get("submission_id")
    base_url = (hs_base_url or "").rstrip("/")
    link_url = (
        f"{base_url}/submissions/{sub_id}"
        if base_url and sub_id is not None
        else None
    )

    inputs = []
    groups = []

    # Top banner: a transcription component whose visible TITLE carries the
    # full submission URL as selectable plain text. HS populates the input
    # box from ``data_identifier`` (not from ``value``), so the box itself
    # will render empty -- but the URL printed in the title is selectable
    # for copy/paste. HS still requires a well-formed UUID in
    # ``data_identifier`` even for display-only components, so we pass the
    # nil UUID.
    # Top banner: a decision component with a single "Acknowledge" option.
    # The decision component's title renders as a full-width label that
    # wraps, so we put the full submission URL in the title. The dropdown
    # below is functionally a no-op (single option, pre-selected) but is
    # the only HS component type whose label reliably wraps long text.

    # Transaction Type dropdown: required reviewer selection that drives the
    # 'Transaction Type' field on the downstream Salesforce payload.
    tx_one_oneof = transaction_type_one_oneof or [
        {"const": "Cancellation", "title": "Cancellation"},
        {"const": "Endorsement", "title": "Endorsement"},
        {"const": "Exception", "title": "Exception"},
    ]
    tx_two_oneof = transaction_type_two_oneof or [
        {"const": "Cancellation", "title": "Cancellation"},
        {"const": "Endorsement", "title": "Endorsement"},
        {"const": "Exception", "title": "Exception"},
    ]
    inputs.append({
        "name": "transaction_type_one",
        "type": "decision",
        "title": "Transaction Type 1",
        "relation": {"type": "document"},
        "required": True,
        "schema": {"oneOf": tx_one_oneof},
    })

    inputs.append({
            "name": "transaction_type_two",
            "type": "decision",
            "title": "Transaction Type 2",
            "relation": {"type": "document"},
            "required": True,
            "schema": {"oneOf": tx_two_oneof},
        })
    
    inputs.append({
        "name": "multiple_transaction_type",
        "type": "decision",
        "title": "Multiple Transaction Type",
        "relation": {"type": "document"},
        "schema": {
            "oneOf": [
                {"const": "True", "title": "True"},
                {"const": "False", "title": "False"},
            ]
        },
    })
 
    inputs.append({
        "name": "cancellation_sub_type",
        "type": "decision",
        "title": "Cancellation Sub-Type",
        "relation": {"type": "document"},
        "schema": {"oneOf": cancellation_sub_type},
    })

    groups.append({"title": "", "fields": ["transaction_type_one","transaction_type_two", "multiple_transaction_type","cancellation_sub_type"]})
    

    action = {
        "name": "cancellation_transaction_type", 
        "display": "Cancellation Transaction Type",
        "input": inputs,
        "ui": {"groups": groups},
    }
    if link_url:
        # Some HS UI versions render the action description prominently near
        # the task header; this is a belt-and-braces second placement for the
        # link in case the banner component is collapsed.
        action["description"] = f"Submission link: {link_url}"

    return [
        {
            "name": "three_column_template",
            "version": "1.0",
            "thumbnail": {"group_by_document": True, "group_by_case": True},
            "action": [action],
        }
    ]

# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def _sanitize_top_input(d):
    """Replace self-referential ``${workflow.input.X}`` strings with None so HS
    treats them as user-fillable rather than trying to resolve them at the
    flow level (which causes 'Invalid value for field data type' errors).
    """
    out = {}
    for k, v in d.items():
        if isinstance(v, str) and v.startswith("${workflow.input."):
            out[k] = None
        else:
            out[k] = v
    return out


def _route_after_manual_classification(submission):
    if not isinstance(submission, dict):
        raise TypeError("Manual classification must return a submission object.")

    documents = submission.get("documents")
    if not isinstance(documents, list):
        raise ValueError("Manual classification submission must contain a documents list.")

    return "has_classified_documents" if documents else "no_classified_documents"


def _prepare_salesforce_payload_inputs(submission, decisions):
    return {"submission": submission, "decisions": decisions}


# --------------------------------------------------------------------------- #
# Core subflow: standard IDP pipeline + custom supervision
# --------------------------------------------------------------------------- #

def build_core_flow() -> Flow:
    bootstrap = ib.SubmissionBootstrapBlock(reference_name="submission_bootstrap")

    machine_classification = ib.MachineClassificationBlock(
        reference_name="machine_classification",
        submission=bootstrap.output("submission"),
        api_params=bootstrap.output("api_params"),
    )

    manual_classification = ManualClassificationBlock(
        reference_name="manual_classification",
        submission=machine_classification.output("submission"),
        api_params=bootstrap.output("api_params"),
    )

    machine_identification = ib.MachineIdentificationBlock(
        reference_name="machine_identification",
        submission=manual_classification.output("submission"),
        api_params=bootstrap.output("api_params"),
        manual_field_id_enabled=False,
    )

    manual_identification = ib.ManualIdentificationBlock(
        reference_name="manual_identification",
        submission=machine_identification.output("submission"),
        api_params=bootstrap.output("api_params"),
        manual_field_id_enabled=False,
    )

    machine_transcription = ib.MachineTranscriptionBlock(
        reference_name="machine_transcription",
        submission=manual_identification.output("submission"),
        api_params=bootstrap.output("api_params"),
    )
    # TODO Should we create a condition to have a manual_transcription only for a date effece and policy number of LPR?
    manual_transcription = ib.ManualTranscriptionBlock(
        reference_name="manual_transcription",
        submission=machine_transcription.output("submission"),
        api_params=bootstrap.output("api_params"),
    )
    build_template = PythonBlock(
        reference_name="build_supervision_template",
        code=_build_dynamic_template,
        python_version=SAAS_PYTHON_BLOCK_VERSION,
        code_input={
            "submission": manual_transcription.output("submission"),
            # Identify policy / effective-date fields by their layout field
            # *name* (case-insensitive, zero-width-space tolerant). Names are
            # stable across HS environments; UUIDs are not. Add any layout
            # variants your tenant uses here.
            # "policy_field_names": POLICY_FIELD_NAMES,
            # "date_field_names": DATE_FIELD_NAMES,
            # Base URL of the HS tenant; used by the runtime template to
            # render a copyable link back to the submission detail page.
            "hs_base_url": "${workflow.input.hs_base_url}",
            "transaction_type_one_oneof": TRANSACTION_TYPE_ONE_SCHEMA_ONEOF,
            "transaction_type_two_oneof": TRANSACTION_TYPE_TWO_SCHEMA_ONEOF,
            "cancellation_sub_type": CANCELLATION_SUB_TYPE_SCHEMA_ONEOF,
        },
    )
    
    transaction_supervision = ib.IdpCustomSupervisionBlock(
        reference_name="transaction_supervision",
        submission=manual_transcription.output("submission"),
        task_purpose="capture_transcription",
        supervision_template=build_template.output(),
    )

    classification_route = PythonBlock(
        reference_name="route_after_manual_classification",
        code=_route_after_manual_classification,
        python_version=SAAS_PYTHON_BLOCK_VERSION,
        code_input={"submission": manual_classification.output("submission")},
    )

    classified_payload_inputs = PythonBlock(
        reference_name="prepare_classified_salesforce_payload",
        code=_prepare_salesforce_payload_inputs,
        python_version=SAAS_PYTHON_BLOCK_VERSION,
        code_input={
            "submission": transaction_supervision.output("submission"),
            "decisions": transaction_supervision.output("decisions"),
        },
    )

    unclassified_payload_inputs = PythonBlock(
        reference_name="prepare_unclassified_salesforce_payload",
        code=_prepare_salesforce_payload_inputs,
        python_version=SAAS_PYTHON_BLOCK_VERSION,
        code_input={
            "submission": manual_classification.output("submission"),
            "decisions": {"selected_choices": []},
        },
    )

    classification_routing = Routing(
        reference_name="classification_routing",
        decision=classification_route.output(),
        branches=[
            Routing.Branch(
                case="has_classified_documents",
                blocks=[
                    machine_identification,
                    manual_identification,
                    machine_transcription,
                    manual_transcription,
                    build_template,
                    transaction_supervision,
                    classified_payload_inputs,
                ],
                label="Continue document processing",
                output="prepare_classified_salesforce_payload",
            ),
            Routing.Branch(
                case="no_classified_documents",
                blocks=[unclassified_payload_inputs],
                label="Skip document processing",
                output="prepare_unclassified_salesforce_payload",
            ),
        ],
        title="Route classified submissions",
        description=(
            "Continue identification and supervision when documents were classified; "
            "otherwise send the submission directly to the Salesforce payload step."
        ),
    )

    salesforce_payload_block = PythonBlock(
        reference_name="build_salesforce_payload",
        code=build_salesforce_payload_block,
        python_version=SAAS_PYTHON_BLOCK_VERSION,
        code_input={
            "submission": classification_routing.output("result.submission"),
            "decisions": classification_routing.output("result.decisions"),
            "submission_record": bootstrap.output(),
        },
    )

    complete = ib.SubmissionCompleteBlock(
        reference_name="complete",
        submission=salesforce_payload_block.output(),
    )

    # Default IDPCoreManifest roles are ['supporting', 'idp_core'] which is
    # exactly what we want for a subflow.
    return Flow(
        uuid=CORE_FLOW_UUID,
        owner_email="flows.sdk@hyperscience.com",
        title="Cancellation Custom Core Flow_V44",
        description=(
            "IDP Core subflow: standard pipeline (classification -> "
            "identification -> transcription) + custom supervision that "
            "captures cancellation transaction type per document."
        ),
        manifest=iv.IDPCoreManifest(flow_identifier=CORE_FLOW_IDENTIFIER),
        blocks=[
            bootstrap,
            machine_classification,
            manual_classification,
            classification_route,
            classification_routing,
            salesforce_payload_block,
            complete,
        ],
        input=_sanitize_top_input(iv.get_idp_wf_inputs(iv.get_idp_wf_config())),
    )


# --------------------------------------------------------------------------- #
# Wrapper flow: top-level, delegates to the core subflow
# --------------------------------------------------------------------------- #

def build_wrapper_flow() -> Flow:
    idp_wf_config = iv.get_idp_wf_config()

    # IDPCoreBlock delegates to whichever flow has role 'idp_core' that the
    # user selects in HS Studio. We default the identifier to our core flow
    # so it picks up correctly on import; users can switch via the UI.
    #
    # IDPCoreBlock by default does NOT pass `submission` to the subflow, but
    # the subflow's SubmissionBootstrapBlock reads ${workflow.input.submission}.
    # Without it the subflow fails with "NoneType has no attribute 'get'".
    # Pass it explicitly via additional_inputs.
    idp_core = ib.IDPCoreBlock(
        idp_wf_config=idp_wf_config,
        identifier=CORE_FLOW_IDENTIFIER,
        additional_inputs={
            iv.Inputs.Submission: workflow_input(iv.Inputs.Submission),
        },
    )

    # We need a top-level (roles=['idp']) flow that ALSO declares all the
    # IDP workflow inputs in its manifest (so HS forwards trigger/submission
    # and all settings into the subflow). Neither IDPWrapperManifest (declares
    # only layout_release_uuid) nor IDPCoreManifest (forces supporting/idp_core
    # roles) does both. Workaround: build with IDPCoreManifest (full parameter
    # set) and patch roles + add a 'submission' parameter post-render.
    return Flow(
        uuid=WRAPPER_FLOW_UUID,
        owner_email="flows.sdk@hyperscience.com",
        title="Cancellation Automation Dev Sample - PERF TEST",
        description=(
            "Top-level wrapper for the Cancellation Custom Core Flow. "
            "Delegates document processing + Transaction Type supervision to the "
            "DROPDOWN_TRANSACTION_TYPE_CORE subflow."
        ),
        manifest=iv.IDPCoreManifest(flow_identifier=WRAPPER_FLOW_IDENTIFIER),
        blocks=[idp_core],
        input=_sanitize_top_input(iv.get_idp_wf_inputs(idp_wf_config)),
    )


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #

def _wrapper_triggers():
    """A 'triggers' section is required for top-level (idp) flows so HS knows
    to expose an input connector and populate $trigger / submission. Without
    it, submissions never reach the bootstrap block and downstream tasks
    crash with 'NoneType has no attribute get'.

    Replicates the standard IDP input connector manifest used by stock IDP
    flows so users can upload via the HS UI / API.
    """
    return {
        "title": "Inputs",
        "description": (
            "Ingest submission data from an external source, and trigger "
            "submission processing"
        ),
        "reference_name": "triggers",
        "api_params_manifest": {
            "input": [
                {
                    "name": "restrictions",
                    "type": "TaskRestrictions",
                    "title": "Task Restrictions",
                    "description": (
                        "Supervision tasks for submissions created via this "
                        "input connection will only be accessible to users "
                        "associated with the specified Task Restrictions."
                    ),
                    "value": [],
                    "optional": True,
                },
                {
                    "name": "goal_time_rule",
                    "type": "GoalTimeRule",
                    "title": "Submission Processing Deadline",
                    "description": (
                        "Dynamic processing deadline for submissions coming "
                        "via this connection. This will impact how manual "
                        "tasks get prioritized in the Work Queue."
                    ),
                    "value": None,
                    "optional": True,
                },
                {
                    "name": "layout_uuid",
                    "type": "LayoutUUID",
                    "title": "Layout UUID",
                    "description": (
                        "The UUID of a Semi-Structured layout that's part of "
                        "an active release can be specified. When specified, "
                        "all submitted pages in the request will be matched "
                        "to it and machine page classification will be "
                        "skipped."
                    ),
                    "value": None,
                    "optional": True,
                },
                {
                    "name": "fallback_layout_uuid",
                    "type": "LayoutUUID",
                    "title": "Fallback Layout UUID",
                    "description": (
                        "The UUID of a Semi-Structured layout that's part of "
                        "an active release can be specified. When specified "
                        "only pages that are not matched to a live Structured "
                        "layout in the request will be matched to the "
                        "specified Semi-structured layout."
                    ),
                    "value": None,
                    "optional": True,
                },
                {
                    "name": "source_routing_tag_comma_separated",
                    "type": "string",
                    "title": "Source Tags",
                    "description": (
                        "Comma-separated values. Source tags can be used to "
                        "filter what status change notifications are sent to "
                        "each output connection."
                    ),
                    "value": None,
                    "optional": True,
                },
                {
                    "name": "machine_only",
                    "type": "boolean",
                    "title": "Machine Only",
                    "description": (
                        "Process the submission using an automated flow only."
                    ),
                    "value": False,
                },
                {
                    "name": "single_document_per_page",
                    "type": "boolean",
                    "title": "Single Document Per Page",
                    "description": (
                        "Force creation of separate documents for each "
                        "uploaded page in each file."
                    ),
                    "value": False,
                },
            ],
            "ui": {
                "groups": [
                    {
                        "title": "Submission Processing Settings",
                        "fields": [
                            "restrictions",
                            "goal_time_rule",
                            "layout_uuid",
                            "fallback_layout_uuid",
                            "source_routing_tag_comma_separated",
                            "machine_only",
                            "single_document_per_page",
                        ],
                    }
                ]
            },
        },
        "blocks": [],
    }


def _write(flow: Flow, filename: str, role_override: list | None = None,
           extra_inputs: list | None = None,
           inject_triggers: bool = False) -> Path:
    rendered = flow.render()
    if role_override is not None:
        rendered["manifest"]["roles"] = role_override
    else:
        # Sort default roles for deterministic output across rebuilds.
        rendered["manifest"]["roles"] = sorted(rendered["manifest"].get("roles", []))
    if extra_inputs:
        existing_names = {p.get("name") for p in rendered["manifest"].get("input", [])}
        for p in extra_inputs:
            if p["name"] not in existing_names:
                rendered["manifest"].setdefault("input", []).append(p)
    if inject_triggers and "triggers" not in rendered:
        rendered["triggers"] = _wrapper_triggers()
    out_path = Path(__file__).with_name(filename)
    out_path.write_text(json.dumps(rendered, indent=2), encoding="utf-8")
    return out_path

def _recompile_python_block_identifiers(flow: dict) -> int:
    """Set pre-3.14 Python blocks to the V44 SaaS Python 3.14 identifier."""
    changed = 0
    unsupported_identifiers = {
        "PYTHON_CODE",
        "PYTHON_3_11_CODE",
        "PYTHON_3_12_CODE",
        "PYTHON_3_13_CODE",
    }

    def visit(blocks):
        nonlocal changed
        if not isinstance(blocks, list):
            return
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if block.get("identifier") in unsupported_identifiers:
                block["identifier"] = SAAS_PYTHON_BLOCK_IDENTIFIER
                print("identifier : ",block["identifier"])
                changed += 1
            visit(block.get("blocks"))
            for branch in block.get("branches", []):
                if isinstance(branch, dict):
                    visit(branch.get("blocks"))

    visit(flow.get("blocks"))
    return changed

def build_core_with_supported_manual_classification(core: dict) -> dict:
    import copy

    upgraded = copy.deepcopy(core)
    nodes = [block for block in upgraded.get("blocks", [])
             if block.get("reference_name") == "manual_classification"]
    if len(nodes) != 1:
        raise ValueError("Expected exactly one manual_classification node.")
    node = nodes[0]
    if node.get("identifier") not in {"MANUAL_CLASSIFICATION_5", "MANUAL_CLASSIFICATION_7"}:
        raise ValueError("Unexpected manual classification block identifier.")
    node["identifier"] = ManualClassificationBlock.IDENTIFIER
    node["input"].setdefault("nlc_metadata", None)
    return upgraded

def build_core_with_supported_supervision(core: dict) -> dict:
    import copy

    upgraded = copy.deepcopy(core)
    replacements = {
        "MANUAL_IDENTIFICATION_5": v44_blocks.ManualIdentificationBlock.IDENTIFIER,
        "MANUAL_TRANSCRIPTION_5": v44_blocks.ManualTranscriptionBlock.IDENTIFIER,
        "IDP_CUSTOM_SUPERVISION_2": v44_blocks.IdpCustomSupervisionBlock.IDENTIFIER,
    }

    def visit(blocks):
        for block in blocks:
            identifier = block.get("identifier")
            if identifier in replacements:
                block["identifier"] = replacements[identifier]
            if block.get("identifier") == v44_blocks.ManualTranscriptionBlock.IDENTIFIER:
                defaults = {
                    "address_parsing_enabled": False,
                    "address_parser_api_provider": "none",
                    "address_parser_api_key": None,
                    "address_parser_api_options": None,
                }
                for key, value in defaults.items():
                    block["input"].setdefault(key, value)
            visit(block.get("blocks", []))
            for branch in block.get("branches", []):
                visit(branch.get("blocks", []))

    visit(upgraded.get("blocks", []))
    return upgraded

def regenerate_supported_manual_classification(core_path: Path, *, supervision: bool = False) -> Path:
    core_path = core_path.resolve()
    core = json.loads(core_path.read_text(encoding="utf-8"))
    upgraded = (build_core_with_supported_supervision(core) if supervision
                else build_core_with_supported_manual_classification(core))
    if upgraded == core:
        return core_path
    backup_dir = Path(__file__).resolve().parent / "archive" / "flow_exports"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    with ZipFile(backup_dir / f"manual_classification_backup_{stamp}.zip", "w", ZIP_DEFLATED) as backup:
        backup.write(core_path, core_path.name)
    core_temp = core_path.with_suffix(core_path.suffix + ".tmp")
    try:
        core_temp.write_text(json.dumps(upgraded, indent=2), encoding="utf-8")
        core_temp.replace(core_path)
    finally:
        core_temp.unlink(missing_ok=True)
    return core_path

def migrate_saas_v44_python_runtime(
    core_path: Path,
    wrapper_path: Path,
    backup_dir: Path | None = None,
    additional_paths: list[Path] | None = None,
) -> tuple[Path, Path, int]:
    """Recompile pre-3.14 Python block identifiers in one export set.

    A timestamped rollback ZIP is created before active exports are replaced.
    Other block identifiers and flow structure are left unchanged.
    """
    core_path = core_path.resolve()
    wrapper_path = wrapper_path.resolve()
    if core_path == wrapper_path:
        raise ValueError("Core and wrapper paths must be different files.")

    core = json.loads(core_path.read_text(encoding="utf-8"))
    wrapper = json.loads(wrapper_path.read_text(encoding="utf-8"))
    # if core.get("title") != "Endorsement Custom Core Flow_V41":
    #     raise ValueError("Core source is not Endorsement Custom Core Flow_V41.")
    # if not str(wrapper.get("title", "")).startswith("Endorsement Automation"):
    #         raise ValueError("Wrapper source is not an Endorsement Automation flow.")
    if core.get("title") != "Cancellation Custom Core Flow_V44":
            raise ValueError("Core source is not Cancellation Custom Core Flow_V44.")
    if not str(wrapper.get("title", "")).startswith("Cancellation Automation"):
        raise ValueError("Wrapper source is not an Cancellation Automation flow.")

    flows = {core_path: core, wrapper_path: wrapper}
    for path in additional_paths or []:
        path = path.resolve()
        if path in flows:
            raise ValueError("Additional flow paths must be distinct from core and wrapper paths.")
        flows[path] = json.loads(path.read_text(encoding="utf-8"))

    total = sum(_recompile_python_block_identifiers(flow) for flow in flows.values())
    if total == 0:
        return core_path, wrapper_path, 0

    backup_dir = backup_dir or Path(__file__).resolve().parent / "archive" / "flow_exports"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = backup_dir / f"saas_v44_python_runtime_backup_{stamp}.zip"
    with ZipFile(backup_path, "w", ZIP_DEFLATED) as backup:
        for path in flows:
            backup.write(path, path.name)

    temp_paths = []
    try:
        for path, flow in flows.items():
            temp_path = path.with_suffix(path.suffix + ".tmp")
            temp_path.write_text(json.dumps(flow, indent=2), encoding="utf-8")
            temp_paths.append((temp_path, path))
        for temp_path, path in temp_paths:
            temp_path.replace(path)
    finally:
        for temp_path, _ in temp_paths:
            temp_path.unlink(missing_ok=True)

    return core_path, wrapper_path, total

def main() -> None:
    if sys.argv[1:]:
        import argparse

        parser = argparse.ArgumentParser(description="Build Hyperscience flows")
        parser.add_argument("--supported-manual-classification", action="store_true")
        parser.add_argument("--supported-supervision", action="store_true")
        parser.add_argument("--core-source", type=Path, required=True)
        parser.add_argument("--saas-v44-python-runtime", action="store_true")
        parser.add_argument("--wrapper-source", type=Path)
        parser.add_argument("--additional-flow-source", action="append", type=Path, default=[])
        args = parser.parse_args()
        if args.supported_supervision:
            print(f"Updated core: {regenerate_supported_manual_classification(args.core_source, supervision=True)}")
            return
        if args.supported_manual_classification:
            print(f"Updated core: {regenerate_supported_manual_classification(args.core_source)}")
            return
        if args.saas_v44_python_runtime:
            if args.wrapper_source is None:
                parser.error("--wrapper-source is required with --saas-v44-python-runtime")
            core_path, wrapper_path, block_count = migrate_saas_v44_python_runtime(
                args.core_source, args.wrapper_source,
                additional_paths=args.additional_flow_source,
            )
            if block_count:
                print(f"Recompiled {block_count} Python block(s) to {SAAS_PYTHON_BLOCK_IDENTIFIER}.")
                print("A rollback ZIP was saved under archive/flow_exports.")
            else:
                print(f"Core and wrapper already use {SAAS_PYTHON_BLOCK_IDENTIFIER}; no files changed.")
            print(f"Core: {core_path}")
            print(f"Wrapper: {wrapper_path}")
            return
        # if not args.core_intents_only:
        #     parser.error("Use --core-intents-only or --saas-v44-python-runtime with options")
        if args.core_source is None:
            parser.error("--core-source must identify the approved core baseline JSON")
    
        # core_path = regenerate_core_intents(args.core_source)
        # print(f"Regenerated the single selected core flow: {core_path}")
        
        print("The wrapper was not regenerated.")
        return

    core_path = _write(
        build_core_flow(),
        "dropdown_core.json",
        # Strip 'read_only' so HS UI lets us edit settings (e.g. toggle
        # Manual Identification Supervision) on the core flow directly.
        # 'supporting' + 'idp_core' are mandatory for IDPCoreManifest.
        role_override=["supporting", "idp_core"],
        extra_inputs=[
            # Core's bootstrap reads ${workflow.input.submission}, so the
            # subflow manifest must declare it (otherwise HS reports
            # "Input key submission not present in dropdown_transaction_type_core
            # manifest" when the wrapper passes it down).
            {
                "name": "submission",
                "type": "object",
                "title": "Submission",
                "optional": True,
            }
        ],
    )
    # Wrapper: force top-level roles + ensure 'submission' is declared as a
    # manifest input so HS routes the submission object into the subflow.
    wrapper_path = _write(
        build_wrapper_flow(),
        "dropdown_wrapper.json",
        role_override=["idp"],
        extra_inputs=[
            {
                "name": "submission",
                "type": "object",
                "title": "Submission",
                "optional": True,
            }
        ],
        inject_triggers=True,
    )

    print(f"Wrote {core_path.name}    (subflow,   roles=[supporting, idp_core])")
    print(f"Wrote {wrapper_path.name} (top-level, roles=[idp])")
    print()
    print("Import order in HS:")
    print("  1. Import dropdown_core.json")
    print("  2. Import dropdown_wrapper.json")
    print("  3. Open the wrapper -> 'Start Document Processing Subflow' block ->")
    print("     pick 'Drop Down Transaction Type Capture - Core' as IDP Core")
    print("  4. Attach Layout Release on the wrapper, then toggle Live")
    print()
    print("Custom supervision data identifiers (already created in HS Studio):")
    # for k, v in DATA_IDENTIFIERS.items():
    #     print(f"  {k:24s} -> {v}")


if __name__ == "__main__":
    main()
