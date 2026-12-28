---
date: 2026-12-01
authors:
  - terapyon
categories:
  - News
tags:
  - Plone
  - LanceDB
  - Vector Search
  - Search
  - Python
slug: collective-lancedb-beta
title: Ploneのハイブリッド検索アドオン collective.lancedbのベータ版を公開しました
---

# Ploneのハイブリッド検索アドオン collective.lancedbのベータ版を公開しました

Ploneのテキスト検索にLanceDBを使うアドオン、[collective.lancedb](https://github.com/collective/collective.lancedb)のベータ版を公開しました。[PyPIにも登録](https://pypi.org/project/collective.lancedb/)し、2026年12月1日時点では `1.0.0b3` を配布しています。

キーワードによる全文検索に加え、ベクトル検索と、両者を組み合わせたハイブリッド検索ができます。検索専用のサーバーを用意せず、Ploneと同じ環境で動かせるのも特徴です。

<!-- more -->

[10月の記事](2026-10-30-lancedb-gihyo-article.md)では、Ploneのテキスト検索をLanceDBに置き換える検証について紹介しました。今回は、そのテキスト検索を試していただけるアドオンの公開です。

## ZCatalogのテキスト検索をLanceDBに置き換える

Ploneには、Elasticsearchを検索のバックエンドにするアドオンがあります。collective.lancedbも、Ploneの検索に別の検索エンジンを組み込むという点では、そのLanceDB版にあたります。

置き換えるのは、Ploneのカタログである `portal_catalog` の `SearchableText` インデックスです。ZCatalog全体を置き換えるものではありません。テキスト検索のインデックスをLanceDBに持たせ、閲覧権限やパス、コンテンツタイプ、日付などの条件による絞り込みには、引き続きZCatalogを使います。検索結果も、ZCatalogで閲覧可能かどうかを確認してから返します。

Ploneの検索画面やライブサーチ、コレクション、REST APIの `@search` など、既存の検索の入口から利用できる構成です。アドオンの構成と対応範囲は、[README](https://github.com/collective/collective.lancedb/blob/main/README.md)にまとめています。

## 検索専用サーバーを用意せずに動かす

今回使っているLanceDBは、アプリケーションに組み込んで利用するデータベースです。Ploneとは別に検索用のサーバープロセスを立てる必要がなく、Ploneと同居して動きます。

全文検索のインデックスは、PloneのデータベースであるZODBの外に、LanceDBのテーブルとして保存します。コンテンツを保存した後、Ploneのプロセス内で動くワーカーが検索用データを更新するため、保存内容が検索結果に反映されるまでには時間差があります。保存先や複数プロセスでの構成は、[インストール手順](https://github.com/collective/collective.lancedb/blob/main/docs/install.md)で説明しています。

## キーワード検索とベクトル検索を組み合わせる

キーワード検索では、検索語が含まれる文書を探します。ベクトル検索では、文章と検索文をEmbeddingモデルでベクトルに変換し、意味の近さを使って候補を探します。ハイブリッド検索は、この二つの検索結果の順位を組み合わせる方法です。

collective.lancedbでは、追加機能の `[vector]` をインストールし、モデルの準備と設定を行うことで、ベクトル検索とハイブリッド検索を使えます。現在、この追加機能の対応対象はPlone 6.2です。

専用のREST API `@lancedb-search` で検索方法を選べるほか、設定を変更すればPloneの検索画面にもハイブリッド検索を使えます。ライブサーチやコレクション、既存の `@search` はキーワード検索のままです。利用手順と適用範囲は、[ベクトル検索・ハイブリッド検索のドキュメント](https://github.com/collective/collective.lancedb/blob/main/docs/vector.md)を参照してください。

## GitHubとPyPIで公開しています

ソースコードとドキュメントは[GitHubのcollective.lancedb](https://github.com/collective/collective.lancedb)、配布パッケージは[PyPI](https://pypi.org/project/collective.lancedb/)で公開しています。

現在はLinux環境を対象にしたベータ版です。導入方法や対応するPlone・Pythonの組み合わせはREADMEで確認できます。ベータ期間中は設定やAPIの変更、インデックスの再構築が必要になる場合があります。

Ploneでベクトル検索やハイブリッド検索を試したい方に使っていただき、不具合や利用時の気付きを[GitHubのIssues](https://github.com/collective/collective.lancedb/issues)へ寄せていただけると嬉しいです。

--8<-- "includes/vector-search-links.md"
