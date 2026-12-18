# llm-wiki

Karpathy の LLM Wiki パターンでナレッジベースを育てるスキルです。
資料を copy / reference / extract の3方式で管理し、出典台帳から元の場所を辿れるようにします。
トピック単位の wiki ページを `[[wikilink]]` でつないで蓄積します。

厳密なスキーマ検証・候補ステージング・graph生成・検証ゲートを持つ [wiki-forge](https://github.com/nekolife1984/wiki-forge) とは別方式で、こちらは LLM が直接ページを育てる軽い方式です。

## 構成

```text
skills/llm-wiki/
  SKILL.md              ← スキル本体（init / ingest / query / lint / log）
  references/
    format.md           ← ページ・出典台帳・index・overview の書き方
    workflow.md         ← 取り込みと点検の詳細
examples/               ← サンプルのナレッジベース
  SCHEMA.md             ← wiki の作法・対象フォルダの目印
  sources.md            ← 出典台帳
  raw/                  ← copy 方式の資料（不変）
    assets/             ← 資料に付随する画像
    extracts/           ← 抽出テキスト（作り直せる派生物）
  wiki/
    index.md            ← 全体目次
    log.md              ← 作業ログ（追記のみ）
    overview.md         ← 全体の統合見解
    concepts/           ← 概念ページ
    entities/           ← 実体ページ
    syntheses/          ← 統合見解
```

## 資料の保管

- copy — 小さいテキストや消えやすい Web 資料を raw/ に保存する。
- reference — 大きいファイルやバイナリ、既に別の場所で管理されている資料は元のパスや URL を記録する。
  参照先が消えると原本を辿れなくなる。
- extract — PDF・Office 文書・画像などの原本を参照し、抽出テキストだけを raw/extracts/ に保存する。

重要な資料や消えやすい資料は copy または extract を優先し、原本の保全が必要なら copy を選びます。
copy した資料と抽出テキストには台帳ID付きの名前を付け、ページの出典から [sources.md のサンプル](examples/sources.md) のような台帳を辿れるようにします。

## 使い方

スキルを導入したうえで、ナレッジフォルダを指定して資料の取り込みや質問を依頼します。

- `init <ナレッジフォルダ>` — 上の examples/ と同じ構成のナレッジフォルダを初期化する
- `ingest <資料・フォルダ>` — 資料を台帳に登録し、関係するページへ知識を統合する
- `query <質問>` — index から辿って wiki の中だけで答える
- `lint` — 矛盾・孤立・不足などを点検して報告する
- `log` — 作業ログを確認する

init では作成するものと既存のものを先に提示し、不足するフォルダと[雛形](skills/llm-wiki/references/format.md#init-の雛形)だけを作ります。
既存ファイルは上書きせず、異なる構成があれば移行する前に確認します。
ページ分類は既定であり、SCHEMA.md で追加・変更できます。
ページ名は wiki 全体で一意にします。

対象のナレッジフォルダが明示されていなければ、現在のフォルダから上位へ SCHEMA.md と wiki/index.md を探し、両方がある場所を優先します。
片方だけ見つかった場合、複数候補や曖昧さがある場合、どちらも見つからない場合はユーザーに確認します。
資料フォルダと取り込み先のナレッジフォルダは別々に指定できます。

フォルダ指定の ingest では、先に資料の一覧・件数・内訳を提示し、サブフォルダや除外対象を確認します。
資料をその場で扱うため inbox は設けず、取り込み先のナレッジフォルダ自身は除外します。
次回は台帳と照合して未処理の資料と変更された資料だけを取り込みます。
