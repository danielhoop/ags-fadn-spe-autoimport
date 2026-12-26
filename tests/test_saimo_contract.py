import json
from pathlib import Path
from copy import deepcopy

import jsonschema

from spe_autoimport.contracts import ExtractionResponse
from spe_autoimport.mapping import MappingCatalog


def test_request_schema_rejects_incompatible_inputs():
    root = Path(__file__).resolve().parents[1]
    spec = json.loads((root / 'doc/saimo-openapi.json').read_text(encoding='utf-8-sig'))
    rule = 'Multi-page PDFs are accepted. Pages within each PDF are processed in their original order.'
    assert rule in spec['paths']['/v1/imports']['post']['description']
    assert rule in (root / 'doc/saimo-http-contract.md').read_text(encoding='utf-8')
    schema = spec['paths']['/v1/imports']['post']['requestBody']['content']['multipart/form-data']['schema']
    validator = jsonschema.Draft202012Validator(schema)
    valid = {'metadata': {'import_id': 'i', 'farm_id': 'f', 'financial_year': 2024,
                          'document_order': ['first.pdf']}, 'documents': ['binary content']}
    assert validator.is_valid(valid)
    empty = deepcopy(valid)
    empty['documents'] = []
    duplicate = deepcopy(valid)
    duplicate['metadata']['document_order'] = ['first.pdf', 'first.pdf']
    missing = deepcopy(valid)
    del missing['metadata']['farm_id']
    missing_metadata = deepcopy(valid)
    del missing_metadata['metadata']
    for request in (empty, duplicate, missing, missing_metadata):
        assert not validator.is_valid(request)


def test_examples_and_contract():
    root = Path(__file__).resolve().parents[1]
    spec = json.loads((root / "doc/saimo-openapi.json").read_text(encoding="utf-8-sig"))
    final = json.loads((root / "src/spe_autoimport/schemas/final-result.schema.json").read_text(encoding="utf-8"))
    responses = spec["paths"]["/v1/imports"]["post"]["responses"]
    examples = responses["200"]["content"]["application/json"]["examples"]
    response_schema = responses["200"]["content"]["application/json"]["schema"]
    published = {**spec, "$ref": response_schema["$ref"]}
    client = json.loads((root / "src/spe_autoimport/schemas/client-result.schema.json").read_text())
    for example in examples.values():
        jsonschema.Draft202012Validator(client).validate(example["value"])
        jsonschema.Draft202012Validator(published).validate(example["value"])
    assert examples["clean"]["value"]["feature_level"][0]["value"] == 11
    assert len(examples["needs_review"]["value"]["feature_level"]) == 2
    error = spec["components"]["schemas"]["Error"]
    for status, response in responses.items():
        if status != "200":
            content = response["content"]["application/json"]
            if status != "409":
                jsonschema.Draft202012Validator(error).validate(content["example"])
            jsonschema.Draft202012Validator({**spec, "$ref": content["schema"]["$ref"]}).validate(content["example"])
    assert "503" in responses and "Retry-After" in responses["503"]["headers"]
    assert "security" not in spec
    multipart = spec["paths"]["/v1/imports"]["post"]["requestBody"]["content"]["multipart/form-data"]
    assert multipart["schema"]["properties"]["metadata"]["properties"]["document_order"]["uniqueItems"]

    invalid = {"feature_level": [{"feature": "a", "value": None,
                "source": [{"row": "x", "col": "y", "amount": None}]}], "observation_level": []}
    for schema in (client, published):
        validator = jsonschema.Draft202012Validator(schema)
        assert not validator.is_valid(invalid)
        invalid['feature_level'][0]['needs_review'] = True
        assert not validator.is_valid(invalid)
        invalid['feature_level'][0]['source'][0]['raw_amount'] = 'unreadable'
        assert validator.is_valid(invalid)
        del invalid['feature_level'][0]['source'][0]['raw_amount']
        del invalid['feature_level'][0]['needs_review']

    for schema in (client, published):
        validator = jsonschema.Draft202012Validator(schema)
        for level in ('feature_level', 'observation_level'):
            entry = {'value': 1, 'source': [{'row': 'x', 'col': 'y',
                                             'amount': None, 'raw_amount': '?'}]}
            entry.update({'feature': 'a'} if level == 'feature_level' else {'needs_review': True})
            payload = {'feature_level': [], 'observation_level': []}
            payload[level].append(entry)
            assert not validator.is_valid(payload)
            entry['value'] = None
            entry['needs_review'] = True
            entry['source'][0]['raw_amount'] = None
            assert not validator.is_valid(payload)
            entry['source'][0]['raw_amount'] = '?'
            assert validator.is_valid(payload)
