import json
from pathlib import Path

import jsonschema

from spe_autoimport.contracts import ExtractionResponse
from spe_autoimport.mapping import MappingCatalog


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
            jsonschema.Draft202012Validator(error).validate(content["example"])
            jsonschema.Draft202012Validator({**spec, "$ref": content["schema"]["$ref"]}).validate(content["example"])
    assert "503" in responses and "Retry-After" in responses["503"]["headers"]
    assert "security" not in spec
    multipart = spec["paths"]["/v1/imports"]["post"]["requestBody"]["content"]["multipart/form-data"]
    assert multipart["schema"]["properties"]["metadata"]["properties"]["document_order"]["uniqueItems"]
