# Image Vector PoC

画像のベクトル化技術を用いて、自然言語（日本語など）による画像検索の可能性を検証するプロジェクトです。

- **GitHub Repository**: [https://github.com/cmscom/image-vector-poc](https://github.com/cmscom/image-vector-poc)

## 概要

このプロジェクトでは、以下の技術的課題に取り組みます：

- 画像とテキストのマルチモーダルなベクトル化
- 自然言語クエリによる画像検索の精度検証
- 日本語環境における最適なモデルの選定

## 現在の状況

初期の検証として、Google SigLIP モデルを使用した画像検索システムのプロトタイプ開発を行っています。現状の比較検証では、日本語のクエリに対して SigLIP が比較的良好なマッチング結果を示しています。

![Image Vector PoC 概念図](../assets/images/image-vector-poc.png)

画像や検索文から作ったベクトルの分布は、[Vector Search Checkup](https://vectorcheckup.cmscom.jp/)で確認できます。「日本語で検索すると期待した写真が見つからない」といったお悩みは、[無料オンライン相談](https://vector.cmscom.jp/)でお聞かせください。

## 関連ブログ記事

* [Image Vector PoC を開始しました（2026-02-11）](../blog/posts/2026-02-11-image-vector-poc-start.md)
* [Image Vector PoC: Gradioによるデモアプリの構築と実験結果（2026-02-13）](../blog/posts/2026-02-13-image-vector-demo.md)
* [Image Vector PoC: Voronoi分割によるFirestoreのベクトル検索最適化（2026-03-14）](../blog/posts/2026-03-14-firestore-voronoi-partitioning.md)
* [PyCon JP 2026で画像検索システムの裏側を話します（2026-08-01）](../blog/posts/2026-08-01-pyconjp-2026-image-search-talk.md)
* [PyCon JP 2026の画像検索トークを楽しむための予習ガイド（2026-08-07）](../blog/posts/2026-08-07-pyconjp-vector-search-preview.md)
