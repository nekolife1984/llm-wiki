# 出典台帳

この台帳は保管方式のサンプルである。
元の場所は説明用の架空のパスで、copy と extract の保管先は実ファイルを用意している。

## 分割先

- sources.md（当ファイル） — S-002〜S-007、現行・未処理の記録
- [sources-archive.md](sources-archive.md) — S-001、取り込み済みの旧版

## S-002

- タイトル: 認証基盤の運用手順書（架空の reference 例）
- 方式: reference
- 元の場所: /sample/shared/auth-operations.pdf
- 保管先: なし
- 取得日: 未取得
- サイズ: 不明
- ハッシュ: 不明
- 更新日時: 不明
- 取り込み状態: 未処理

## S-003

- タイトル: トークン保管の注意事項（架空の PDF からの抽出例）
- 方式: extract
- 元の場所: /sample/docs/token-security.pdf
- 保管先: [raw/extracts/S-003-token-security.md](raw/extracts/S-003-token-security.md)
- 取得日: 2026-12-19（サンプル）
- サイズ: 不明
- ハッシュ: 不明
- 更新日時: 不明
- 取り込み状態: 取り込み済み
- 原本との照合: 未確認（サンプルには PDF 原本を用意していない）

## S-004

- タイトル: 認証設計ガイド（改訂版）
- 方式: copy
- 元の場所: /sample/docs/auth-guide.md
- 保管先: [raw/S-004-auth-guide.md](raw/S-004-auth-guide.md)
- 取得日: 2026-12-20
- サイズ: 935 bytes
- ハッシュ: SHA-256 f94ed988708fce441ea74cf307974c174d91e779d562b3feb702d57f1eb7a02a
- 更新日時: 不明
- 取り込み状態: 取り込み済み
- 旧版: S-001

## S-005

- タイトル: 認証基盤の運用メモ
- 方式: copy
- 元の場所: /sample/docs/auth-operations-memo.md
- 保管先: [raw/S-005-auth-operations-memo.md](raw/S-005-auth-operations-memo.md)
- 取得日: 2026-12-21
- サイズ: 443 bytes
- ハッシュ: SHA-256 9952d8adbfd1f0b24d43fd98072d0747a2eeff1f37a3db95ba1ba43612ab25c5
- 更新日時: 不明
- 取り込み状態: 取り込み済み

## S-006

- タイトル: 認証資料集
- 方式: copy
- 元の場所: /sample/docs/auth-docs/
- 保管先: [raw/S-006-auth-docs/](raw/S-006-auth-docs/)
- 取得日: 2026-12-21
- マニフェスト: [raw/manifests/S-006-auth-docs-manifest.md](raw/manifests/S-006-auth-docs-manifest.md)
- 取り込み状態: 未処理

## S-007

- タイトル: 認証サービス（リポジトリ）
- 方式: reference
- 元の場所: /sample/repos/auth-service/
- 保管先: なし
- 取得日: 2026-12-22（サンプル）
- ブランチ: main
- 対象コミット: 0123456789abcdef0123456789abcdef01234567（サンプル）
- 読取対象: コミット済み（未コミット変更なし）
- 取り込み範囲: README.md、src/auth/ と docs/
- 除外: 生成物・依存ライブラリ・ロックファイル・バイナリ・秘密情報を含むファイル
- マニフェスト: [raw/manifests/S-007-auth-service-manifest.md](raw/manifests/S-007-auth-service-manifest.md)
- 取り込み状態: 部分取り込み（README.md、src/auth/ と docs/ 取り込み済み、src/billing/ 未取り込み）
