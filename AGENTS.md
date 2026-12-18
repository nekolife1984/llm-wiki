# llm-wiki

Karpathy の LLM Wiki パターンでナレッジベースを育てるスキルとサンプルのリポジトリです。
スキルの正本は `skills/llm-wiki/`、導入先コピーは `~/workspace/custom-skills/llm-wiki/` で、両コピーは同一に保ちます。

## AIDEの利用案内

ルールの正本は[開発ルール目次](.agents/docs/aide/00_index.md)配下の文書です。

- 開発作業では、[ブランチ](.agents/docs/aide/01-branches.md)・[情報保護](.agents/docs/aide/06-security.md)・[コミット](.agents/docs/aide/08-commit-messages.md)の共通ルールを確認してください。
- Issueの起票・対応、開発変更、レビュー、作業の再開・中断では、[aide-workflowスキル](.agents/skills/aide-workflow/SKILL.md)を読み、該当工程の文書・節を確認してから操作してください。工程別の参照は、共通ルールを省略するためのものではありません。

### GitHub Project

- GitHub Project情報は[読み取り専用の設定解決](.agents/docs/aide/03-project.md#読み取り専用の設定解決)に従い、同じcloneの主作業ツリーの設定を参照・照合
- 未設定なら主作業ツリーでのみ[aide-initスキル](.agents/skills/aide-init/SKILL.md)で初期化。リンク作業ツリーでは初期化・設定更新を行わない
