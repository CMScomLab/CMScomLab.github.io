---
date: 2026-02-11
categories:
  - Projects
tags:
  - PoC
  - AI
  - Image Recognition
  - Vector Search
authors:
  - terapyon
slug: image-vector-poc-start
---

# 新プロジェクト「Image Vector PoC」を開始しました

新しいプロジェクトとして、画像のベクトル検索を検証する [Image Vector PoC](../../projects/image-vector-poc.md) を開始しました。

<!-- more -->

## プロジェクトの目的

この実験的なプロジェクトでは、昨今のマルチモーダルモデルの進化を受けて、画像のベクトル化による検索システムがどこまで実用的かを検証します。特に、自然言語（日本語）で「どのような画像か」を説明することで、意図した画像を見つけ出せるかどうかに焦点を当てています。

## 取り組みの現状

現在、いくつかのモデルを比較検討していますが、日本語での検索においては **Google SigLIP** が比較的意図に近い結果を返す傾向が見られています。

まずはこの SigLIP を使用したシンプルな画像検索システムをサンプルとして構築し、実際の検索精度や使い勝手を確認していく予定です。

リポジトリはこちら：
[https://github.com/cmscom/image-vector-poc](https://github.com/cmscom/image-vector-poc)

--8<-- "includes/vector-search-links.md"
