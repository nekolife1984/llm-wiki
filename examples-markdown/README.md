# サンプルのナレッジベース

通常リンク形式のサンプルである。
同じ題材の [wikilink 形式のサンプル](../examples/README.md) も用意している。

認証まわりの設計知識を題材に、資料の取り込みから問い合わせ・点検までの結果を確認できる。
資料と取得情報はサンプル用である。ナレッジフォルダとして `examples-markdown/` を指定し、[目次](wiki/index.md) からページを辿る。

| 場面 | 見どころ |
| --- | --- |
| 通常の取り込みと別名 | [リフレッシュトークン](wiki/concepts/リフレッシュトークン.md) — 別名・関連ページ・節単位の出典 |
| 版違いの取り込み | [出典台帳の S-001](sources-archive.md#s-001) と [S-004](sources.md#s-004) — 同じ取得元の旧版と改訂版を別 ID で保管。[セッショントークンの変更の経緯](wiki/concepts/セッショントークン.md#変更の経緯) — 公式な置き換えと旧主張の保持 |
| 同じ版の再取り込み | [S-004 の保管ファイル](raw/S-004-auth-guide.md) と [台帳](sources.md#s-004) — 同じ内容の資料が再び指定された場合、ハッシュを照合して取り込み済みと判断する。ページ・台帳・ログの追加は不要 |
| 矛盾する主張 | [リフレッシュトークンの再利用をめぐる矛盾](wiki/concepts/リフレッシュトークン.md#再利用をめぐる矛盾) — S-004 と S-005 の両論と根拠。[概要](wiki/overview.md) — 未解決の問い |
| reference / extract | [S-002](sources.md#s-002) — 保管先なしの未処理 reference。[S-003](sources.md#s-003) — PDF 原本への参照と [抽出テキスト](raw/extracts/S-003-token-security.md)。両者の原本は架空で、S-003 の原本照合は未確認 |
| フォルダ資料 | [S-006](sources.md#s-006) — 2ファイルを1件で登録し、[マニフェスト](raw/manifests/S-006-auth-docs-manifest.md) にハッシュ・範囲などを記録。統合前の未処理状態 |
| コード取り込み | [S-007](sources.md#s-007) — リポジトリを1件で登録し、対象コミットと範囲を記録。[マニフェスト](raw/manifests/S-007-auth-service-manifest.md) と [認証サービスのアーキテクチャ](wiki/syntheses/認証サービスのアーキテクチャ.md) — 責務と見るべき場所だけを残し、コードは転載しない |
| 台帳の分割 | [入口](sources.md) と [アーカイブ](sources-archive.md) — 旧版 S-001 を移し、セッショントークンの出典リンクを付け替えた例 |
| 作業の経緯 | [ログ](wiki/log.md) — 改訂版で更新したページと、矛盾を併記した理由 |
| lint | [報告例](lint-report.md) — index にのみ掲載された認証監査ログの孤立、未解決の矛盾、reference 先の不存在など |
| query | [回答例](query-examples.md) — 根拠がある質問、両論がある質問、コード由来の質問、wiki に無い質問 |
| delete | [削除の手順例](delete-examples.md) — ページ削除、資料の取り下げ、完全削除の流れ（実際の削除は行っていない） |

分割前後の台帳の書き方は [分割形式](../skills/llm-wiki/references/format.md#台帳の分割形式) を参照する。
分割後も S-001 から S-007 までの全IDを検索して採番するため、次の新規IDは S-008 になる。

`README.md`・`lint-report.md`・`query-examples.md`・`delete-examples.md` は説明・回答・報告・手順のサンプルであり、wiki ページではないため `wiki/` の外に置いている。index や孤立ページの点検対象には含めない。

サンプルはリポジトリ側のみで管理する。スキルの導入先コピーには含めない。
