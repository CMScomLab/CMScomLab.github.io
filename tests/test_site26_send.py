"""``tools/site26_send.py`` の試験。外へは接続しない。

送る所は偽の transport か、127.0.0.1 の偽の server。

認証情報は試験の中だけの偽の値。
"""

from __future__ import annotations

import base64
import contextlib
import datetime
import hashlib
import http.server
import json
import re
import shlex
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import site26_send as s

HERE = Path(__file__).parent
CONTRACT = HERE / "lab-contract" / "v1"
REPO_DOCS = HERE.parent / "docs"
FAKE_USER = "fake-importer"
FAKE_PASSWORD = "fake-Pa55word-not-real-0123456789"
DIGEST = "a" * 64
URL = "https://site.example/++api++/lab/@lab-import"
GENERATED = "2026-12-05T10:00:00+09:00"


def article(key: str, text: str) -> tuple[str, dict[str, Any]]:
    return s.read_article(key, text)


def post(front: str, body: str = "# 題\n\n本文。\n") -> str:
    return f"---\n{front}\n---\n\n{body}"


BASE = "title: 題\ndate: 2026-11-01\nslug: s\ntags: [A]\ncategories: [b]"


# --- 契約の fixture（content の tests/lab-contract/v1/ と同じ中身） --------------------


def test_contract_fixture_matches_its_sha256sums() -> None:
    lines = (CONTRACT / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    listed = {}
    for line in lines:
        digest, name = line.split(None, 1)
        listed[name.strip()] = digest
    files = {
        p.relative_to(CONTRACT).as_posix()
        for p in CONTRACT.rglob("*")
        if p.is_file() and p.name != "SHA256SUMS"
    }
    assert set(listed) == files
    for name, digest in listed.items():
        assert hashlib.sha256((CONTRACT / name).read_bytes()).hexdigest() == digest, name


@pytest.mark.parametrize(("case", "commit"), [("before", "1" * 40), ("after", "2" * 40)])
def test_the_sender_produces_the_contract_json(case: str, commit: str) -> None:
    payload = s.sync_payload(CONTRACT / case / "docs", commit=commit, generated_at=GENERATED)
    assert s.encode(payload) == (CONTRACT / case / "expected.json").read_bytes()


def test_body_is_utf8_without_escapes() -> None:
    payload = s.sync_payload(CONTRACT / "before" / "docs", commit="1" * 40, generated_at=GENERATED)
    body = s.encode(payload)
    assert "アルファの記事".encode() in body
    assert b"\\u" not in body


# --- front matter --------------------------------------------------------------------


def test_title_comes_from_the_leading_heading_when_missing() -> None:
    kind, entry = article(
        "blog/posts/x.md", post("date: 2026-11-01\nslug: x", "# 見出しの題\n\n本文。")
    )
    assert kind == "article"
    assert entry["title"] == "見出しの題"
    assert entry["text"] == "本文。"  # 先頭の見出しは本文から外す


def test_no_title_and_no_heading_is_invalid() -> None:
    kind, entry = article("blog/posts/x.md", post("date: 2026-11-01\nslug: x", "本文だけ。"))
    assert (kind, entry["reason"]) == ("invalid", "title_missing")


def test_a_second_level_heading_is_not_the_title() -> None:
    kind, entry = article(
        "blog/posts/x.md", post("date: 2026-11-01\nslug: x", "## 小見出し\n\n本文")
    )
    assert (kind, entry["reason"]) == ("invalid", "title_missing")


@pytest.mark.parametrize(
    ("front", "issues"),
    [
        ("title: t\ndate: 2026-11-01\ndraft: true", ["slug_missing"]),
        ("date: 2026-13-45\nslug: x\ndraft: true", ["title_missing", "date_invalid"]),
        ("title: t\nslug: a/b\ndraft: true", ["date_missing", "slug_invalid"]),
        ("title: t\ndate: 2026-11-01\nslug: x\ntags: oops\ndraft: true", ["subjects_invalid"]),
    ],
)
def test_draft_true_is_always_a_withdrawal_with_issues(front: str, issues: list[str]) -> None:
    kind, entry = article("blog/posts/x.md", post(front, "本文だけ。"))
    assert kind == "article"
    assert entry == {"source_key": "blog/posts/x.md", "draft": True, "issues": issues}


def test_a_clean_draft_has_no_issues_key() -> None:
    _, entry = article("blog/posts/x.md", post(BASE + "\ndraft: true"))
    assert entry == {"source_key": "blog/posts/x.md", "draft": True}


@pytest.mark.parametrize(
    ("front", "reason"),
    [
        ("title: t\ndate: 2026-11-01", "slug_missing"),
        ("title: t\ndate: 2026-11-01\nslug: a/b", "slug_invalid"),
        ("title: t\nslug: x", "date_missing"),
        ("title: t\ndate: someday\nslug: x", "date_invalid"),
        ("title: 12\ndate: 2026-11-01\nslug: x", "title_invalid"),
        ("title: t\ndate: 2026-11-01\nslug: x\ntags: [1]", "subjects_invalid"),
        ("title: t\ndate: 2026-11-01\nslug: x\ndraft: 'true'", "draft_not_boolean"),
        ("title: t\ndate: 2026-11-01\nslug: x\ndraft: yes please", "draft_not_boolean"),
        ("title: [壊れた", "front_matter_unreadable"),
        ("- a\n- b", "front_matter_unreadable"),
    ],
)
def test_invalid_reasons(front: str, reason: str) -> None:
    kind, entry = article("blog/posts/x.md", post(front))
    assert kind == "invalid"
    assert entry == {"source_key": "blog/posts/x.md", "reason": reason}


def test_front_matter_without_closing_is_unreadable() -> None:
    kind, entry = article("blog/posts/x.md", "---\ntitle: t\n\n本文")
    assert (kind, entry["reason"]) == ("invalid", "front_matter_unreadable")


def test_projects_without_front_matter() -> None:
    kind, entry = article(
        "projects/Net_Vis.md", "# net-vis\n\n**net-vis** は道具です。\n\n## 特徴\n\n- 速い\n"
    )
    assert kind == "article"
    assert entry == {
        "source_key": "projects/Net_Vis.md",
        "id": "projects-net-vis",
        "title": "net-vis",
        "description": "net-vis は道具です。",
        "text": "net-vis は道具です。\n\n特徴\n\n速い",
        "subjects": [],
        "effective": None,
        "remoteUrl": "https://lab.cmscom.jp/projects/Net_Vis/",
        "draft": False,
    }


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-11-01", "2026-11-01"),
        ("2026-11-01 10:00:00", "2026-11-01"),
        ("2026-11-01T20:00:00+00:00", "2026-11-01"),  # 書かれた日付（MkDocs の URL と同じ）
        ("'2026-11-01'", "2026-11-01"),
        ("\n  created: 2026-11-03\n  updated: 2026-11-09", "2026-11-03"),
    ],
)
def test_date_forms(value: str, expected: str) -> None:
    _, entry = article("blog/posts/x.md", post(f"title: t\ndate: {value}\nslug: x"))
    assert entry["effective"] == expected
    assert entry["remoteUrl"] == f"https://lab.cmscom.jp/blog/{expected.replace('-', '/')}/x/"


def test_subjects_are_tags_then_categories_without_duplicates() -> None:
    _, entry = article(
        "blog/posts/x.md",
        post("title: t\ndate: 2026-11-01\nslug: x\ntags: [A, B]\ncategories: [B, C]"),
    )
    assert entry["subjects"] == ["A", "B", "C"]


# --- id・URL・source_key ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "oid"),
    [
        ("blog/posts/2026-11-01-Big_Post.md", "2026-11-01-big-post"),
        ("blog/posts/2026/sub/a.md", "a"),
        ("projects/c2_search.md", "projects-c2-search"),
    ],
)
def test_plone_id(key: str, oid: str) -> None:
    assert s.plone_id(key) == oid


def test_url_uses_date_and_slug_and_is_ascii() -> None:
    _, entry = article("blog/posts/x.md", post("title: t\ndate: 2026-02-07\nslug: 日本語 の slug"))
    url = entry["remoteUrl"]
    assert url.startswith("https://lab.cmscom.jp/blog/2026/02/07/")
    assert all(0x21 <= ord(ch) <= 0x7E for ch in url)
    assert url.endswith("/%E6%97%A5%E6%9C%AC%E8%AA%9E%20%E3%81%AE%20slug/")


def test_source_files_pick_posts_recursively_and_projects_without_index(tmp_path: Path) -> None:
    for name in (
        "blog/posts/a.md",
        "blog/posts/2026/b.md",
        "blog/index.md",
        "projects/index.md",
        "projects/p.md",
        "about.md",
        "index.md",
        "projects/sub/q.md",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# t\n", encoding="utf-8")
    keys = [key for key, _ in s.source_files(tmp_path)]
    assert keys == ["blog/posts/2026/b.md", "blog/posts/a.md", "projects/p.md"]


def test_a_bad_file_name_is_invalid(tmp_path: Path) -> None:
    path = tmp_path / "blog" / "posts" / "空白 の 名.md"
    path.parent.mkdir(parents=True)
    path.write_text(post(BASE), encoding="utf-8")
    articles, invalid = s.build_articles(tmp_path)
    assert articles == []
    assert invalid == [{"source_key": "blog/posts/空白 の 名.md", "reason": "source_key_invalid"}]


def test_every_article_in_this_repo_has_a_lab_url() -> None:
    """この repo の今の記事（読むだけ）。公開の形の URL が、サイトの受ける形（0x21〜0x7E）。"""
    articles, _ = s.build_articles(REPO_DOCS)
    assert articles
    for entry in articles:
        if entry["draft"]:
            continue
        assert entry["remoteUrl"].startswith("https://lab.cmscom.jp/")
        assert all(0x21 <= ord(ch) <= 0x7E for ch in entry["remoteUrl"])
        assert len(entry["description"]) <= 200
        assert "\n" not in entry["description"]


# --- Markdown → plain text -------------------------------------------------------------


def test_markdown_to_plain_text() -> None:
    body = """## 見出し ##

**太字** と *斜体* と __下線__ と ~~消し~~。snake_case_name は残す。
[リンク](https://example.invalid/) と ![画像の説明](a.png) と [![包まれた画像](b.png)](https://x.invalid/)。
参照の[リンク][r] と `inline **code**`。

<!-- more -->

> 引用の文

- 項目 1
- [x] 済み
1. 番号

| 列 A | 列 B |
| :--- | ---: |
| 値 1 | 値 2 |

```python
x = "**そのまま**"  # [残す](url)
```

<div class="c">中の文<br/></div>

[r]: https://example.invalid/ref
"""
    assert s.markdown_to_paragraphs(body) == [
        "見出し",
        "太字 と 斜体 と 下線 と 消し。snake_case_name は残す。\n"
        "リンク と 画像の説明 と 包まれた画像。\n"
        "参照のリンク と inline **code**。",
        "引用の文",
        "項目 1\n済み\n番号",
        "列 A 列 B\n値 1 値 2",
        'x = "**そのまま**"  # [残す](url)',
        "中の文",
    ]


def test_description_is_the_excerpt_or_the_first_paragraph() -> None:
    _, with_more = article(
        "blog/posts/x.md",
        post(BASE, "# 題\n\n一つ目\nの行。\n\n二つ目。\n\n<!-- more -->\n\n三つ目。"),
    )
    assert with_more["description"] == "一つ目 の行。 二つ目。"
    assert "<!--" not in with_more["text"]
    _, without = article("blog/posts/x.md", post(BASE, "# 題\n\n一つ目。\n\n二つ目。"))
    assert without["description"] == "一つ目。"


def test_description_is_cut_to_200_characters() -> None:
    _, entry = article("blog/posts/x.md", post(BASE, "# 題\n\n" + "あ" * 500))
    assert len(entry["description"]) == 200
    assert entry["description"].endswith("…")


# --- git -------------------------------------------------------------------------------


class FakeGit:
    def __init__(self, status: str = "", head: str = "1" * 40, upstream: str = "1" * 40) -> None:
        self.status, self.head, self.upstream = status, head, upstream
        self.calls: list[list[str]] = []

    def __call__(self, args: Any) -> str:
        args = list(args)
        self.calls.append(args)
        if args[0] == "status":
            return self.status
        if args[0] == "fetch":
            return ""
        return (self.head if args[1] == "HEAD" else self.upstream) + "\n"


def test_git_stops_on_a_dirty_tree() -> None:
    with pytest.raises(s.SendError, match="作業の木"):
        s.checked_commit(FakeGit(status=" M docs/a.md\n"))


def test_git_stops_when_head_is_not_origin_main() -> None:
    git = FakeGit(head="1" * 40, upstream="2" * 40)
    with pytest.raises(s.SendError, match="origin/main"):
        s.checked_commit(git)
    assert ["fetch", "--quiet", "origin", "main"] in git.calls


def test_git_returns_the_head() -> None:
    assert s.checked_commit(FakeGit()) == "1" * 40


# --- 認証情報 ---------------------------------------------------------------------------


def test_credentials_from_environment() -> None:
    user, password = s.credentials({s.ENV_USER: FAKE_USER, s.ENV_PASSWORD: FAKE_PASSWORD})
    assert (user.reveal(), password.reveal()) == (FAKE_USER, FAKE_PASSWORD)
    assert FAKE_PASSWORD not in repr(password) and FAKE_PASSWORD not in str(password)


def test_credentials_from_1password_references() -> None:
    seen: list[str] = []

    def reader(ref: str) -> str:
        seen.append(ref)
        return {"op://v/i/user": FAKE_USER, "op://v/i/password": FAKE_PASSWORD}[ref]

    environ = {s.ENV_USER_REF: "op://v/i/user", s.ENV_PASSWORD_REF: "op://v/i/password"}
    user, password = s.credentials(environ, reader)
    assert (user.reveal(), password.reveal()) == (FAKE_USER, FAKE_PASSWORD)
    assert seen == ["op://v/i/user", "op://v/i/password"]


@pytest.mark.parametrize(
    "environ",
    [
        {},
        {s.ENV_USER: FAKE_USER},
        {s.ENV_USER: FAKE_USER, s.ENV_USER_REF: "op://a", s.ENV_PASSWORD: FAKE_PASSWORD},
        {s.ENV_USER_REF: "https://not-op", s.ENV_PASSWORD: FAKE_PASSWORD},
        {s.ENV_USER: "a:b", s.ENV_PASSWORD: FAKE_PASSWORD},
    ],
)
def test_bad_credentials_stop_without_showing_values(environ: dict[str, str]) -> None:
    with pytest.raises(s.SendError) as caught:
        s.credentials(environ, lambda ref: FAKE_PASSWORD)
    assert caught.value.code == s.EXIT_USAGE
    assert FAKE_PASSWORD not in str(caught.value)


# --- 送り先 ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://site.example/++api++/lab/@lab-import",
        "ftp://site.example/++api++/lab/@lab-import",
        "https://user:pw@site.example/++api++/lab/@lab-import",
        "https://site.example/++api++/lab/@lab-import?mode=apply",
        "https://site.example/++api++/lab/@lab-import#x",
        "https://site.example/lab",
        "http://localhost.site.example/++api++/lab/@lab-import",
        "https:///++api++/lab/@lab-import",
        # /++api++ が無い（手元・確認用では画面の側へ行き、受け口に届かない）
        "https://site.example/lab/@lab-import",
        "https://site.example/Plone/lab/@lab-import",
        "https://site.example/++api++/other/@lab-import",
        "https://site.example/++api++/lab/@lab-import/extra",
        "https://site.example/++api++/lab/@lab-import2",
    ],
)
def test_targets_other_than_https_are_refused(url: str) -> None:
    with pytest.raises(s.SendError):
        s.parse_target(url)


@pytest.mark.parametrize(
    "url",
    [
        URL,
        "http://localhost:8000/++api++/lab/@lab-import",
        "http://localhost:8080/Plone/++api++/lab/@lab-import",
        "http://127.0.0.1/Plone/++api++/lab/@lab-import",
    ],
)
def test_https_and_local_http_are_allowed(url: str) -> None:
    assert s.parse_target(url).shown == url


# --- 送る（偽の transport） --------------------------------------------------------------


class FakeTransport:
    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[Any, dict[str, str], bytes]] = []

    def __call__(self, target: Any, headers: Any, body: bytes, limits: Any) -> s.Response:
        self.calls.append((target, dict(headers), body))
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


def json_response(status: int, data: Any) -> s.Response:
    return s.Response(status, json.dumps(data).encode())


PLAN_OK = {
    "operation": "sync",
    "ok": True,
    "plan_digest": DIGEST,
    "create": ["blog/posts/a.md"],
    "update": [],
    "withdraw": [],
    "republish": [],
    "already_withdrawn": [],
    "unchanged": 3,
    "delete": [],
    "held": [],
    "deletion": "none",
    "invalid": [],
    "allow_deletions_needed": None,
    "hold_reason": None,
    "delete_candidates": 0,
    "base_managed_count": 3,
    "allow_deletions_mismatch": False,
    "content_rules": [],
    "rules_version_older": False,
    "last_success": {"commit": "0" * 40, "at": "2026-12-01T00:00:00+09:00"},
    "revision": 4,
}


def run(
    argv: list[str], transport: Any, docs: Path | None = None, git: Any = None
) -> tuple[int, str]:
    lines: list[str] = []
    environ = {s.ENV_USER: FAKE_USER, s.ENV_PASSWORD: FAKE_PASSWORD}
    code = s.main(
        [*argv, "--docs", str(docs or CONTRACT / "before" / "docs")],
        environ=environ,
        git=git or FakeGit(),
        transport=transport,
        out=lines.append,
        clock=lambda: GENERATED,
    )
    output = "\n".join(lines)
    assert FAKE_PASSWORD not in output
    assert "alphaword" not in output  # 記事の本文を出さない
    return code, output


def test_plan_sends_once_and_shows_the_next_command() -> None:
    transport = FakeTransport(json_response(200, PLAN_OK))
    code, output = run(["--url", URL], transport)
    assert code == s.EXIT_OK
    assert len(transport.calls) == 1
    _target, headers, body = transport.calls[0]
    assert headers["Content-Type"] == "application/json; charset=utf-8"
    assert headers["Authorization"].startswith("Basic ")
    assert not {"Origin", "Cookie", "Sec-Fetch-Site"} & set(headers)
    sent = json.loads(body)
    expected = json.loads((CONTRACT / "before" / "expected.json").read_text(encoding="utf-8"))
    assert sent == expected
    assert f"--apply --digest {DIGEST}" in output
    assert "blog/posts/a.md" in output and "0" * 40 in output


def test_apply_sends_the_given_digest_and_does_not_plan_again() -> None:
    transport = FakeTransport(json_response(200, {**PLAN_OK, "applied": True}))
    code, _ = run(
        ["--url", URL, "--apply", "--digest", DIGEST, "--allow-deletions", "2"], transport
    )
    assert code == s.EXIT_OK
    assert len(transport.calls) == 1
    sent = json.loads(transport.calls[0][2])
    assert (sent["mode"], sent["plan_digest"], sent["allow_deletions"]) == ("apply", DIGEST, 2)


def test_ok_false_ends_non_zero() -> None:
    report = {**PLAN_OK, "ok": False, "invalid": [{"source_key": "blog/posts/x.md", "reason": "x"}]}
    code, output = run(["--url", URL], FakeTransport(json_response(200, report)))
    assert code == s.EXIT_FAILED
    assert "blog/posts/x.md: x" in output


@pytest.mark.parametrize("status", [400, 401, 409, 413, 415, 429])
def test_client_errors_end_non_zero(status: int) -> None:
    transport = FakeTransport(json_response(status, {"ok": False, "error": "e", "plan": PLAN_OK}))
    code, _ = run(["--url", URL, "--apply", "--digest", DIGEST], transport)
    assert code == s.EXIT_FAILED
    assert len(transport.calls) == 1


@pytest.mark.parametrize(
    "outcome",
    [
        s.TransportError("timeout"),
        s.TransportError("broken"),
        s.TransportError("too_large"),
        s.Response(504, b"<html>gateway timeout</html>"),
        s.Response(500, json.dumps({"ok": False, "error": "ConflictError"}).encode()),
    ],
)
def test_unknown_apply_result_is_not_retried(outcome: Any) -> None:
    transport = FakeTransport(outcome, json_response(200, PLAN_OK))
    code, output = run(["--url", URL, "--apply", "--digest", DIGEST], transport)
    assert code == s.EXIT_UNKNOWN
    assert len(transport.calls) == 1
    assert "plan を取り直して" in output


def test_a_plan_that_times_out_just_fails() -> None:
    code, _ = run(["--url", URL], FakeTransport(s.TransportError("timeout")))
    assert code == s.EXIT_FAILED


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirects_are_not_followed(status: int) -> None:
    response = s.Response(status, b"", "https://other.example/++api++/lab/@lab-import")
    transport = FakeTransport(response, json_response(200, PLAN_OK))
    code, output = run(["--url", URL, "--apply", "--digest", DIGEST], transport)
    assert code == s.EXIT_FAILED  # 転送は app に届いていない
    assert len(transport.calls) == 1
    assert "other.example" not in output


def test_unexpected_errors_do_not_show_their_message() -> None:
    code, output = run(["--url", URL], FakeTransport(ValueError(f"leak {FAKE_PASSWORD}")))
    assert code == s.EXIT_FAILED
    assert "ValueError" in output


def test_non_https_target_stops_before_reading_anything() -> None:
    git = FakeGit()
    transport = FakeTransport()
    code, _ = run(["--url", "http://site.example/++api++/lab/@lab-import"], transport, git=git)
    assert code == s.EXIT_USAGE
    assert git.calls == [] and transport.calls == []


def test_a_stale_checkout_is_not_sent() -> None:
    transport = FakeTransport()
    code, output = run(["--url", URL], transport, git=FakeGit(upstream="2" * 40))
    assert code == s.EXIT_FAILED
    assert transport.calls == []
    assert "origin/main" in output


def test_write_json_does_not_send_or_need_credentials(tmp_path: Path) -> None:
    out_file = tmp_path / "plan.json"
    lines: list[str] = []
    code = s.main(
        ["--write-json", str(out_file), "--docs", str(CONTRACT / "after" / "docs")],
        environ={},
        git=FakeGit(head="2" * 40, upstream="2" * 40),
        transport=FakeTransport(),
        out=lines.append,
        clock=lambda: GENERATED,
    )
    assert code == s.EXIT_OK
    assert out_file.read_bytes() == (CONTRACT / "after" / "expected.json").read_bytes()


def test_purge_plan_and_apply() -> None:
    report = {
        **{k: v for k, v in PLAN_OK.items() if k != "rules_version_older"},
        "operation": "purge",
        "create": [],
        "unchanged": 0,
        "delete": ["a", "b"],
        "delete_candidates": 2,
        "deletion": "delete",
        "last_success": None,
    }
    transport = FakeTransport(json_response(200, report))
    code, output = run(["--url", URL, "--purge"], transport)
    assert code == s.EXIT_OK
    assert json.loads(transport.calls[0][2]) == {
        "schema": "cmscom-lab-articles",
        "schema_version": 1,
        "mode": "plan",
        "operation": "purge",
        "generated_at": GENERATED,
    }
    assert f"--purge --apply --digest {DIGEST} --allow-deletions 2" in output
    transport = FakeTransport(json_response(200, {**report, "applied": True}))
    code, _ = run(
        ["--url", URL, "--purge", "--apply", "--digest", DIGEST, "--allow-deletions", "2"],
        transport,
    )
    assert code == s.EXIT_OK
    sent = json.loads(transport.calls[0][2])
    assert (sent["mode"], sent["plan_digest"], sent["allow_deletions"]) == ("apply", DIGEST, 2)


@pytest.mark.parametrize(
    "argv",
    [
        ["--url", URL, "--apply"],
        ["--url", URL, "--apply", "--digest", "short"],
        ["--url", URL, "--digest", DIGEST],
        ["--url", URL, "--allow-deletions", "1"],
        ["--url", URL, "--purge", "--apply", "--digest", DIGEST],
        ["--url", URL, "--purge", "--force"],
        [],
    ],
)
def test_bad_arguments(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        s.parse_args(argv)
    assert caught.value.code == 2


# --- 本物の HTTP（127.0.0.1 の偽の server。外へは出ない） -----------------------------------

LIMITS = s.Limits(connect=1.0, read=0.3, total=1.0, max_response=1000)


class _Httpd(http.server.ThreadingHTTPServer):
    # 試験の終わりに handler の thread を全部 待つ（daemon のまま残すと、終了の間際に stderr へ
    # 書いて Python が exit 134 で落ちることが在った）
    daemon_threads = False
    block_on_close = True
    stop: threading.Event

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass  # 送り手が意図して切った時の BrokenPipe・ConnectionReset を出さない


class Server:
    def __init__(self, behaviour: Any) -> None:
        self.requests: list[dict[str, str]] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", 0))
                self.rfile.read(length)
                outer.requests.append(dict(self.headers))
                with contextlib.suppress(OSError):  # 送り手が締切で切った
                    behaviour(self)

            def log_message(self, *args: Any) -> None:
                pass

        self.httpd = _Httpd(("127.0.0.1", 0), Handler)
        self.httpd.stop = threading.Event()
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def target(self) -> s.Target:
        return s.parse_target(f"http://127.0.0.1:{self.httpd.server_port}/++api++/lab/@lab-import")

    def close(self) -> None:
        self.httpd.stop.set()  # 待っている handler を起こす
        self.httpd.shutdown()
        self.httpd.server_close()  # handler の thread を join する
        self.thread.join()


def pause(handler: Any, seconds: float) -> bool:
    """handler の中の待ち。試験の後始末で起こされたら True。"""
    return handler.server.stop.wait(seconds)


@pytest.fixture
def server() -> Iterator[Any]:
    servers: list[Server] = []

    def make(behaviour: Any) -> Server:
        servers.append(Server(behaviour))
        return servers[-1]

    yield make
    for item in servers:
        item.close()


def reply(handler: Any, status: int, body: bytes, headers: dict[str, str] | None = None) -> None:
    handler.send_response(status)
    for name, value in (headers or {}).items():
        handler.send_header(name, value)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def send_once(target: s.Target) -> s.Response:
    headers = s.request_headers(s.Secret(FAKE_USER), s.Secret(FAKE_PASSWORD), b"{}")
    return s.http_transport(target, headers, b"{}", LIMITS)


def test_http_reads_a_response(server: Any) -> None:
    srv = server(lambda h: reply(h, 200, b'{"ok": true}'))
    response = send_once(srv.target)
    assert (response.status, response.body) == (200, b'{"ok": true}')
    assert srv.requests[0]["Content-Type"] == "application/json; charset=utf-8"


def test_http_waits_only_for_the_read_limit(server: Any) -> None:
    srv = server(lambda h: pause(h, 0.8) or reply(h, 200, b"{}"))
    started = time.monotonic()
    with pytest.raises(s.TransportError) as caught:
        send_once(srv.target)
    assert caught.value.kind == "timeout"
    assert time.monotonic() - started < 0.7


def test_http_stops_when_the_body_stalls(server: Any) -> None:
    def stall(h: Any) -> None:
        h.send_response(200)
        h.send_header("Content-Length", "100")
        h.end_headers()
        h.wfile.write(b'{"ok":')
        h.wfile.flush()
        pause(h, 0.8)

    srv = server(stall)
    with pytest.raises(s.TransportError) as caught:
        send_once(srv.target)
    assert caught.value.kind == "timeout"


def test_http_has_a_total_limit(server: Any) -> None:
    def trickle(h: Any) -> None:
        h.send_response(200)
        h.send_header("Content-Length", "900")
        h.end_headers()
        for _ in range(90):  # 1 回の待ちは 0.3 秒より短いが、全体で 1 秒を超える
            h.wfile.write(b"x" * 10)
            h.wfile.flush()
            if pause(h, 0.05):
                return

    srv = server(trickle)
    started = time.monotonic()
    with pytest.raises(s.TransportError) as caught:
        send_once(srv.target)
    assert caught.value.kind == "timeout"
    assert time.monotonic() - started < 1.5


def test_http_refuses_a_large_response(server: Any) -> None:
    srv = server(lambda h: reply(h, 200, b"x" * 5000))
    with pytest.raises(s.TransportError) as caught:
        send_once(srv.target)
    assert caught.value.kind == "too_large"


def test_http_does_not_follow_307_to_another_host(server: Any) -> None:
    other = server(lambda h: reply(h, 200, b"{}"))
    location = f"http://127.0.0.1:{other.httpd.server_port}/++api++/lab/@lab-import"
    first = server(lambda h: reply(h, 307, b"", {"Location": location}))
    response = send_once(first.target)
    assert response.status == 307
    assert other.requests == []  # Authorization を別の所へ送らない
    assert first.requests[0]["Authorization"].startswith("Basic ")


def test_http_connection_refused() -> None:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    target = s.parse_target(f"http://127.0.0.1:{port}/++api++/lab/@lab-import")
    with pytest.raises(s.TransportError) as caught:
        send_once(target)
    assert caught.value.kind == "connect"


def test_generated_at_is_tokyo_time() -> None:
    value = datetime.datetime.fromisoformat(s.now_text())
    assert value.utcoffset() == datetime.timedelta(hours=9)


# --- Fable の L-PR6 のレビューの直し -------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    [
        "projects/c2.search.md",
        "blog/posts/a--b.md",
        "blog/posts/a-.md",
        "blog/posts/v1.2-notes.md",
        "blog/posts/" + "a" * 260 + ".md",
    ],
)
def test_names_plone_would_change_are_invalid(key: str) -> None:
    """R-3: サイトは Plone が id を替える名を apply で捨てる（500 id_not_kept）。先に invalid。"""
    kind, entry = article(key, post(BASE))
    assert (kind, entry) == ("invalid", {"source_key": key, "reason": "id_not_kept"})
    kind, entry = article(key, post(BASE + "\ndraft: true"))
    assert entry == {"source_key": key, "draft": True, "issues": ["id_not_kept"]}


def test_every_name_in_this_repo_keeps_its_id() -> None:
    _, invalid = s.build_articles(REPO_DOCS)
    assert [e for e in invalid if e["reason"] == "id_not_kept"] == []


HELD = {
    **PLAN_OK,
    "ok": False,
    "deletion": "hold",
    "hold_reason": "threshold",
    "held": ["blog/posts/d1.md", "blog/posts/d2.md", "blog/posts/d3.md"],
    "delete_candidates": 3,
    "allow_deletions_needed": 3,
}


def test_a_held_plan_offers_two_separate_commands() -> None:
    """M-1: 写して流すだけで保留が解けないよう、消さない命令と消す命令を分ける。"""
    code, output = run(["--url", URL], FakeTransport(json_response(200, HELD)))
    assert code == s.EXIT_FAILED
    commands = [line.strip() for line in output.splitlines() if line.startswith("  uv run")]
    base = f"uv run python tools/site26_send.py --url {URL} --docs {CONTRACT / 'before' / 'docs'}"
    assert commands == [
        f"{base} --apply --digest {DIGEST}",
        f"{base} --apply --digest {DIGEST} --allow-deletions 3",
    ]
    assert "held の 3 本は消えずに保留のまま残る" in output
    assert "保留を解いて 3 本を消す" in output


def test_an_applied_but_failed_run_says_what_was_written() -> None:
    """R-1: 受け手は書く分を commit してから ok:false・applied:true を返す。"""
    report = {**HELD, "applied": True, "create": ["blog/posts/n.md"]}
    transport = FakeTransport(json_response(200, report))
    code, output = run(["--url", URL, "--apply", "--digest", DIGEST], transport)
    assert code == s.EXIT_FAILED
    assert "失敗（ただし書いた）" in output
    assert "blog/posts/d1.md" in output


@pytest.mark.parametrize("body", [b"", b"<html>ok</html>", b"[1, 2]"])
def test_a_2xx_apply_without_json_is_unknown(body: bytes) -> None:
    """R-2: 2xx で JSON でない apply は、commit まで進んだかもしれない。"""
    transport = FakeTransport(s.Response(200, body), json_response(200, PLAN_OK))
    code, output = run(["--url", URL, "--apply", "--digest", DIGEST], transport)
    assert code == s.EXIT_UNKNOWN
    assert len(transport.calls) == 1
    assert "plan を取り直して" in output


def test_a_2xx_plan_without_json_just_fails() -> None:
    code, _ = run(["--url", URL], FakeTransport(s.Response(200, b"")))
    assert code == s.EXIT_FAILED


def test_local_problems_are_shown_before_sending() -> None:
    """R-4: サイトの応答では形の違う path が (invalid) になるので、送る前に path と理由を出す。"""
    transport = FakeTransport(json_response(200, PLAN_OK))
    code, output = run(
        ["--url", URL],
        transport,
        docs=CONTRACT / "after" / "docs",
        git=FakeGit(head="2" * 40, upstream="2" * 40),
    )
    assert code == s.EXIT_OK
    lines = output.splitlines()
    assert "  invalid: blog/posts/2026-11-03-gamma.md: front_matter_unreadable" in lines
    assert "  取り下げの形: blog/posts/2026-11-02-beta.md（title_missing, date_invalid）" in lines
    assert f"送り先: {URL}" in lines
    assert lines.index(f"送り先: {URL}") > lines.index(
        "  invalid: blog/posts/2026-11-03-gamma.md: front_matter_unreadable"
    )


@pytest.mark.parametrize(
    "error", [FileNotFoundError("git"), s.subprocess.TimeoutExpired("git", 60)]
)
def test_git_that_cannot_run_is_a_plain_error(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr(s.subprocess, "run", fail)
    with pytest.raises(s.SendError):
        s.run_git(["status"])


def test_a_target_without_api_is_a_usage_error_and_sends_nothing() -> None:
    """``/++api++`` の無い URL は、手元・確認用では画面（Volto）へ行く。送る前に止める。"""
    git = FakeGit()
    transport = FakeTransport()
    code, output = run(["--url", "https://site.example/lab/@lab-import"], transport, git=git)
    assert code == s.EXIT_USAGE
    assert git.calls == [] and transport.calls == []
    assert "/++api++/lab/@lab-import" in output


def test_the_readme_examples_use_the_api_path() -> None:
    """README の送り先の例が、検査を通る形（手順書 docs/lab-import.md と同じ）。"""
    readme = (HERE.parent / "README.md").read_text(encoding="utf-8")
    urls = re.findall(r"(https?://[^\s`]+@lab-import)", readme)
    assert urls
    for url in urls:
        if "<" not in url:
            s.parse_target(url)


# --- Codex の L-PR6 の最終確認の直し --------------------------------------------------------


def test_http_total_limit_covers_a_trickled_header(server: Any) -> None:
    """L6-C1: header を 1 字ずつ送られても、全体の上限で止まる（http.client の中で待たない）。"""

    def trickle(h: Any) -> None:
        h.wfile.write(b"HTTP/1.1 200 OK\r\nX-Slow: ")
        for _ in range(200):  # 1 回の待ちは 0.3 秒より短いが、全体で 1 秒を超える
            h.wfile.write(b"a")
            h.wfile.flush()
            if pause(h, 0.02):
                return

    srv = server(trickle)
    started = time.monotonic()
    with pytest.raises(s.TransportError) as caught:
        send_once(srv.target)
    assert caught.value.kind == "timeout"
    assert time.monotonic() - started < 1.3


def test_http_total_limit_covers_a_trickled_chunked_body(server: Any) -> None:
    def trickle(h: Any) -> None:
        h.wfile.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
        for _ in range(200):
            h.wfile.write(b"1\r\nx\r\n")
            h.wfile.flush()
            if pause(h, 0.02):
                return

    srv = server(trickle)
    started = time.monotonic()
    with pytest.raises(s.TransportError) as caught:
        send_once(srv.target)
    assert caught.value.kind == "timeout"
    assert time.monotonic() - started < 1.3


def test_http_total_limit_covers_slow_name_resolution(
    server: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """名前の解決が締切を超えたら返す。解決が後で済んでも、締切の後には送らない。"""
    srv = server(lambda h: reply(h, 200, b"{}"))
    real = socket.getaddrinfo
    resolved = threading.Event()

    def slow(*args: Any, **kwargs: Any) -> Any:
        time.sleep(1.5)
        try:
            return real("127.0.0.1", srv.httpd.server_port, *args[2:], **kwargs)
        finally:
            resolved.set()

    monkeypatch.setattr(socket, "getaddrinfo", slow)
    target = s.Target("http", "slow.invalid", srv.httpd.server_port, "/++api++/lab/@lab-import")
    started = time.monotonic()
    with pytest.raises(s.TransportError) as caught:
        send_once(target)
    assert caught.value.kind == "timeout"
    assert time.monotonic() - started < 1.4  # 締切 1 秒 + 後始末の待ち 0.2 秒（解決は 1.5 秒）
    assert resolved.wait(3)
    time.sleep(0.3)
    assert srv.requests == []


def test_a_timed_out_apply_is_unknown_and_sent_once(server: Any) -> None:
    srv = server(lambda h: pause(h, 3) or reply(h, 200, b"{}"))
    lines: list[str] = []
    options = s.parse_args(["--url", URL, "--apply", "--digest", DIGEST])
    options.url = srv.target.shown
    payload = {"mode": "apply", "operation": "sync"}
    code = s.send(
        options,
        payload,
        s.Secret(FAKE_USER),
        s.Secret(FAKE_PASSWORD),
        limits=LIMITS,
        out=lines.append,
    )
    assert code == s.EXIT_UNKNOWN
    assert len(srv.requests) == 1


APPLIED = {**PLAN_OK, "applied": True}


@pytest.mark.parametrize(
    "report",
    [
        {},
        {"ok": True},
        {"ok": True, "applied": True},
        {**APPLIED, "last_success": "unexpected"},
        {**APPLIED, "applied": False},
        {**APPLIED, "operation": "purge"},
        {**APPLIED, "revision": "4"},
        {**APPLIED, "create": [{"x": 1}]},
        {**APPLIED, "invalid": [{"source_key": "a.md", "reason": "Basic x"}]},
        {k: v for k, v in APPLIED.items() if k != "plan_digest"},
    ],
    ids=lambda r: ",".join(sorted(r))[:40] or "empty",
)
def test_an_incomplete_2xx_apply_is_unknown(report: dict[str, Any]) -> None:
    """L6-C2: 受け口の形でない 2xx の apply は、成功とも普通の失敗ともしない（code 3）。"""
    transport = FakeTransport(json_response(200, report))
    code, output = run(["--url", URL, "--apply", "--digest", DIGEST], transport)
    assert code == s.EXIT_UNKNOWN
    assert len(transport.calls) == 1
    assert "apply が終わりました" not in output
    assert "plan を取り直して" in output


def test_a_complete_2xx_apply_is_a_success() -> None:
    transport = FakeTransport(json_response(200, APPLIED))
    code, output = run(["--url", URL, "--apply", "--digest", DIGEST], transport)
    assert code == s.EXIT_OK
    assert "apply が終わりました" in output


def test_a_deeply_nested_2xx_apply_is_unknown() -> None:
    transport = FakeTransport(s.Response(200, b"[" * 100_000 + b"]" * 100_000))
    code, _ = run(["--url", URL, "--apply", "--digest", DIGEST], transport)
    assert code == s.EXIT_UNKNOWN


def test_an_incomplete_2xx_plan_fails_without_a_command() -> None:
    transport = FakeTransport(json_response(200, {"ok": True, "plan_digest": DIGEST}))
    code, output = run(["--url", URL], transport)
    assert code == s.EXIT_FAILED
    assert "--apply" not in output


def test_a_reflected_authorization_is_not_shown() -> None:
    """L6-R1: 応答が送った Authorization を映しても出さない（知らない誤りの名・出力の境界）。"""
    token = base64.b64encode(f"{FAKE_USER}:{FAKE_PASSWORD}".encode()).decode()
    for body in (
        {"ok": False, "error": f"Basic {token}"},
        {"ok": False, "error": "bad_json", "plan": {**PLAN_OK, "content_rules": [token]}},
    ):
        transport = FakeTransport(json_response(400, body))
        code, output = run(["--url", URL], transport)
        assert code == s.EXIT_FAILED
        assert token not in output and FAKE_USER not in output


def test_known_errors_are_still_shown() -> None:
    transport = FakeTransport(json_response(409, {"ok": False, "error": "digest_mismatch"}))
    code, output = run(["--url", URL, "--apply", "--digest", DIGEST], transport)
    assert code == s.EXIT_FAILED
    assert "digest_mismatch" in output


def test_the_output_masks_the_credentials() -> None:
    lines: list[str] = []
    s.masking(lines.append, "u1", "p@ss", "dTE6cEBzcw==")("x u1 p@ss dTE6cEBzcw== y")
    assert lines == ["x *** *** *** y"]


def test_the_next_command_keeps_the_inputs_and_is_quoted() -> None:
    """L6-R2: plan と同じ --docs・--remote・--branch を付け、shell の引用をする。"""
    options = s.parse_args(
        ["--url", URL, "--docs", "my docs", "--remote", "up", "--branch", "review/x"]
    )
    [(_, command)] = s.next_steps(options, PLAN_OK)
    assert shlex.split(command) == [
        "uv",
        "run",
        "python",
        "tools/site26_send.py",
        "--url",
        URL,
        "--docs",
        "my docs",
        "--remote",
        "up",
        "--branch",
        "review/x",
        "--apply",
        "--digest",
        DIGEST,
    ]
    assert s.next_steps(options, {**PLAN_OK, "plan_digest": "x; rm -rf /"}) == []
