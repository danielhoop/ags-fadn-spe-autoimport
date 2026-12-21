# Import API request and response

## Quick smoke test

From the repository root, start the server in one terminal. Follow the
[server setup and startup guide](saimo-http-contract.md) to install dependencies,
prepare model assets, and configure `API_KEY_SPE` first.

Windows PowerShell:

```powershell
.\.venv\Scripts\python.exe -m spe_autoimport.http
```

Linux or WSL:

```bash
./.venv-wsl/bin/python -m spe_autoimport.http
```

In a second terminal, also from the repository root, send the sample PDF.
`document_order` contains the uploaded filename, while the path after `@`
tells curl where to find the file on your filesystem.

Windows PowerShell:

```powershell
$metadataFile = "smoke-metadata-$([guid]::NewGuid().ToString('N')).json"
try {
  [System.IO.File]::WriteAllText($metadataFile, '{"import_id":"smoke-1","farm_id":"farm-1","financial_year":2024,"document_order":["Agro-Office.pdf"]}')
  curl.exe -i -X POST http://localhost:8000/v1/imports `
    -F "metadata=<$metadataFile;type=application/json" `
    -F 'documents=@tests\data\abschluesse\Agro-Office.pdf;type=application/pdf'
} finally {
  Remove-Item -LiteralPath $metadataFile
}
```

The temporary file preserves the JSON quotes when PowerShell passes arguments
to `curl.exe`; `<` sends its contents as a form field, not as a file upload.

Linux or WSL:

```bash
curl -i -X POST http://localhost:8000/v1/imports \
  -F 'metadata={"import_id":"smoke-1","farm_id":"farm-1","financial_year":2024,"document_order":["Agro-Office.pdf"]};type=application/json' \
  -F 'documents=@tests/data/abschluesse/Agro-Office.pdf;type=application/pdf'
```

The request waits for processing and returns HTTP 200 with a JSON result when
successful. Use the actual farm and financial year for a real import; these
smoke-test metadata values are examples.

## Request

`POST /v1/imports` processes the documents for one farm and financial year.
Send a `multipart/form-data` request containing:

- One `metadata` part with content type `application/json`. It contains
  nonempty `import_id` and `farm_id` strings, an integer `financial_year`
  from 1900 to 2200, and `document_order`, an array of filenames.
- One or more `documents` file parts, each with a unique, nonempty filename
  and content type `application/pdf`, `image/png`, or `image/jpeg`.
  `document_order` must list every uploaded filename exactly once, matching
  case; it controls processing order independently of multipart part order.
  Pages in a PDF are processed in their original order.

## Successful response

A completed import returns HTTP 200 and JSON. Both arrays are always present:

```json
{
  "feature_level": [
    {
      "feature": "P410_1100_21000",
      "value": 2558.95,
      "source": [
        {
          "row": "1000 Kasse",
          "col": "Berichtsjahr 2024",
          "amount": "2558.95",
          "source_refs": [
            {
              "source_id": "source-1",
              "document_id": "doc-1",
              "page_id": "doc-1:page:00001",
              "table_id": "doc-1:table:0001"
            }
          ]
        }
      ]
    }
  ],
  "observation_level": []
}
```

- `feature_level` contains mapped features. `feature` is the feature ID;
  `value` is a JSON number or `null`; and `source` lists the contributing
  rows. Clean contributions to the same feature are summed. If a contribution
  or group needs review, contributions for that feature remain separate.
- `observation_level` contains unmapped observations. Each has `value`,
  `source`, and `needs_review: true`, but no `feature`.
- Each source has a row label (`row`), column heading (`col`, possibly `null`),
  and normalized decimal `amount` as a string. If an amount cannot be read,
  `amount` and `value` are `null` and `raw_amount` preserves the original text.
  Source amounts reflect mapping sign rules. `source_refs` provides provenance;
  each reference has `source_id`, `document_id`, `page_id`, and `table_id`,
  and may also include `row_id`, `column_id`, `cell_id`, and `item_ref`.
  Reference fields other than `source_id` may be `null`.
- `needs_review: true` can appear on individual feature entries and at the
  response level; response-level `review_reasons` may explain why. Review
  flagged results before using them. Parse numeric values with decimal-aware
  arithmetic to preserve financial precision.

For example, an unreadable, unmapped observation can appear as:

```json
{
  "value": null,
  "source": [{"row": "Unresolved row", "col": "Konti", "amount": null,
              "raw_amount": "unreadable", "source_refs": []}],
  "needs_review": true
}
```

## Errors and further details

Errors use a non-200 status and a JSON body such as
`{"code":"invalid_request","message":"Malformed multipart or metadata"}`.
Import responses carry an `X-Request-ID` header. See the
[HTTP guide](saimo-http-contract.md) for limits, errors, retries and deployment,
the [OpenAPI contract](saimo-openapi.json) for the HTTP specification, and the
[client result schema](../src/spe_autoimport/schemas/client-result.schema.json)
for all response fields.
