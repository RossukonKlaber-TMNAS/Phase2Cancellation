from __future__ import annotations

import copy
import json
from pathlib import Path

SAAS_PYTHON_BLOCK_IDENTIFIER = "PYTHON_3_14_CODE"
SUPERVISION_NORMALIZER_CODE = r'''
from typing import Any
from blocks.base_python_block import WFEngineTaskResult, Block, WFEngineTask
from blocks.types import BlockInputs

class CustomCodeBlockProxyInputs(BlockInputs):
    submission: Any
    decisions: Any = None


def process_task(
    proxy: Block, task: WFEngineTask[CustomCodeBlockProxyInputs]
) -> WFEngineTaskResult:
    inp = task.inputData
    return {"submission": inp.submission, "decisions": inp.decisions or {"selected_choices": []}}
'''


def build_salesforce_payload_block(submission: dict, decisions: dict, submission_record: dict) -> dict:
    import copy

    def map_source(source):
        return {
            "machine_transcription": "machine",
            "human_transcription": "human",
        }.get(source, source if source in {"supervision", "machine", "human"} else "machine")

    def flatten_field(field):
        name = (field.get("output_name") or field.get("field_name") or "")
        name = name.replace("\u200b", "").strip()
        if name == "Cancellation Effective Date":
            name = "POLICY CANCELLATION DATE"
        occurrence = field.get("occurrence_index") or 0
        field_name = name if occurrence == 0 else f"{name} {occurrence}"

        transcription = field.get("transcription")
        if isinstance(transcription, dict):
            raw_value = transcription.get("raw")
            raw = raw_value if isinstance(raw_value, str) else ""
            normalized = transcription.get("normalized")
            source = transcription.get("source")
        else:
            raw = transcription if isinstance(transcription, str) else ""
            normalized = field.get("transcription_normalized")
            source = field.get("transcription_source") or field.get("identification_source")

        if not isinstance(normalized, str):
            normalized = raw

        field_attributes = field.get("field_definition_attributes") or {}
        required = field.get("required")
        multiline = field.get("multiline")

        return {
            "id": field.get("id"),
            "output_name": name,
            "field_name": field_name,
            "occurrence_index": occurrence,
            "page_number": field.get("page_number") or 1,
            "identification_source": map_source(
                field.get("identification_source") or source
            ),
            "identification_confidence": field.get("identification_confidence") or "sure",
            "transcription": raw,
            "transcription_normalized": normalized,
            "transcription_source": map_source(source),
            "transcription_confidence": field.get("transcription_confidence") or "sure",
            "required": bool(
                field_attributes.get("required", False) if required is None else required
            ),
            "multiline": bool(
                field_attributes.get("multiline", False) if multiline is None else multiline
            ),
            "state": field.get("state", "complete"),
        }

    def transform_document(document):
        state = document.get("state") or document.get("status") or "complete"
        return {
            "id": document.get("id"),
            "exceptions": copy.deepcopy(document.get("exceptions") or []),
            "layout_kind": document.get("type") or document.get("layout_kind"),
            "layout_name": document.get("layout_name"),
            "layout_language": document.get("layout_language") or "en",
            "layout_tags": copy.deepcopy(document.get("layout_tags") or []),
            "layout_uuid": document.get("layout_uuid"),
            "layout_version_name": document.get("layout_version_name"),
            "layout_version_uuid": document.get("layout_version_uuid"),
            "metadata": copy.deepcopy(document.get("metadata") or {}),
            "pages": copy.deepcopy(document.get("pages") or []),
            "status": state,
            "document_fields": [
                flatten_field(field)
                for field in document.get("document_fields") or []
                if isinstance(field, dict)
            ],
            "tables": copy.deepcopy(
                document.get("tables") or document.get("document_tables") or []
            ),
            "state": state,
            "complete_time": document.get("complete_time"),
        }

    def decision_rows_for_document(document_id, first_id, existing_field_names):
        rows = []
        intent_count = 0
        occurrence_counts = {}
        existing_field_names = set(existing_field_names)
        has_transaction_decisions = False
        transaction_decision_fields = {
            "transaction_type_one": "Intent",
            "transaction_type_two": "Intent 1",
            "multiple_transaction_type": "Multiple Transaction Type",
            "cancellation_sub_type": "Transaction Type",
        }
        transaction_decision_field_names = {
            "transaction_type_one": "Intent",
            "transaction_type_two": "Intent 1",
            "multiple_transaction_type": "Multiple Transaction Type",
            "cancellation_sub_type": "Transaction Type",
        }
        choices = (
            (decisions.get("selected_choices") or [])
            if isinstance(decisions, dict)
            else []
        )

        for item in choices:
            if not isinstance(item, dict):
                continue
            selected_document_id = item.get("document_id")
            if selected_document_id is not None and selected_document_id != document_id:
                continue

            decision_choice = item.get("decision_choice") or {}
            decision = decision_choice.get("decision") or {}
            choice = decision_choice.get("choice") or {}
            decision_name = decision.get("name")
            choice_name = choice.get("name")
            if decision_name in transaction_decision_fields:
                has_transaction_decisions = True
            if not decision_name or choice_name is None:
                continue
            if isinstance(choice_name, str) and choice_name.strip().lower() in {
                "",
                "none",
                "__none__",
            }:
                continue

            if decision_name.startswith("intent_") and not decision_name.endswith("_pick"):
                intent_count += 1
                output_name = "Intent"
                field_name = f"Intent {intent_count}"
                occurrence = intent_count - 1
            else:
                output_name = (
                    transaction_decision_fields.get(decision_name)
                    or decision.get("title")
                    or decision_name.replace("_", " ").title()
                )
                occurrence = occurrence_counts.get(output_name, 0)
                occurrence_counts[output_name] = occurrence + 1
                base_field_name = (
                    transaction_decision_field_names.get(decision_name)
                    or output_name
                )
                field_name = (
                    base_field_name
                    if occurrence == 0
                    else f"{base_field_name} {occurrence}"
                )

            rows.append(
                {
                    "id": first_id,
                    "output_name": output_name,
                    "field_name": field_name,
                    "occurrence_index": occurrence,
                    "page_number": 1,
                    "identification_source": "supervision",
                    "identification_confidence": "sure",
                    "transcription": str(choice_name),
                    "transcription_normalized": str(choice_name),
                    "transcription_source": "supervision",
                    "transcription_confidence": "sure",
                    "required": False,
                    "multiline": False,
                    "state": "complete",
                }
            )
            first_id += 1
            existing_field_names.add(output_name)

        if has_transaction_decisions:
            for output_name, field_name in (
                ("Intent", "Transaction Type 1"),
                ("Intent 1", "Transaction Type 2"),
                ("Multiple Transaction Type", "Multiple Transaction Type"),
            ):
                if output_name in existing_field_names:
                    continue
                rows.append(
                    {
                        "id": first_id,
                        "output_name": output_name,
                        "field_name": field_name,
                        "occurrence_index": 0,
                        "page_number": 1,
                        "identification_source": "supervision",
                        "identification_confidence": "sure",
                        "transcription": "",
                        "transcription_normalized": "",
                        "transcription_source": "supervision",
                        "transcription_confidence": "sure",
                        "required": False,
                        "multiline": False,
                        "state": "complete",
                    }
                )
                first_id += 1

        return rows, first_id

    bootstrap_submission = submission_record.get("submission", submission_record)
    api_params = submission_record.get("api_params") or {}

    documents = []
    next_decision_id = 10_000_000
    for document in submission.get("documents") or []:
        output_document = transform_document(document)
        existing_field_names = {
            field.get(key)
            for field in output_document["document_fields"]
            for key in ("output_name", "field_name")
            if field.get(key)
        }
        decision_rows, next_decision_id = decision_rows_for_document(
            document.get("id"),
            next_decision_id,
            existing_field_names,
        )
        output_document["document_fields"].extend(decision_rows)

        layout_name = document.get("layout_name")
        lpr_received = (
            "Yes"
            if isinstance(layout_name, str)
            and "ACORD_35_CANCELLATION" in layout_name
            else "No"
        )
        output_document["document_fields"].append(
            {
                "id": next_decision_id,
                "output_name": "LPR Received",
                "field_name": "LPR Received",
                "occurrence_index": 0,
                "page_number": 1,
                "identification_source": "supervision",
                "identification_confidence": "sure",
                "transcription": lpr_received,
                "transcription_normalized": lpr_received,
                "transcription_source": "supervision",
                "transcription_confidence": "sure",
                "required": False,
                "multiline": False,
                "state": "complete",
            }
        )
        next_decision_id += 1

        documents.append(output_document)

    return {
        "id": bootstrap_submission.get("id") or submission.get("id"),
        "external_id": api_params.get("external_id")
        or submission_record.get("external_id"),
        "classification_review_needed": submission.get(
            "classification_review_needed", False
        ),
        "unassigned_pages": copy.deepcopy(submission.get("unassigned_pages") or []),
        "cases": copy.deepcopy(submission.get("cases") or []),
        "document_folders": copy.deepcopy(submission.get("document_folders") or []),
        "documents": documents,
    }


if __name__ == "__main__":
    input_path_sd = Path(__file__).with_name("SeeOutputCancellation_transaction_supervision.json")
    input_data_sd = json.loads(input_path_sd.read_text(encoding="utf-8"))
    input_path_sr = Path(__file__).with_name("SeeOutputEndorsemen_submission_bootstrap.json")
    input_data_sr = json.loads(input_path_sr.read_text(encoding="utf-8"))

    submission = copy.deepcopy(input_data_sd["submission"])
    submission["cases"] = input_data_sd.get("cases", [])
    payload = build_salesforce_payload_block(
        submission,
        input_data_sd["decisions"],
        input_data_sr["result"],
    )
    output_path = Path(__file__).with_name("TestSeeOutputCancellation_ build_salesforce_payload.json")
    output_path.write_text(
        json.dumps({"result": payload}, indent=4, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"Salesforce payload written to {output_path}")