# CMScomLab Website

## 技術スタック

- MkDocs
- Material for MkDocs（Blogプラグイン含む）
- mkdocs-git-revision-date-localized-plugin
- Python（`uv` で実行）
- GitHub Actions + GitHub Pages（`gh-pages` ブランチにデプロイ）

## ディレクトリ構成（主要部分）

- `docs/` : すべてのコンテンツ
- `docs/blog/index.md` : ブログ一覧ページ
- `docs/blog/posts/` : ブログ本文（Markdown）
- `docs/blog/.authors.yml` : 著者定義
- `docs/assets/images/` : 画像
- `mkdocs.yml` : MkDocs 設定
- `.github/workflows/publish.yml` : デプロイ用ワークフロー

## ローカル開発 / ビルド

開発サーバ:

```
uv run mkdocs serve
```

静的サイトビルド:

```
uv run mkdocs build
```

## デプロイ（GitHub Pages）

`main` に push すると GitHub Actions が起動し、`mkdocs gh-deploy --force` により
`gh-pages` ブランチへ静的サイトが配置されます。

GitHub Pages の設定は以下:
- Source: Deploy from a branch
- Branch: `gh-pages` / `(root)`

カスタムドメインを使う場合は `docs/CNAME` を更新し、GitHub Pages 側でも同じドメインを設定します。

## Blogの著者を追加する方法

Blogの著者は `docs/blog/.authors.yml` で管理します。  
1人追加するたびにここへ定義を足してください。

### 1) 著者情報を追加

`docs/blog/.authors.yml` に追記します。

```yaml
authors:
  terapyon:
    name: Manabu TERADA (terapyon)
    description: Founder of CMScomLab.
    avatar: assets/images/avatar-terapyon.jpg
```

必須項目:
- `name`
- `description`
- `avatar`（`docs/` からの相対パス）

任意項目:
- `slug`
- `url`

### 2) 画像を配置

`avatar` で指定した場所に画像を置きます。  
例: `docs/assets/images/avatar-<id>.jpg`

### 3) 記事のフロントマターで著者を指定

投稿ファイル（`docs/blog/posts/*.md`）のフロントマターで著者IDを指定します。

```yaml
---
date: 2026-02-01
categories:
  - News
authors:
  - terapyon
---
```

### 4) 確認

ローカルで確認:

```
uv run mkdocs serve
```

## サイトの検索へ送る（`tools/site26_send.py`）

lab の記事を www.cmscom.jp のサイト内検索と AI の回答に入れるため、記事の一覧を
サイトの受け口（`/++api++/lab/@lab-import`）へ送る。**人が手で流す**（自動の Action はまだ無い）。
MkDocs の build と公開（`publish.yml`）には関係しない。

- 読む物: `docs/blog/posts/**/*.md` と `docs/projects/*.md`（`index.md` を除く）。`about.md`・`index.md` は送らない
- 記事の題は front matter の `title`、無ければ本文の先頭の `# ` の見出し。blog は `date` と `slug` が要る
- `draft: true` の記事は、サイトで取り下げ（非公開）になる。題・日付・slug に不備が在っても取り下げは届く
- 不備の在る記事（`draft` でない物）は送る一覧の `invalid` に入り、サイトでは今のまま残る。送る前に path と理由を出す
- ファイル名（`.md` を除く）は英小文字・数字を `-` 1 つで繋いだ形にする（大文字と `_` は送る時に直す）。点・続いた `-`・
  端の `-` を含む名は、サイトの Plone が別の名に変えてしまうので `invalid`（`id_not_kept`）になる
- 公開の URL と公開日は、`date` に書かれた日付で作る（時刻帯が付いていても直さない。MkDocs の URL と同じ）
- 送るのは題・抜粋・本文の plain text・タグとカテゴリ・日付・公開の URL。画像は送らない

### 前に用意する物

- サイトの専用の利用者（人が作り、1Password で共有する）。次のどちらかで渡す。**引数には書かない**
  - 1Password の CLI（`op`）の参照: `SITE26_LAB_USER_REF`・`SITE26_LAB_PASSWORD_REF` に `op://…`
  - 値: `SITE26_LAB_USER`・`SITE26_LAB_PASSWORD`（shell の履歴に残さないよう、`read -s` などで入れる）
- `main` の最新の checkout（作業の木に変更が無いこと）。script が `git fetch` し、`HEAD` が `origin/main` と
  違えば止まる（古い中身でサイトの記事を戻さないため）。`--write-json` も同じ検査を通る（送る物と同じ JSON を
  書くため。commit していない記事の下見には使えない）
- merge の前の branch を確認用のサイトへ流す時は、その branch を push してから `--branch <branch の名>` を付ける
  （`origin/<branch>` と `HEAD` を照らす）。本番へは `main` からだけ流す。plan の後に出る apply の命令には、
  plan に付けた `--docs`・`--remote`・`--branch` も付く（shell の引用付き。そのまま写して流せる）
- 1Password の参照を使う時は、`op` に sign in しておく（`op whoami` で確かめる）。失敗の文は
  「1Password から読めません」だけで、理由は出さない

### 流し方

```bash
export SITE26_LAB_USER_REF='op://<vault>/<item>/username'
export SITE26_LAB_PASSWORD_REF='op://<vault>/<item>/password'

# 1. plan（何も書かない）。作る・直す・取り下げる・消す・保留・不正の表と plan_digest が出る
uv run python tools/site26_send.py --url https://www.cmscom.jp/++api++/lab/@lab-import

# 2. 表を確かめてから、出た命令で apply（digest は plan の値。ここで plan を取り直さない）
uv run python tools/site26_send.py --url https://www.cmscom.jp/++api++/lab/@lab-import --apply --digest <plan_digest>
```

- 消す記事が多い時（5 本以上か 2 割以上）は、サイトが保留にする。plan は命令を 2 つ出す:
  - `--allow-deletions` の無い物: 消さずに、書く分（取り下げ・新規・更新）だけを流す。保留は残る
  - `--allow-deletions <数>` の付いた物: plan の `held` の一覧を見て、**その本数を消してよいと確かめた時だけ**流す
- **最初の 1 回は、URL を人が照らす**: `--write-json` で書いた JSON の `remoteUrl` を、公開の
  `https://lab.cmscom.jp/sitemap.xml` の記事の URL と見比べる（script は sitemap を読まない）
- `--force` は中身が同じでも全件を書き直す（サイトで手で直された記事を戻す時）。plan と apply の両方に付ける
- 全部を消す時: `--purge` で予告（件数と一覧）を見て、`--purge --apply --digest <値> --allow-deletions <件数>`
- 送らずに中身を見る: `--write-json /tmp/lab.json`（本文を含む。認証情報は要らない）
- 送り先は `https://<サイト>/++api++/lab/@lab-import` の形だけ（手元は `http://localhost:8000/++api++/lab/@lab-import`。
  `http://` は `localhost`・`127.0.0.1` だけ許す）。**`/++api++` の無い URL は使い方の誤り（2）で、何も送らない**:
  nginx の在る手元・確認用では `/++api++` の外は画面（Volto）へ行き、受け口に届かない。本番も画面の振り分けを
  足すと同じになるので、どの環境でも届く `/++api++` の形に揃える。転送（3xx）は追わない

### 終わりの code と、困った時

| code | 意味 | すること |
|---|---|---|
| 0 | 成功（plan なら、そのまま apply できる） | — |
| 1 | 失敗（`ok` が偽、または HTTP が 2xx でない）。401 は認証の誤りか権限が無い、409 は plan の後に lab かサイトが変わった、429 は前の apply から 30 秒たっていない | 表の理由を見て直し、plan からやり直す |
| 1（「失敗（ただし書いた）」） | apply で、書く分（取り下げ・新規・更新）は保存した。保留・不正が残った | 残った物を直し、plan からやり直す |
| 2 | 使い方・認証情報・送り先の誤り（何も送っていない） | 引数と環境変数を直す |
| 3 | **apply の結果が分からない**（時間切れ・接続の切れ・5xx・2xx で JSON でない応答・2xx で受け口の形でない応答） | **やり直さない。** plan を取り直し、済んだ物が「変わらず」になっているかを確かめてから、人が決める |

- HTTP の上限: 接続 10 秒（address が複数なら 1 つごと）・応答の待ち 75 秒（1 回の読みごと）・**全体 120 秒**・
  応答 1 MB。全体の 120 秒は、名前の解決・接続・TLS・header・本文のどこで止まっても守る（締切で socket を
  閉じて返す。名前の解決の中で止まっていれば、それを残して返し、解決が後で済んでも送らない）。
  script は自分でやり直さない
- 2xx の応答は、受け口が必ず置く項目（`operation`・`ok`・`plan_digest`・各一覧・`revision`・`last_success`
  など。apply は `applied: true` も）の型を全部 確かめてから表を出す。合わなければ表を出さず、apply なら 3
- 誤りの名（`error`）は、受け口の知っている名だけを出す。ほかの値と、送った認証情報（利用者・パスワード・
  Basic の値）は出力に出さない
- 送る前に、送り先（`送り先: …`）と、送り手が見付けた不備（`invalid` と取り下げの形の `issues`）を出す
- 出力・log に認証情報と記事の本文は出ない（出るのは記事の path・数・理由・digest）

### 試験と lint

道具の版は `uv.lock` に入れず、ここで固定する（サイトの build の依存を変えないため）:

```bash
uv run --isolated --no-project --python 3.14 --with pyyaml==6.0.3 --with pytest==9.2.0 pytest
uv run --isolated --no-project --python 3.14 --with ruff==0.16.9 ruff check
uv run --isolated --no-project --python 3.14 --with ruff==0.16.9 ruff format --check
```

- 試験は外に接続しない（送る所は偽の物と 127.0.0.1 の偽の server）
- `tests/lab-contract/v1/` は**サイトの側（`cmscom/cmscom.site26.content` の `tests/lab-contract/v1/`）と同じ中身**。
  `SHA256SUMS` を両方の試験が照らす。片方だけを直さない（直す時は両方を同じに直すか、`v2/` を足す）
- 読みの規則（plain text・URL・抜粋）を変えたら、`tools/site26_send.py` の `RULES_VERSION` を上げる
  （サイトでは全件が更新になる）
