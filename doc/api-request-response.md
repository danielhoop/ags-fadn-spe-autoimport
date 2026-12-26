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

The request normally waits for processing and returns HTTP 200 with a JSON
result when successful. If the embedded PDF text indicates a different
financial year, it returns HTTP 409 with a ticket while processing continues.
See [Financial year conflict](#financial-year-conflict). Use the actual farm
and financial year for a real import; these smoke-test metadata values are
examples.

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

## Financial year conflict

Before processing, the service checks embedded PDF text for an explicit named
financial-period date range and compares its ending year with `financial_year`.
Images, PDFs without usable embedded text, and documents without a decisive
match continue through the normal pipeline. This check does not use OCR or an
LLM. A conflict is a potential validation error; processing continues in the
background with the supplied metadata. Column periods are classified using the
single document year identified in the conflict evidence.

The import returns HTTP **409** with evidence and a ticket, for example:

```json
{
  "code": "financial_year_conflict",
  "message": "The document may belong to a different financial year.",
  "financial_year": 2019,
  "evidence": [
    {
      "document": "report.pdf",
      "page": 1,
      "text": "Geschäftsjahr 01.01.2018-31.12.2018",
      "year": 2018
    }
  ],
  "ticket": "example-ticket"
}
```

`document` is the uploaded filename and `page` is one-based. The actual ticket
is an opaque secret: retain it securely and substitute it in the following call
if the client decides to retrieve the result despite the potential conflict:

```text
GET /v1/imports/tickets/{ticket}
```

For example, using the actual ticket value:

```bash
curl -i "http://localhost:8000/v1/imports/tickets/<ticket>"
```

The request waits while processing is in progress; the server checks the shared
SQLite record every two seconds. When ready, it returns the normal HTTP 200
result described below, or the processing error and its HTTP status. The result
is **one-time use**: an unknown, expired, or already consumed ticket returns
HTTP 404. If multiple clients request the same ticket, only one can consume the
result; the others receive 404. A client disconnect while waiting does not
cancel the background import.

Completed results are stored until retrieved or for up to 60 minutes after
completion. Expired records are removed when a ticket is created or requested.
All service processes must share the same ticket database to support retrieval
across processes. If a worker crashes, the ticket becomes a retrievable 503
after the configured processing timeout plus 60 seconds. See the
[HTTP guide](saimo-http-contract.md#financial-year-conflicts-and-tickets) for
storage configuration and deployment details.

## Successful response

A completed import returns HTTP 200 and JSON. Both arrays are always present:

```json
{
  "documents": [{"id": 1, "name": "Agro-Office.pdf"}],
  "feature_level": [
    {
      "feature": "P410_1100_21000",
      "value": 2558.95,
      "source": [
        {
          "row": "1000 Kasse",
          "col": "Berichtsjahr 2024",
          "amount": "2558.95",
          "source_refs": {
            "label": [{"doc": 1, "p": 2, "x": [0.1, 0.3], "y": [0.2, 0.22]}],
            "amount": [{"doc": 1, "p": 2, "x": [0.7, 0.8], "y": [0.2, 0.22]}]
          }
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
  Source amounts reflect mapping sign rules. `source_refs` has `label` and
  `amount` arrays of locations. `doc` refers to the response's `documents`
  list; IDs and `p` (page) are one-based. `x` and `y` are normalized
  `[minimum, maximum]` coordinates, with the origin at the page's top left.
  An unavailable or ambiguous page is `null`; unavailable rectangles have
  both `x` and `y` set to `null`. An empty array means no reference exists.
- `needs_review: true` can appear on individual feature entries and at the
  response level; response-level `review_reasons` may explain why. Review
  flagged results before using them. Parse numeric values with decimal-aware
  arithmetic to preserve financial precision.

For example, an unreadable, unmapped observation can appear as:

```json
{
  "value": null,
  "source": [{"row": "Unresolved row", "col": "Konti", "amount": null,
              "raw_amount": "unreadable", "source_refs": {"label": [], "amount": []}}],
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
