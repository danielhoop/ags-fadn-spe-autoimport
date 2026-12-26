"""Final feature-only reduction of validated mapped observations."""
from collections import defaultdict
from decimal import Decimal
import json

from spe_autoimport.aggregation import _exact_sum
from spe_autoimport.contracts import RowKind


def client_result(result, *, include_evidence=False, documents=None):
    observations = {item.observation_id: item for item in result.observations}
    groups = defaultdict(dict)
    group_review = set()
    for feature in result.features:
        # Individual review flags prevent reduction without marking clean siblings.
        if feature.needs_review and any(reason != "Contributing observations require review."
                                        for reason in feature.review_reasons):
            group_review.add(feature.feature_nr)
        for ident in feature.observation_ids:
            groups[feature.feature_nr][ident] = observations[ident]

    def source(item):
        if item.normalized_amount is None and item.raw_amount is None:
            raise ValueError("Unavailable amount has no original text")
        value = {"row": item.raw_label, "col": item.column_header,
                 "amount": format(item.normalized_amount, "f") if item.normalized_amount is not None else None}
        if item.normalized_amount is None:
            value["raw_amount"] = item.raw_amount
        if include_evidence:
            refs = {"label": [], "amount": []}
            for ref in item.source_refs:
                location = result.source_locations.get(ref.source_id)
                if location is not None:
                    label, coordinates = location
                    refs["label" if label else "amount"].append(coordinates)
            value["source_refs"] = refs
        return value

    output = []
    mapped = set()
    for feature, items_by_id in sorted(groups.items()):
        items = list(items_by_id.values())
        mapped.update(items_by_id)
        keys = [("account", item.account_nr) if item.account_nr else
                ("label", item.raw_label.strip().casefold(), item.section_heading) for item in items]
        cells = [ref.cell_id for item in items for ref in item.source_refs if ref.cell_id]
        if (len(set(keys)) != len(keys) or len(set(cells)) != len(cells)
                or (len(items) > 1 and (
                    any(item.row_kind in {RowKind.TOTAL, RowKind.SUBTOTAL, RowKind.UNKNOWN} for item in items)
                    or (any(item.account_nr for item in items) and any(not item.account_nr for item in items))))):
            group_review.add(feature)
        review = feature in group_review or any(item.needs_review or item.normalized_amount is None
                                                or item.suspected_overlap_ids for item in items)
        if review:
            for item in items:
                entry = {"feature": feature, "value": item.normalized_amount, "source": [source(item)]}
                if feature in group_review or item.needs_review or item.normalized_amount is None or item.suspected_overlap_ids:
                    entry["needs_review"] = True
                output.append(entry)
        else:
            output.append({"feature": feature, "value": _exact_sum([item.normalized_amount for item in items]),
                           "source": [source(item) for item in items]})
    unmatched = [{"value": item.normalized_amount, "source": [source(item)], "needs_review": True}
                 for item in result.observations if item.observation_id not in mapped]
    payload = {"feature_level": output, "observation_level": unmatched}
    if documents is not None:
        payload["documents"] = documents
    if include_evidence and (result.needs_review or any(
        entry.get("needs_review") for entry in output + unmatched
    )):
        payload["needs_review"] = True
        if result.review_reasons:
            payload["review_reasons"] = list(result.review_reasons)
    from importlib.resources import files
    import jsonschema
    schema = json.loads(files("spe_autoimport").joinpath("schemas", "client-result.schema.json").read_text())
    jsonschema.Draft202012Validator(schema).validate(payload)
    return payload


def dumps_client_result(payload):
    """Encode Decimal as JSON numbers without converting through float."""
    def encode(value):
        if isinstance(value, Decimal):
            if not value.is_finite():
                raise ValueError("Non-finite financial value")
            return format(value, "f")
        if isinstance(value, dict):
            return "{" + ",".join(json.dumps(key) + ":" + encode(child) for key, child in value.items()) + "}"
        if isinstance(value, list):
            return "[" + ",".join(encode(child) for child in value) + "]"
        return json.dumps(value, ensure_ascii=False, allow_nan=False)
    return encode(payload)
