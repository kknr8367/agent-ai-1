# Vendored open source

Packages imported by the AI Company live under `vendor/oss/<name>/`.

- Upstream `LICENSE*` files are preserved
- `NOTICE.AI-COMPANY.md` records source URL + SPDX detection
- Do not strip copyright headers when integrating code

Import via Company Console → Open Source, or:

```bash
curl -X POST http://127.0.0.1:8080/api/company/oss/import \
  -H "Authorization: Bearer $API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"url":"https://github.com/org/repo.git"}'
```
