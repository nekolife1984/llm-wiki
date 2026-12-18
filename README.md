# llm-wiki

Karpathy の LLM Wiki パターンでナレッジベースを育てるスキルです。
資料を `raw/` に不変で保管し、トピック単位の wiki ページを `[[wikilink]]` でつないで蓄積します。

検証ゲートや候補ステージングを持つ [wiki-forge](https://github.com/nekolife1984/wiki-forge) とは別方式で、こちらは LLM が直接ページを育てる軽い方式です。

## 構成

```text
skills/llm-wiki/
  SKILL.md              ← スキル本体（ingest / query / lint / log）
  references/
    format.md           ← ページ・index・overview の書き方
    workflow.md         ← 取り込みと点検の詳細
examples/               ← サンプルのナレッジベース
  SCHEMA.md
  raw/                  ← 資料そのもの（不変）
  wiki/
    index.md            ← 全体目次
    log.md              ← 作業ログ（追記のみ）
    overview.md         ← 全体の統合見解
    concepts/           ← 概念ページ
    entities/           ← 実体ページ
    syntheses/          ← 統合見解
```

## 使い方

スキルを導入したうえで、ナレッジフォルダを指定して資料の取り込みや質問を依頼します。

- `ingest <資料>` — 資料を `raw/` へ保管し、関係するページへ知識を統合する
- `query <質問>` — index から辿って wiki の中だけで答える
- `lint` — 矛盾・孤立・不足などを点検して報告する
- `log` — 作業ログを確認する
