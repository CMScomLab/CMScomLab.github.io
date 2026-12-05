"""lab の記事の一覧を作り、www.cmscom.jp の受け口（``POST /++api++/lab/@lab-import``）へ送る。

人が手で流す script。サイトの検索と AI の回答に lab の記事を入れるため、この checkout の
``docs/blog/posts/**/*.md`` と ``docs/projects/*.md``（index を除く）を読み、記事の一覧
（JSON、``schema_version`` 1）を作って送る。サイトは送られた一覧を検証し直し、``/lab`` の下を
同期する（書くのはサイト。ここは読んで送るだけ）。

流れ（README の「サイトの検索へ送る」）:

1. ``plan``（既定）: 何も書かない。作る・直す・取り下げる・消す・保留・不正と ``plan_digest``
   を表で出す
2. 人が plan を確かめ、``--apply --digest <plan の値>`` で流し直す（ここで plan を取り直さない）
3. 全部を消す時は ``--purge`` で予告を見て、
   ``--purge --apply --digest <値> --allow-deletions <件数>``

守り:

- 作業の木に変更が在る、または ``git fetch`` の後に ``HEAD`` が ``origin/main`` と違えば送らない
  （古い checkout から送ると、サイトの記事が古い中身に戻る）
- ``https://`` 以外の送り先を拒む（手元の ``http://localhost``・``http://127.0.0.1`` だけ許す）。
  redirect は追わない（``Authorization`` を別の所へ送らない）
- HTTP の上限: 接続 10 秒・応答の待ち 75 秒・1 回の要求の全体 120 秒・応答の本文 1 MB
- 自分でやり直さない。apply の結果が分からない時は、plan を取り直して人が確かめるよう出して止まる
- 認証情報は環境変数か 1Password の CLI から読む。引数に取らない。log・例外・出力に出さない。
  記事の本文も出力に出さない（``--write-json`` で人が指したファイルにだけ書く）

依存は Python の標準の library と PyYAML（MkDocs が使う物）だけ。
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import dataclasses
import datetime
import http.client
import json
import os
import re
import shlex
import socket
import ssl
import subprocess
import sys
import threading
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import yaml

# --- 受け渡しの形（サイトの受け口と合わせる。tests/lab-contract/v1/） -------------

SCHEMA = "cmscom-lab-articles"
SCHEMA_VERSION = 1
#: 中身の作り方（plain text・URL・抜粋）の版。変えたら上げる（サイトでは全件が更新になる）
RULES_VERSION = 1

SITE_PREFIX = "https://lab.cmscom.jp/"
TIMEZONE = datetime.timezone(datetime.timedelta(hours=9), "Asia/Tokyo")

#: サイトの検査の上限（content の ``lab/sync.py``）。ここで先に見て ``invalid`` に入れる
MAX_TITLE = 300
MAX_DESCRIPTION = 200
MAX_TEXT_BYTES = 1_000_000
MAX_SUBJECTS = 50
MAX_SUBJECT = 100
MAX_SOURCE_KEY = 300
MAX_URL = 2000

#: Plone がそのまま使う id の形（サイトの受け口は、Plone の URL の正規化で id が替わると
#: apply を 500 ``id_not_kept`` で捨てる）。正規化は点（拡張子の扱い）・続いた ``-``・端の ``-``
#: を変えるので、英小文字・数字を ``-`` 1 つで繋いだ形だけにする（plone.i18n の
#: urlnormalizer が必ず変えない形。点を含む名は、変えない物も含めて全部 断る）
_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_ID = 255
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_HEX40 = re.compile(r"[0-9a-f]{40}")

# --- HTTP の上限（計画 §11.3） ----------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Limits:
    connect: float = 10.0
    read: float = 75.0
    total: float = 120.0
    max_response: int = 1_000_000


LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1"})
#: 受け口の path。site の根の下の ``/++api++/lab/@lab-import``（site が path の下に在れば、
#: その path が前に付く。例 ``/Plone/++api++/lab/@lab-import``）
_TARGET_PATH = re.compile(r"(?:/[A-Za-z0-9._~-]+)*/\+\+api\+\+/lab/@lab-import/?")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
#: apply の結果が分からない（サイトで commit まで進んだかもしれない）
EXIT_UNKNOWN = 3


class SendError(Exception):
    """人に見せてよい文だけを持つ誤り（認証情報・本文を入れない）。"""

    def __init__(self, message: str, code: int = EXIT_FAILED) -> None:
        super().__init__(message)
        self.code = code


# --- 記事を読む（読みの層。計画 §2.1・§3.1・§11.2） --------------------------------


class _Loader(yaml.SafeLoader):
    """日付の形で値が壊れた物（``2026-13-45``）を文字列のまま返す（front matter は読める。
    不備は ``date_invalid`` として記事の側で報告する）。"""


def _timestamp(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
    try:
        return yaml.SafeLoader.construct_yaml_timestamp(loader, node)  # type: ignore[arg-type]
    except ValueError:
        return loader.construct_scalar(node)  # type: ignore[arg-type]


_Loader.add_constructor("tag:yaml.org,2002:timestamp", _timestamp)


@dataclasses.dataclass(frozen=True)
class FrontMatter:
    data: dict[str, Any] | None
    body: str
    readable: bool


def split_front_matter(raw: str) -> FrontMatter:
    """先頭の ``---`` で囲んだ YAML を分ける。無ければ空の front matter。

    閉じの ``---`` が無い・YAML が読めない・mapping でない物は ``readable=False``。
    """
    text = raw.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if not lines or lines[0].rstrip() != "---":
        return FrontMatter({}, text, True)
    for index in range(1, len(lines)):
        if lines[index].rstrip() in ("---", "..."):
            block = "\n".join(lines[1:index])
            body = "\n".join(lines[index + 1 :])
            try:
                # _Loader は SafeLoader の派生
                data = yaml.load(block, Loader=_Loader) if block.strip() else {}
            except yaml.YAMLError:
                return FrontMatter(None, body, False)
            if data is None:
                data = {}
            if not isinstance(data, dict):
                return FrontMatter(None, body, False)
            return FrontMatter(data, body, True)
    return FrontMatter(None, "", False)


def _leading_heading(body: str) -> tuple[str | None, str]:
    """本文の最初の空でない行が ``# `` の見出しなら、その文と、見出しを外した本文。"""
    lines = body.split("\n")
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        match = re.match(r"#\s+(.+?)\s*#*\s*$", line)
        if match and not line.startswith("##"):
            return match.group(1).strip(), "\n".join(lines[:index] + lines[index + 1 :])
        break
    return None, body


_MORE = re.compile(r"<!--\s*more\s*-->", re.IGNORECASE)
_FENCE = re.compile(r"^(\s*)(`{3,}|~{3,})")


def _inline_plain(line: str) -> str:
    """1 行の Markdown の記号を落とす（code の中は呼ばない）。"""
    # inline code は中身を残す（先に取り出し、記号の処理から外す）
    codes: list[str] = []

    def keep_code(match: re.Match[str]) -> str:
        codes.append(match.group(2))
        return f"\x00{len(codes) - 1}\x00"

    line = re.sub(r"(`+)(.+?)\1", keep_code, line)
    # 画像を包むリンク・画像・リンクは、文（alt）だけを残す
    line = re.sub(r"\[!\[([^\]]*)\]\([^)]*\)\]\([^)]*\)", r"\1", line)
    line = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", line)
    line = re.sub(r"!\[([^\]]*)\]\[[^\]]*\]", r"\1", line)
    line = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line)
    line = re.sub(r"\[([^\]]+)\]\[[^\]]*\]", r"\1", line)
    line = re.sub(r"<(https?://[^>\s]+)>", r"\1", line)
    # HTML の tag（<br> など）は外し、中の文は残す
    line = re.sub(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?/?>", "", line)
    # 強調・打ち消し
    line = re.sub(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1", r"\2", line)
    line = re.sub(r"(?<![*\w])\*(?=\S)([^*]+?)(?<=\S)\*(?![*\w])", r"\1", line)
    line = re.sub(r"(?<![_\w])_(?=\S)([^_]+?)(?<=\S)_(?![_\w])", r"\1", line)
    line = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"\1", line)
    return re.sub(r"\x00(\d+)\x00", lambda m: codes[int(m.group(1))], line)


def _block_line(line: str) -> str | None:
    """1 行の block の記号（見出し・引用・list・表の区切り）を落とす。None はその行を捨てる。"""
    stripped = line.strip()
    if re.fullmatch(r"\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?", stripped):
        return None  # 表の区切りの行
    if re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", stripped):
        return None  # 横線
    if re.fullmatch(r"\[[^\]]+\]:\s*\S+.*", stripped):
        return None  # 参照のリンクの定義（URL だけの行）
    if stripped.startswith("--8<--"):
        return None  # snippets の取り込み
    line = re.sub(r"^\s*#{1,6}\s+", "", line)
    line = re.sub(r"\s+#+\s*$", "", line) if re.match(r"^\s*#", line) is None else line
    line = re.sub(r"^\s*(?:>\s?)+", "", line)
    line = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?", "", line)
    admonition = re.match(r"^\s*(?:!!!|\?\?\?\+?)\s+\S+(?:\s+\"(.*)\")?\s*$", line)
    if admonition:
        return admonition.group(1) or None
    if stripped.startswith("|") or stripped.count("|") >= 2:
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        line = " ".join(cell for cell in cells if cell)
    return line


def markdown_to_paragraphs(body: str) -> list[str]:
    """Markdown を plain text の段落の list にする（計画 §2.1 の ``text``）。

    見出しの ``#``・強調の記号・リンクの URL・画像を落とし、リンクと画像の文（alt）は残す。
    code はそのまま。HTML の注釈（``<!-- more -->`` を含む）は外す。
    """
    body = re.sub(r"<!--.*?-->", "\n", body, flags=re.DOTALL)
    paragraphs: list[str] = []
    current: list[str] = []
    fence: str | None = None

    def flush() -> None:
        if current:
            text = "\n".join(current).strip("\n")
            if text.strip():
                paragraphs.append(text)
            current.clear()

    for line in body.split("\n"):
        line = line.rstrip()
        if fence is not None:
            if re.match(rf"^\s*{re.escape(fence[0])}{{{len(fence)},}}\s*$", line):
                fence = None
                flush()
            else:
                current.append(line)
            continue
        opening = _FENCE.match(line)
        if opening:
            flush()
            fence = opening.group(2)
            continue
        if not line.strip():
            flush()
            continue
        block = _block_line(line)
        if block is None:
            continue
        text = _inline_plain(block).strip()
        if text:
            current.append(text)
    flush()
    return paragraphs


def _excerpt(body: str) -> str:
    """抜粋（``<!-- more -->`` の前。無ければ先頭の段落）を 1 行の plain text にする。"""
    split = _MORE.split(body, maxsplit=1)
    if len(split) == 2:
        paragraphs = markdown_to_paragraphs(split[0])
    else:
        paragraphs = markdown_to_paragraphs(body)[:1]
    text = " ".join(" ".join(p.split()) for p in paragraphs)
    if len(text) > MAX_DESCRIPTION:
        text = text[: MAX_DESCRIPTION - 1] + "…"
    return text


def _has_control(value: str) -> bool:
    return any(unicodedata.category(ch) == "Cc" for ch in value)


def plone_id(source_key: str) -> str:
    """``source_key`` から Plone の id を作る（計画 §3.1。サイトも同じ規則で作り直して照らす）。"""
    stem = source_key.rsplit("/", 1)[-1][: -len(".md")]
    oid = stem.lower().replace("_", "-")
    return f"projects-{oid}" if source_key.startswith("projects/") else oid


def _date_of(value: Any) -> datetime.date | None:
    """front matter の ``date``（日付・日時・``{created: …}``・文字列）の、書かれたままの日付。

    時刻帯が付いていても Asia/Tokyo に直さない（MkDocs は書かれた日付で URL を作るので、
    直すと日をまたぐ時に URL がずれる。公開日も同じ日付にする）。
    """
    if isinstance(value, dict):
        value = value.get("created")
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    if isinstance(value, str):
        try:
            return _date_of(datetime.datetime.fromisoformat(value.strip()))
        except ValueError:
            return None
    return None


def _subjects(data: Mapping[str, Any]) -> list[str] | None:
    """``tags`` と ``categories`` を合わせる（重なりを除く）。形が違えば None。"""
    found: list[str] = []
    for name in ("tags", "categories"):
        value = data.get(name)
        if value is None:
            continue
        if not isinstance(value, list):
            return None
        for item in value:
            if not isinstance(item, str) or not item.strip():
                return None
            found.append(item.strip())
    subjects = list(dict.fromkeys(found))
    if len(subjects) > MAX_SUBJECTS or any(
        len(s) > MAX_SUBJECT or _has_control(s) for s in subjects
    ):
        return None
    return subjects


def _url_part(value: str) -> str:
    return quote(value, safe="-._~")


def read_article(source_key: str, raw: str) -> tuple[str, dict[str, Any]]:
    """1 本を読む。``("article", 記事)`` か ``("invalid", {source_key, reason})``。

    ``draft`` が真偽値の true なら、不備が在っても取り下げの形（``issues`` に不備の名）にする。
    """
    front = split_front_matter(raw)
    if not front.readable or front.data is None:
        return "invalid", {"source_key": source_key, "reason": "front_matter_unreadable"}
    data = front.data
    draft = data.get("draft", False)
    if not isinstance(draft, bool):
        return "invalid", {"source_key": source_key, "reason": "draft_not_boolean"}

    issues: list[str] = []
    heading, body = _leading_heading(front.body)
    title = data.get("title", heading)
    if title is None or (isinstance(title, str) and not title.strip()):
        issues.append("title_missing")
    elif not isinstance(title, str) or len(title.strip()) > MAX_TITLE or _has_control(title):
        issues.append("title_invalid")

    is_blog = source_key.startswith("blog/")
    effective: str | None = None
    url_path = ""
    if is_blog:
        if "date" not in data or data["date"] is None:
            issues.append("date_missing")
        else:
            date = _date_of(data["date"])
            if date is None:
                issues.append("date_invalid")
            else:
                effective = date.isoformat()
        slug = data.get("slug")
        if slug is None or (isinstance(slug, str) and not slug.strip()):
            issues.append("slug_missing")
        elif not isinstance(slug, str) or "/" in slug or _has_control(slug):
            issues.append("slug_invalid")
        elif effective is not None:
            url_path = f"blog/{effective.replace('-', '/')}/{_url_part(slug.strip())}/"
    else:
        url_path = f"projects/{_url_part(source_key.rsplit('/', 1)[-1][: -len('.md')])}/"

    subjects = _subjects(data)
    if subjects is None:
        issues.append("subjects_invalid")
    oid = plone_id(source_key)
    if not _ID.fullmatch(oid) or len(oid) > MAX_ID:
        issues.append("id_not_kept")
    text = "\n\n".join(markdown_to_paragraphs(body))
    if len(text.encode("utf-8")) > MAX_TEXT_BYTES:
        issues.append("text_too_large")
    remote_url = SITE_PREFIX + url_path
    if url_path and len(remote_url) > MAX_URL:
        issues.append("remote_url_invalid")

    if draft:
        article: dict[str, Any] = {"source_key": source_key, "draft": True}
        if issues:
            article["issues"] = issues
        return "article", article
    if issues:
        return "invalid", {"source_key": source_key, "reason": issues[0]}
    assert isinstance(title, str) and subjects is not None
    return "article", {
        "source_key": source_key,
        "id": oid,
        "title": title.strip(),
        "description": _excerpt(body),
        "text": text,
        "subjects": subjects,
        "effective": effective,
        "remoteUrl": remote_url,
        "draft": False,
    }


def source_files(docs: Path) -> list[tuple[str, Path]]:
    """拾う物（``docs/`` からの path と実の path）。index.md・about.md などは拾わない。"""
    found: list[tuple[str, Path]] = []
    posts = docs / "blog" / "posts"
    if posts.is_dir():
        for path in posts.rglob("*.md"):
            found.append((path.relative_to(docs).as_posix(), path))
    projects = docs / "projects"
    if projects.is_dir():
        for path in projects.glob("*.md"):
            if path.name != "index.md":
                found.append((path.relative_to(docs).as_posix(), path))
    return sorted(found)


def _valid_key(source_key: str) -> bool:
    parts = source_key.split("/")
    return (
        len(source_key) <= MAX_SOURCE_KEY
        and ".." not in source_key
        and all(_NAME.fullmatch(part) for part in parts)
    )


def build_articles(docs: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``docs/`` を読み、``articles`` と ``invalid`` を作る（どちらも ``source_key`` の順）。"""
    articles: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []
    for source_key, path in source_files(docs):
        if not _valid_key(source_key):
            invalid.append({"source_key": source_key, "reason": "source_key_invalid"})
            continue
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError, UnicodeDecodeError:
            invalid.append({"source_key": source_key, "reason": "front_matter_unreadable"})
            continue
        kind, entry = read_article(source_key, raw)
        (articles if kind == "article" else invalid).append(entry)
    return articles, invalid


def now_text() -> str:
    return datetime.datetime.now(TIMEZONE).replace(microsecond=0).isoformat()


def sync_payload(
    docs: Path,
    *,
    commit: str,
    generated_at: str,
    mode: str = "plan",
    plan_digest: str | None = None,
    allow_deletions: int | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """sync の要求の本文（§11.2 の項目の表の sync の列）。"""
    articles, invalid = build_articles(docs)
    payload: dict[str, Any] = {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "mode": mode,
        "operation": "sync",
        "rules_version": RULES_VERSION,
        "generated_at": generated_at,
        "commit": commit,
        "articles": articles,
        "invalid": invalid,
    }
    if force:
        payload["force"] = True
    if mode == "apply":
        payload["plan_digest"] = plan_digest
        if allow_deletions is not None:
            payload["allow_deletions"] = allow_deletions
    return payload


def purge_payload(
    *,
    generated_at: str,
    mode: str = "plan",
    plan_digest: str | None = None,
    allow_deletions: int | None = None,
) -> dict[str, Any]:
    """purge の要求の本文（記事の一覧は送らない）。"""
    payload: dict[str, Any] = {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "mode": mode,
        "operation": "purge",
        "generated_at": generated_at,
    }
    if mode == "apply":
        payload["plan_digest"] = plan_digest
        payload["allow_deletions"] = allow_deletions
    return payload


def encode(payload: Mapping[str, Any]) -> bytes:
    """UTF-8 のまま（``\\u`` の escape をしない）。契約の fixture と同じ形。"""
    return (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


# --- git（古い checkout から送らない。R-8） ----------------------------------------

GitRunner = Callable[[Sequence[str]], str]


def run_git(args: Sequence[str]) -> str:
    try:
        result = subprocess.run(
            ["git", *args], capture_output=True, text=True, check=False, timeout=60
        )
    except OSError:
        raise SendError("git を動かせません") from None
    except subprocess.TimeoutExpired:
        raise SendError(f"git {args[0]} が 60 秒で終わりませんでした") from None
    if result.returncode != 0:
        raise SendError(f"git {args[0]} が失敗しました（{result.returncode}）")
    return result.stdout


def checked_commit(git: GitRunner, remote: str = "origin", branch: str = "main") -> str:
    """作業の木がきれいで、fetch の後の ``HEAD`` が ``<remote>/<branch>`` と同じなら、その SHA。"""
    if git(["status", "--porcelain", "--untracked-files=normal"]).strip():
        raise SendError("作業の木に変更が在ります。commit するか戻してから送ってください")
    git(["fetch", "--quiet", remote, branch])
    head = git(["rev-parse", "HEAD"]).strip()
    upstream = git(["rev-parse", f"{remote}/{branch}"]).strip()
    if not _HEX40.fullmatch(head):
        raise SendError("HEAD の commit が読めません")
    if head != upstream:
        raise SendError(
            f"HEAD（{head[:12]}）が {remote}/{branch}（{upstream[:12]}）と違います。"
            f"{branch} を最新にしてから送ってください（古い中身で上書きしないため）"
        )
    return head


# --- 認証情報（中身を出さない） ----------------------------------------------------


class Secret:
    """値を持つが、表示（str・repr・例外の文）には出さない。"""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret(***)"

    __str__ = __repr__


ENV_USER = "SITE26_LAB_USER"
ENV_PASSWORD = "SITE26_LAB_PASSWORD"
#: 1Password の参照（``op://…``）。値ではないので見えてもよいが、値は ``op read`` が返す
ENV_USER_REF = "SITE26_LAB_USER_REF"
ENV_PASSWORD_REF = "SITE26_LAB_PASSWORD_REF"


def op_read(reference: str) -> str:
    try:
        result = subprocess.run(
            ["op", "read", "--no-newline", reference],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except OSError, subprocess.TimeoutExpired:
        raise SendError("1Password の CLI（op）を動かせません", EXIT_USAGE) from None
    if result.returncode != 0:
        # stderr にも値は無いが、念のため出さない
        raise SendError("1Password から読めません（op read が失敗）", EXIT_USAGE)
    return result.stdout


def credentials(
    environ: Mapping[str, str], reader: Callable[[str], str] = op_read
) -> tuple[Secret, Secret]:
    """環境変数か 1Password の参照から、利用者とパスワードを読む。"""
    pairs = {
        "user": (environ.get(ENV_USER), environ.get(ENV_USER_REF)),
        "password": (environ.get(ENV_PASSWORD), environ.get(ENV_PASSWORD_REF)),
    }
    values: dict[str, str] = {}
    for name, (direct, reference) in pairs.items():
        if direct and reference:
            raise SendError(f"{name} は値と 1Password の参照の片方だけを置いてください", EXIT_USAGE)
        if reference:
            if not reference.startswith("op://"):
                raise SendError(f"{name} の 1Password の参照は op:// で始めてください", EXIT_USAGE)
            values[name] = reader(reference)
        elif direct:
            values[name] = direct
        else:
            raise SendError(
                f"認証情報がありません（{ENV_USER}・{ENV_PASSWORD}、または "
                f"{ENV_USER_REF}・{ENV_PASSWORD_REF}）",
                EXIT_USAGE,
            )
    if ":" in values["user"] or any(_has_control(v) for v in values.values()):
        raise SendError("認証情報の形が違います", EXIT_USAGE)
    return Secret(values["user"]), Secret(values["password"])


# --- HTTP（標準の library。redirect を追わない） -------------------------------------


@dataclasses.dataclass(frozen=True)
class Target:
    scheme: str
    host: str
    port: int | None
    path: str

    @property
    def shown(self) -> str:
        port = f":{self.port}" if self.port else ""
        return f"{self.scheme}://{self.host}{port}{self.path}"


def parse_target(url: str) -> Target:
    """送り先を検査する。``https://`` だけ（手元の ``http://localhost``・``127.0.0.1`` は許す）。"""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise SendError("送り先の URL が読めません", EXIT_USAGE) from None
    host = parts.hostname or ""
    if parts.username is not None or parts.password is not None:
        raise SendError("送り先の URL に利用者・パスワードを入れないでください", EXIT_USAGE)
    if parts.query or parts.fragment:
        raise SendError("送り先の URL に ? や # を付けないでください", EXIT_USAGE)
    if (parts.scheme == "https" and host) or (parts.scheme == "http" and host in LOCAL_HOSTS):
        pass
    else:
        raise SendError(
            "送り先は https:// にしてください（http は手元の localhost・127.0.0.1 だけ）",
            EXIT_USAGE,
        )
    path = parts.path or "/"
    if not _TARGET_PATH.fullmatch(path):
        # ``/++api++`` の無い URL は、nginx の在る手元・確認用では frontend（Volto）へ行き、
        # 受け口に届かない（本番も frontend の振り分けを足すと同じ）。警告で送ると、認証情報を
        # 付けた要求が frontend へ行くので、送る前に止める（どの環境でも ``/++api++`` で届く）
        raise SendError(
            "送り先は https://<サイト>/++api++/lab/@lab-import の形にしてください"
            "（/++api++ が無いと、受け口ではなく画面の側へ行きます）",
            EXIT_USAGE,
        )
    if any(not 0x21 <= ord(ch) <= 0x7E for ch in url):
        raise SendError("送り先の URL に使えない字があります", EXIT_USAGE)
    return Target(parts.scheme, host, port, path)


@dataclasses.dataclass(frozen=True)
class Response:
    status: int
    body: bytes
    location: str | None = None


class TransportError(Exception):
    """要求が終わらなかった。``kind`` は ``connect``・``timeout``・``too_large``・``broken``。"""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


Transport = Callable[[Target, Mapping[str, str], bytes, Limits], Response]


def http_transport(
    target: Target, headers: Mapping[str, str], body: bytes, limits: Limits
) -> Response:
    """1 回だけ送る。redirect は追わない（3xx はそのまま返す）。

    全体の上限（``limits.total``）は、名前の解決・接続・TLS・header・本文のどこで止まっても守る。
    やり取りを別の thread で行い、締切で socket を閉じる（読みの途中なら即座に起きる）。名前の
    解決の中で止まった thread は起こせないので、残して返す。その thread は、解決が済んでも
    締切の後には送らない（``cancelled`` を見てから送る）。
    """
    deadline = time.monotonic() + limits.total
    cancelled = threading.Event()
    sockets: list[socket.socket] = []
    result: list[Response | BaseException] = []

    def work() -> None:
        try:
            result.append(_exchange(target, headers, body, limits, deadline, cancelled, sockets))
        except BaseException as error:
            result.append(error)

    worker = threading.Thread(target=work, name="site26-send", daemon=True)
    worker.start()
    worker.join(max(0.0, deadline - time.monotonic()))
    if worker.is_alive():
        cancelled.set()
        for sock in sockets:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
        worker.join(0.2)  # 読みの途中なら、閉じた socket ですぐ終わる
        raise TransportError("timeout")
    outcome = result[0]
    if isinstance(outcome, BaseException):
        raise outcome
    return outcome


def _exchange(
    target: Target,
    headers: Mapping[str, str],
    body: bytes,
    limits: Limits,
    deadline: float,
    cancelled: threading.Event,
    sockets: list[socket.socket],
) -> Response:

    def remaining(cap: float) -> float:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TransportError("timeout")
        return min(cap, left)

    opened: list[http.client.HTTPResponse] = []
    connection: http.client.HTTPConnection
    if target.scheme == "https":
        connection = http.client.HTTPSConnection(
            target.host,
            target.port,
            timeout=remaining(limits.connect),
            context=ssl.create_default_context(),
        )
    else:
        connection = http.client.HTTPConnection(
            target.host, target.port, timeout=remaining(limits.connect)
        )
    try:
        try:
            connection.connect()
        except TimeoutError:
            raise TransportError("timeout") from None
        except OSError:
            raise TransportError("connect") from None
        # getresponse() は接続を閉じる応答で connection.sock を None にするので、自分で持つ
        sock = connection.sock
        assert sock is not None
        sockets.append(sock)
        if cancelled.is_set():  # 締切の後（名前の解決が遅れた時など）には送らない
            raise TransportError("timeout")
        try:
            sock.settimeout(remaining(limits.read))
            connection.request("POST", target.path, body=body, headers=dict(headers))
            sock.settimeout(remaining(limits.read))
            response = connection.getresponse()
            opened.append(response)
            location = response.getheader("Location")
            chunks: list[bytes] = []
            size = 0
            while not response.isclosed():  # 読み終えると応答が socket を閉じる
                sock.settimeout(remaining(limits.read))
                chunk = response.read1(65536)
                if not chunk:
                    break
                size += len(chunk)
                if size > limits.max_response:
                    raise TransportError("too_large")
                chunks.append(chunk)
            return Response(response.status, b"".join(chunks), location)
        except TransportError:
            raise
        except TimeoutError:
            raise TransportError("timeout") from None
        except http.client.HTTPException, OSError:
            raise TransportError("broken") from None
    finally:
        # 途中で止めた応答は socket を握ったままなので、応答・接続・socket を全部 閉じる
        for item in opened:
            item.close()
        connection.close()
        for sock in sockets:
            sock.close()


def request_headers(user: Secret, password: Secret, body: bytes) -> dict[str, str]:
    token = base64.b64encode(f"{user.reveal()}:{password.reveal()}".encode()).decode("ascii")
    return {
        # ちょうど application/json だと、サイトの認証の段で本文が全部 読まれる（計画 §5）
        "Content-Type": "application/json; charset=utf-8",
        "Accept": "application/json",
        "Authorization": f"Basic {token}",
        "Content-Length": str(len(body)),
        "User-Agent": "site26-send/1",
    }


# --- 応答を人に見せる ---------------------------------------------------------------

_STATUS_TEXT = {
    400: "要求の形が違う",
    401: "認証の誤りか、/lab に送る権限（local role）が無い",
    403: "ブラウザからの要求として断られた",
    404: "送り先が違う（/lab が無い）",
    409: "plan の後に lab かサイトが変わった（digest が違う）か、件数・状態が合わない",
    413: "本文が大きすぎる",
    415: "Content-Type が違う",
    429: "前の apply・purge から 30 秒たっていない",
}

_KEY_LISTS = ("create", "update", "withdraw", "republish", "already_withdrawn", "delete", "held")

#: サイトの受け口が返す誤りの名（content の lab の受け口）。ほかの値は出さない（中継や別の
#: server の応答が、送った Authorization などを映していても出さないため）
KNOWN_ERRORS = frozenset(
    {
        "allow_deletions_mismatch",
        "bad_allow_deletions",
        "bad_article",
        "bad_commit",
        "bad_force",
        "bad_generated_at",
        "bad_invalid",
        "bad_json",
        "bad_list",
        "bad_mode",
        "bad_plan_digest",
        "bad_request",
        "bad_rules_version",
        "bad_schema",
        "basic_auth_required",
        "browser_request_refused",
        "content_rule_present",
        "digest_mismatch",
        "error",
        "forbidden",
        "id_not_kept",
        "invalid",
        "missing_key",
        "not_allowed_key",
        "not_found",
        "not_installed",
        "purge_blocked",
        "query_not_allowed",
        "rules_version_older",
        "schema_version_unknown",
        "soap_not_supported",
        "too_large",
        "too_many",
        "too_soon",
        "unknown_key",
        "unsupported_media_type",
    }
)
#: 受け手が形の違う source_key の代わりに出す値
INVALID_KEY = "(invalid)"
_REASON = re.compile(r"[a-z0-9_]{1,100}")
_RULE_ID = re.compile(r"[A-Za-z0-9._-]{1,100}")
_WHEN = re.compile(r"[0-9T:.+Z-]{1,40}")
_COMMIT = re.compile(r"[0-9a-f]{40}")


def _count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _keys(value: Any) -> bool:
    return isinstance(value, list) and all(
        isinstance(key, str) and (key == INVALID_KEY or _valid_key(key)) for key in value
    )


def _invalid_entries(value: Any) -> bool:
    return isinstance(value, list) and all(
        isinstance(entry, dict)
        and _keys([entry.get("source_key")])
        and isinstance(entry.get("reason"), str)
        and _REASON.fullmatch(entry["reason"]) is not None
        for entry in value
    )


def _last_success(value: Any) -> bool:
    if value is None:
        return True
    if not isinstance(value, dict):
        return False
    commit, rules, count, at = (
        value.get(k) for k in ("commit", "rules_version", "managed_count", "at")
    )
    return (
        (commit is None or (isinstance(commit, str) and _COMMIT.fullmatch(commit) is not None))
        and (rules is None or _count(rules))
        and (count is None or _count(count))
        and (at is None or (isinstance(at, str) and _WHEN.fullmatch(at) is not None))
    )


def report_problem(report: Mapping[str, Any], operation: str, applying: bool) -> str | None:
    """応答の表が受け口の形（``Plan.report`` と apply の項目）でなければ、最初に合わない項目の名。

    受け口が必ず置く項目を全部 見る。欠けた・型の違う物が在れば、その応答は受け口の物と
    言えない（中継が替えた・途中で切れた・別の server）ので、表を出さず、成功ともしない。
    """
    checks: dict[str, Callable[[Any], bool]] = {
        "operation": lambda v: v == operation,
        "ok": lambda v: isinstance(v, bool),
        "plan_digest": lambda v: isinstance(v, str) and _HEX64.fullmatch(v) is not None,
        **dict.fromkeys(_KEY_LISTS, _keys),
        "unchanged": _count,
        "deletion": lambda v: v in ("none", "delete", "hold", "blocked"),
        "hold_reason": lambda v: v in (None, "no_base", "threshold", "held"),
        "delete_candidates": _count,
        "base_managed_count": lambda v: v is None or _count(v),
        "invalid": _invalid_entries,
        "allow_deletions_needed": lambda v: v is None or _count(v),
        "allow_deletions_mismatch": lambda v: isinstance(v, bool),
        "last_success": _last_success,
        "revision": _count,
        "content_rules": lambda v: (
            isinstance(v, list)
            and all(isinstance(x, str) and _RULE_ID.fullmatch(x) is not None for x in v)
        ),
    }
    if operation == "sync":
        checks["rules_version_older"] = lambda v: isinstance(v, bool)
    if applying:
        checks["applied"] = lambda v: v is True
    for name, check in checks.items():
        if name not in report or not check(report[name]):
            return name
    return None


def shown_error(report: Mapping[str, Any]) -> str:
    error = report.get("error")
    if error is None:
        return ""
    return error if isinstance(error, str) and error in KNOWN_ERRORS else "(知らない誤りの名)"


def masking(out: Callable[[str], None], *secrets: str) -> Callable[[str], None]:
    """出力の境界で、送った認証情報（利用者・パスワード・Basic の token）を伏せる。"""
    values = sorted({value for value in secrets if value}, key=len, reverse=True)

    def masked(line: str) -> None:
        for value in values:
            line = line.replace(value, "***")
        out(line)

    return masked


def describe(report: Mapping[str, Any], out: Callable[[str], None]) -> None:
    """応答の表（key と数と理由だけ。本文は応答にも無い）。"""
    last = report.get("last_success") or {}
    out(f"operation: {report.get('operation', '-')}  ok: {report.get('ok')}")
    out(f"サイトの最後の成功: commit={last.get('commit', '-')} at={last.get('at', '-')}")
    if "revision" in report:
        out(f"revision: {report['revision']}")
    for name in _KEY_LISTS:
        items = report.get(name)
        if isinstance(items, list):
            out(f"{name}: {len(items)}")
            for key in items:
                out(f"  - {key}")
    if "unchanged" in report:
        out(f"unchanged: {report['unchanged']}")
    if report.get("deletion"):
        out(
            f"削除の判定: {report['deletion']}"
            f"（候補 {report.get('delete_candidates', 0)}、基準 {report.get('base_managed_count')}"
            f"、保留の理由 {report.get('hold_reason') or '-'}）"
        )
    invalid = report.get("invalid")
    if isinstance(invalid, list):
        out(f"invalid: {len(invalid)}")
        for entry in invalid:
            if isinstance(entry, Mapping):
                out(f"  - {entry.get('source_key')}: {entry.get('reason')}")
    for flag in ("rules_version_older", "allow_deletions_mismatch"):
        if report.get(flag):
            out(f"{flag}: {report[flag]}")
    if report.get("content_rules"):
        out(f"content_rules: {report['content_rules']}（在る間は apply できない）")
    if report.get("allow_deletions_needed") is not None:
        out(f"allow_deletions_needed: {report['allow_deletions_needed']}")
    if report.get("plan_digest"):
        out(f"plan_digest: {report['plan_digest']}")


def next_steps(options: argparse.Namespace, report: Mapping[str, Any]) -> list[tuple[str, str]]:
    """plan の後に人が流す命令（何が起きるかの文と命令の組）。どれも確かめてから。

    削除が保留の時は 2 つに分ける。``--allow-deletions`` を付けると保留を解いて消すので、
    消してよいと人が確かめた時の命令として別に出す（写して流すだけで保留が解けないように）。
    """
    digest = report.get("plan_digest")
    if not isinstance(digest, str) or not _HEX64.fullmatch(digest):
        return []
    base = ["uv", "run", "python", "tools/site26_send.py", "--url", options.url]
    # plan と同じ入力で apply する（merge の前の branch を plan した時など）
    for flag, default in (("docs", "docs"), ("remote", "origin"), ("branch", "main")):
        value = getattr(options, flag)
        if value != default and not options.purge:
            base += [f"--{flag}", value]

    def line(words: list[str]) -> str:
        return shlex.join(words)

    if options.purge:
        count = report.get("delete_candidates", len(report.get("delete") or []))
        command = [*base, "--purge", "--apply", "--digest", digest, "--allow-deletions", str(count)]
        return [(f"lab の記事を全部（{count} 本）消す", line(command))]
    command = [*base, "--apply", "--digest", digest]
    if options.force:
        command.append("--force")
    needed = report.get("allow_deletions_needed")
    if needed is None:
        return [("上の表のとおりに書く", line(command))]
    return [
        (
            "消さずに、書く分（取り下げ・公開に戻す・新規・更新）だけを流す。"
            f"held の {needed} 本は消えずに保留のまま残る",
            line(command),
        ),
        (
            f"上の held の {needed} 本を消してよいと確かめた時だけ。保留を解いて {needed} 本を消す",
            line([*command, "--allow-deletions", str(needed)]),
        ),
    ]


def show_steps(steps: list[tuple[str, str]], out: Callable[[str], None]) -> None:
    for label, command in steps:
        out(f"確かめてから流す（{label}）:")
        out(f"  {command}")


UNKNOWN_MESSAGE = (
    "apply の結果が分かりません。サイトで commit まで進んだかもしれません。"
    "やり直さずに、plan を取り直して人が確かめてください"
)


def send(
    options: argparse.Namespace,
    payload: Mapping[str, Any],
    user: Secret,
    password: Secret,
    *,
    transport: Transport = http_transport,
    limits: Limits | None = None,
    out: Callable[[str], None] = print,
) -> int:
    """1 回だけ送り、応答を見せて終わりの code を返す。自分でやり直さない。"""
    target = parse_target(options.url)
    body = encode(payload)
    applying = payload.get("mode") == "apply"
    headers = request_headers(user, password, body)
    out = masking(out, user.reveal(), password.reveal(), headers["Authorization"].split(" ", 1)[1])
    try:
        response = transport(target, headers, body, limits or Limits())
    except TransportError as error:
        reason = {
            "connect": "接続できません",
            "timeout": "時間内に終わりませんでした",
            "too_large": "応答が大きすぎます（1 MB）",
            "broken": "応答の途中で切れました",
        }.get(error.kind, "送れませんでした")
        out(f"失敗: {reason}")
        if applying and error.kind != "connect":
            out(UNKNOWN_MESSAGE)
            return EXIT_UNKNOWN
        return EXIT_FAILED
    if 300 <= response.status < 400:
        # redirect は追わない（認証情報を別の所へ送らない）。行き先も見せない
        out(f"失敗: HTTP {response.status} の転送を受けた。追わない（送り先の URL を確かめる）")
        return EXIT_FAILED
    try:
        return show_response(options, payload, response, applying, out)
    except Exception as error:  # 送った後の予期しない誤り。文は出さない
        out(f"失敗: 応答を読めません（{type(error).__name__}）")
        if applying:
            out(UNKNOWN_MESSAGE)
            return EXIT_UNKNOWN
        return EXIT_FAILED


def show_response(
    options: argparse.Namespace,
    payload: Mapping[str, Any],
    response: Response,
    applying: bool,
    out: Callable[[str], None],
) -> int:
    operation = payload.get("operation", "sync")
    try:
        report = json.loads(response.body.decode("utf-8")) if response.body else None
    except UnicodeDecodeError, ValueError, RecursionError:
        report = None
    if not isinstance(report, dict):
        out(f"失敗: HTTP {response.status}、応答が JSON ではありません")
        if applying and (response.status >= 500 or 200 <= response.status < 300):
            # 2xx でも、途中の機器が替えた・空の応答なら、サイトで commit まで進んだかもしれない
            out(UNKNOWN_MESSAGE)
            return EXIT_UNKNOWN
        return EXIT_FAILED
    if not 200 <= response.status < 300:
        explained = _STATUS_TEXT.get(response.status, "")
        out(f"失敗: HTTP {response.status} {shown_error(report)} {explained}".rstrip())
        plan = report.get("plan")
        if isinstance(plan, Mapping) and report_problem(plan, operation, False) is None:
            out("サイトの今の plan:")
            describe(plan, out)
            out("plan を取り直して確かめてから、新しい digest で流してください")
        if applying and response.status >= 500:
            out(UNKNOWN_MESSAGE)
            return EXIT_UNKNOWN
        return EXIT_FAILED
    problem = report_problem(report, operation, applying)
    if problem is not None:
        out(f"失敗: HTTP {response.status} だが、応答の形が受け口の物と違います（{problem}）")
        if applying:
            out(UNKNOWN_MESSAGE)
            return EXIT_UNKNOWN
        return EXIT_FAILED
    describe(report, out)
    if report.get("ok") is not True:
        if applying:
            out(
                "失敗（ただし書いた）: サイトは書く分（上の withdraw・republish・create・update）を"
                "書いて保存しました。上の held・invalid は残っています（消していません）。"
                "直してから plan をやり直してください"
            )
        else:
            out("失敗: ok が偽です（上の invalid・保留・件数を確かめてください）")
        if not applying:
            show_steps(next_steps(options, report), out)
        return EXIT_FAILED
    if applying:
        out("apply が終わりました")
    else:
        show_steps(next_steps(options, report), out)
    return EXIT_OK


def show_local_problems(payload: Mapping[str, Any], out: Callable[[str], None]) -> None:
    """送り手が見付けた不備を、送る前に path と理由で出す（本文は出さない）。

    サイトの応答は、形の違う path（日本語の名など）を ``(invalid)`` としか出さないため。
    """
    for entry in payload.get("invalid", []):
        out(f"  invalid: {entry['source_key']}: {entry['reason']}")
    for entry in payload.get("articles", []):
        if entry.get("draft"):
            issues = ", ".join(entry.get("issues", [])) or "不備なし"
            out(f"  取り下げの形: {entry['source_key']}（{issues}）")


# --- 命令の入口 ---------------------------------------------------------------------


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="site26_send.py",
        description="lab の記事の一覧を www.cmscom.jp の受け口へ送る（既定は plan）",
    )
    parser.add_argument("--url", help="送り先（例 https://www.cmscom.jp/++api++/lab/@lab-import）")
    parser.add_argument("--apply", action="store_true", help="plan の digest を付けて書く")
    parser.add_argument("--digest", help="plan の応答の plan_digest（--apply の時に要る）")
    parser.add_argument("--allow-deletions", type=int, help="消してよい件数（plan が示した数）")
    parser.add_argument("--force", action="store_true", help="hash を見ずに全件を書き替える")
    parser.add_argument("--purge", action="store_true", help="サイトの lab の記事を全部 消す")
    parser.add_argument(
        "--write-json",
        metavar="PATH",
        help="送らずに、送る JSON をファイルに書く（本文を含む。確かめる用）",
    )
    parser.add_argument("--docs", default="docs", help="記事の在る所（既定 docs）")
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--branch", default="main")
    options = parser.parse_args(argv)
    if options.write_json is None and not options.url:
        parser.error("--url か --write-json が要ります")
    if options.apply:
        if not options.digest or not _HEX64.fullmatch(options.digest):
            parser.error("--apply には --digest <plan の plan_digest（64 桁の 16 進）> が要ります")
        if options.purge and options.allow_deletions is None:
            parser.error("--purge --apply には --allow-deletions <件数> が要ります")
    else:
        if options.digest:
            parser.error("--digest は --apply の時だけ使います")
        if options.allow_deletions is not None:
            parser.error("--allow-deletions は --apply の時だけ使います")
    if options.allow_deletions is not None and options.allow_deletions < 0:
        parser.error("--allow-deletions は 0 以上です")
    if options.purge and (options.force or options.write_json):
        parser.error("--purge と --force・--write-json は一緒に使えません")
    return options


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    git: GitRunner = run_git,
    transport: Transport = http_transport,
    limits: Limits | None = None,
    out: Callable[[str], None] = print,
    clock: Callable[[], str] = now_text,
    reader: Callable[[str], str] = op_read,
) -> int:
    options = parse_args(sys.argv[1:] if argv is None else argv)
    environ = os.environ if environ is None else environ
    mode = "apply" if options.apply else "plan"
    try:
        if options.url:
            parse_target(options.url)  # 何かを読む前に、送り先を確かめる
        if options.purge:
            payload = purge_payload(
                generated_at=clock(),
                mode=mode,
                plan_digest=options.digest,
                allow_deletions=options.allow_deletions,
            )
        else:
            docs = Path(options.docs)
            if not docs.is_dir():
                raise SendError(f"{options.docs} がありません", EXIT_USAGE)
            commit = checked_commit(git, options.remote, options.branch)
            payload = sync_payload(
                docs,
                commit=commit,
                generated_at=clock(),
                mode=mode,
                plan_digest=options.digest,
                allow_deletions=options.allow_deletions,
                force=options.force,
            )
            summary = (
                f"{docs.resolve()} の commit {commit[:12]}: articles {len(payload['articles'])}"
                f"（取り下げの形 {sum(1 for a in payload['articles'] if a['draft'])}）"
                f"、invalid {len(payload['invalid'])}"
            )
            out(summary)
            show_local_problems(payload, out)
            if options.write_json:
                Path(options.write_json).write_bytes(encode(payload))
                out(f"{options.write_json} に書きました（送っていません）")
                return EXIT_OK
        user, password = credentials(environ, reader)
        out(f"送り先: {parse_target(options.url).shown}")
        return send(options, payload, user, password, transport=transport, limits=limits, out=out)
    except SendError as error:
        out(f"止めました: {error}")
        return error.code
    except Exception as error:  # 最後の網。文（本文・認証情報を含みうる）は出さない
        out(f"止めました: 予期しない誤り（{type(error).__name__}）")
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
