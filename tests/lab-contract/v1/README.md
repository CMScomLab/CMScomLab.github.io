# lab と site の受け渡しの契約の fixture（v1）

lab の側の送り手（`tools/site26_send.py`）と、サイトの受け口（`POST /lab/@lab-import`）が同じ物を照らす。
**両方の repo に同じ中身で置き**、`SHA256SUMS` を両方の試験が照らす（片方だけを直さない）。

- `before/docs/` の Markdown から送り手が作る JSON が `before/expected.json`（初めの同期）
- `after/docs/` の Markdown から送り手が作る JSON が `after/expected.json`。中身:
  - `alpha` は `draft: true` で `slug` が無い → 取り下げの形（`issues: [slug_missing]`）
  - `beta` は `draft: true` で題が無く日付が壊れている → 取り下げの形（`issues: [title_missing, date_invalid]`）
  - `gamma` は front matter が読めない → `invalid`（`front_matter_unreadable`）
  - `delta`・`epsilon` は消した（サイトでは削除の候補。不正が在るので削除の段に進まない）
- lab の repo の試験: 送り手の出力＝`expected.json`（`commit`・`generated_at` は試験で固定）
- サイトの試験: `expected.json` を受け口に渡す（計画 §7.1 の A-3f）

直す時は、版を上げる（`v2/`）か、両方の repo で同じ変更にして `SHA256SUMS` を作り直す。
